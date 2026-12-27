"""Exercise two real translator releases with unchanged app, recipe and Wine."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from core.modules.direct3d import CATALOG, RELEASES, Release
from core.sources import sha256_file
from core.windows_paths import prefix_target
from runtime.desktop_launch import _read_generations
from direct3d_check import check

CAGE = [sys.executable, "-m", "cage"]


def catalogs(previous):
    """Use the pre-discovery releases, or an earlier DXVK for a no-change rehearsal."""
    current = json.loads(CATALOG.read_text())
    old = json.loads(previous.read_text()) if previous else current
    if current == old:
        if len(current["dxvk"]) == 1:
            # The initial Cage catalog has no earlier pin. Add the independently
            # checksummed test release only to the test producer's private copy.
            fixture = Path(__file__).with_name("direct3d-dxvk-3.2.json")
            current["dxvk"].insert(0, json.loads(fixture.read_text()))
        old = {**current, "dxvk": current["dxvk"][:-1]}
    for name, rows in old.items():
        assert rows and current[name][:len(rows)] == rows
    return old, current


def capture(label, args, *, combined=False, timeout=1800):
    print(f"Running {label} ({shutil.disk_usage('.').free / 2**30:.1f} GiB free)", flush=True)
    with tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
        # Keep large AppImage extractions on disk and retire each after shutdown.
        result = subprocess.run(args, env={**os.environ, "TMPDIR": temporary}, timeout=timeout,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT if combined else None)
    output = result.stdout.decode(errors="replace")
    Path(label + (".log" if combined else ".json")).write_text(output)
    if result.returncode:
        raise RuntimeError(f"{label} exited {result.returncode}\n{output[-3000:]}")
    return output if combined else json.loads(output)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", required=True, choices=("oci", "flatpak", "appimage"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("image", nargs="?")
    args = parser.parse_args()
    target = args.target
    work = Path.cwd()
    recipe = json.loads(Path("proof.json").read_text())
    app = "local.cage.Direct3DRevision" + work.name.split(".")[-1]
    recipe["desktop"].update(id=app, updates=dict(profile="direct3d/v1", settings=[], documents=[]))
    Path("proof.json").write_text(json.dumps(recipe, indent=2))
    old, current = catalogs(args.baseline)
    releases = {1: {p: Release(**rows[-1]) for p, rows in old.items()}, 2: RELEASES}
    assert releases[1] != releases[2]
    # Run normal Cage commands with the old and then current defaults. Never
    # rewrite the checkout or add a test release to a production build.
    shutil.copytree(CATALOG.parents[1], work / "core", ignore=shutil.ignore_patterns("__pycache__"))
    catalog = work / "core/modules/direct3d.json"
    os.environ["PYTHONPATH"] = str(work) + os.pathsep + os.environ["PYTHONPATH"]
    if target == "oci":
        state = work / "state" / app
        build_args = ["--engine", "podman", *(["--runtime-image", args.image] if args.image else [])]
    else:
        store = Path(os.environ.get("CAGE_TEST_STORE", work / "store"))
        build_args = ["--target", target, "--flatpak-store", store]
        os.environ.update(CAGE_RENDERER="software", CAGE_GRAPHICS_DIAGNOSTICS="1")
        if target == "flatpak":
            os.environ["FLATPAK_USER_DIR"] = str(store)
            state = Path.home() / ".var/app" / app / "data" / app
        else:
            os.environ.update(APPIMAGE_EXTRACT_AND_RUN="1", XDG_DATA_HOME=str(work / "data"),
                              XDG_CACHE_HOME=str(work / "cache"))
            state = work / "data/cage/appimage" / app
    assert not state.exists(), "Refuse to reuse application state"

    def report(label, inputs, revision):
        response = capture(label, [*CAGE, "components", "check", *inputs])
        print(json.dumps(response, sort_keys=True), flush=True)
        assert response["appId"] == app and response["version"] == recipe["version"]
        assert response["revision"] == revision and response["updatesAvailable"] == (revision == 1)
        if response.get("source") == "deployed-flatpak":
            assert response["matchesActiveState"], response
        actual = {r["id"]: r for r in response["components"]}
        assert actual.keys() == RELEASES.keys()
        for name, row in actual.items():
            assert row["current"] == releases[revision][name].version and row["latest"] == RELEASES[name].version
            changed = row["current"] != row["latest"]
            assert row["updateAvailable"] == changed and row["action"] == ("rebuild" if changed else "current")
            assert row["pinned"] is False and row["implicit"] is False

    def build(revision):
        label = f"r{revision}"
        catalog.write_text(json.dumps(old if revision == 1 else current, sort_keys=True, indent=2) + "\n")
        directory = work / label
        directory.mkdir()
        result = capture(label + "-build", [*CAGE, "build", "proof.json", "--workspace", work,
                                           "--output", directory, *build_args])
        bundle = Path(result["bundle"])
        recorded = json.loads((bundle / "metadata/provenance.json").read_text())["appBuild"]
        assert recorded["appRevision"] == revision
        assert recorded["components"] == {
            name: dict(version=item.version, sha256=item.sha256, pinned=False, implicit=False)
            for name, item in releases[revision].items()
        }
        print(f'{target} appRevision={recorded["appRevision"]} inputsSha256={recorded["inputsSha256"]}', flush=True)
        if target == "oci":
            package = bundle
            image = "localhost/cage-revisions/" + work.name.lower() + ":" + label
            if subprocess.run(["podman", "image", "exists", image]).returncode != 1:
                raise RuntimeError("Refuse to reuse an existing image tag")
            result = capture(label + "-export", [*CAGE, "export", "oci", bundle, "--graphics", "desktop",
                                                "--engine", "podman", "--context-dir", directory / "export",
                                                "--tag", image])
            plan = result["plan"]
            assert plan["labels"]["io.cage.app.revision"] == str(revision)
            assert json.loads(plan["labels"]["io.cage.components"]) == plan["components"]
        else:
            package = work / (label + (".flatpak" if target == "flatpak" else ".AppImage"))
            extra = (["--allow-host-access", "--tool-cache", os.environ.get("CAGE_TEST_TOOLS", work / "tools")]
                     if target == "appimage" else [])
            receipt = capture(label + "-export", [*CAGE, "export", target, bundle, "--output", package,
                                                 "--context-dir", directory / "export", "--flatpak-store", store,
                                                 "--timeout", "1800", *extra], timeout=1900)
            plan = receipt["plan"]
            if target == "flatpak" and revision == 1:
                branch = plan["target"]["branch"]
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-related",
                                "--or-update", "flathub", f"org.freedesktop.Platform.GL.default//{branch}"], check=True)
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-deps",
                                "--no-related", package], check=True)
            if target == "appimage" and revision == 1:
                capture("install", [package, "--cage-install"], timeout=300)
        assert plan["appRevision"] == revision
        assert plan["components"] == recorded["components"]
        catalog.write_text(json.dumps(current, sort_keys=True, indent=2) + "\n")
        report(label + "-components", [bundle], revision)
        if target == "oci":
            report(label + "-image", [image, "--format", "oci", "--engine", "podman"], revision)
            subprocess.run(["podman", "image", "rm", image], check=True)
            shutil.rmtree(directory / "export")
        else:
            # The standalone package and receipt are sufficient for updates.
            shutil.rmtree(directory)
            report(label + "-package", [package], revision)
        return package

    def launch(label, revision, package, action=None, previous=None):
        if target == "oci":
            result = capture(label, [*CAGE, "run", package, "--graphics", "desktop", "--engine", "podman",
                                     "--network", "none", "--renderer", "software", "--timeout", "180",
                                     "--state-dir", state.parent, *(["--state-action", action] if action else [])])
            assert result["success"]
            output = result["stdout"] + "\n" + result["stderr"]
        else:
            if target == "appimage":
                command = [package, *(["--cage-" + action] if action else []), "--"]
            elif action:
                command = [*CAGE, action, "flatpak", package, "--previous-package", previous,
                           "--cache-dir", work / "recovery"]
            else:
                command = ["flatpak", "run", "--user", "--nodevice=dri", app]
            output = capture(label, command, combined=True, timeout=480)
        check(output, releases[revision])
        record = _read_generations(state)
        prefix = state / record["active"]
        verify_files(prefix, releases[revision])
        if target != "oci":
            report(label + "-installed", [app, "--format", target], revision)
        print(f"{target} {label} passed revision {revision} at {prefix}", flush=True)
        return prefix

    baseline = build(1)
    original = launch("baseline", 1, baseline)
    ledger = state / "state.json"
    before = ledger.read_bytes()
    candidate = build(2)
    assert ledger.read_bytes() == before
    verify_files(original, releases[1])
    updated = launch("update", 2, candidate, "update", baseline)
    assert updated != original
    verify_files(original, releases[1])
    restored = launch("rollback", 1, baseline, "rollback", candidate)
    assert restored not in (original, updated)
    verify_files(updated, releases[2])


def verify_files(prefix, releases):
    assert sha256_file(prefix_target(prefix, "C:/Demo/direct3d.exe")) == sha256_file(Path("direct3d.exe"))
    for release in releases.values():
        for member, digest in release.files.items():
            if member.startswith("x64/"):
                path = prefix_target(prefix, "C:/windows/system32/" + member.split("/")[1])
                assert sha256_file(path) == digest, path


if __name__ == "__main__":
    main()
