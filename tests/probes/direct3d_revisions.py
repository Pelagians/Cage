"""Exercise translator upgrades or a publisher's change from pinned to automatic DXVK."""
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
from runtime.release_candidate import write_json
from direct3d_check import check
from direct3d_recipe import probe_recipe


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
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare-release", type=int, choices=(1, 2))
    mode.add_argument("--release", type=int, choices=(1, 2))
    parser.add_argument("--target", choices=("oci", "flatpak", "appimage"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("image", nargs="?")
    args = parser.parse_args()
    if not args.prepare_release and not args.target:
        parser.error("--target is required to build")
    if args.release:
        plan_file = Path(os.environ.get("CAGE_REVISION_PLAN", ""))
        if not plan_file.is_absolute() or not plan_file.is_file():
            parser.error("--release requires CAGE_REVISION_PLAN pointing to an absolute plan file")
        # Snapshot the Action plan before invoking any build or installer.
        proposal = json.loads(plan_file.read_text())
    target = args.target
    work = Path.cwd()
    release_number = args.prepare_release or args.release
    app = ("local.cage.Direct3DRelease" if release_number else
           "local.cage.Direct3DRevision" + work.name.split(".")[-1])
    recipe = probe_recipe(revision_app_id=app, installer=target == "oci" and not release_number)
    pinned = {"dxvk"} if release_number == 1 else set()
    if release_number:
        # Only the choice to pin changes. The official DLLs stay identical.
        releases = {1: RELEASES, 2: RELEASES}
        if pinned:
            dxvk, = (m for m in recipe["modules"] if m["type"] == "dxvk")
            dxvk["version"] = RELEASES["dxvk"].version
        print(f'revision={release_number} DXVK={RELEASES["dxvk"].version} pinned={bool(pinned)} '
              f'VKD3D-Proton={RELEASES["vkd3d-proton"].version} exeSha256={sha256_file(Path("direct3d.exe"))}')
        os.environ.pop("PYTHONPATH", None)
        cage = ["cage"]
    else:
        # Only the private copy of the catalog may contain the test release.
        old, current = catalogs(args.baseline)
        releases = {1: {p: Release(**rows[-1]) for p, rows in old.items()}, 2: RELEASES}
        assert releases[1] != releases[2]
        shutil.copytree(CATALOG.parents[1], work / "core", ignore=shutil.ignore_patterns("__pycache__"))
        catalog = work / "core/modules/direct3d.json"
        os.environ["PYTHONPATH"] = str(work) + os.pathsep + os.environ["PYTHONPATH"]
        cage = [sys.executable, "-m", "cage"]

    if args.release:
        assert json.loads(Path("proof.json").read_text()) == recipe
    else:
        write_json(Path("proof.json"), recipe)
        if args.prepare_release:
            return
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
        response = capture(label, [*cage, "components", "check", *inputs])
        print(json.dumps(response, sort_keys=True), flush=True)
        assert response["appId"] == app and response["version"] == recipe["version"]
        assert response["revision"] == revision and response["updatesAvailable"] == (releases[revision] != RELEASES)
        if response.get("source") == "deployed-flatpak":
            assert response["matchesActiveState"], response
        actual = {r["id"]: r for r in response["components"]}
        assert actual.keys() == RELEASES.keys()
        for name, row in actual.items():
            assert row["current"] == releases[revision][name].version and row["latest"] == RELEASES[name].version
            changed = row["current"] != row["latest"]
            assert row["updateAvailable"] == changed and row["action"] == ("rebuild" if changed else "current")
            assert row["pinned"] is (name in pinned) and row["implicit"] is False

    def build(revision):
        label = f"r{revision}"
        directory = work / label
        directory.mkdir()
        result = capture(label + "-build", [*cage, "build", "proof.json", "--workspace", work,
                                           "--output", directory, *build_args])
        bundle = Path(result["bundle"])
        recorded = json.loads((bundle / "metadata/provenance.json").read_text())["appBuild"]
        assert recorded["appRevision"] == revision
        assert recorded["components"] == {
            name: dict(version=item.version, sha256=item.sha256, pinned=name in pinned, implicit=False)
            for name, item in releases[revision].items()
        }
        if args.release and any(recorded[k] != proposal[k] for k in ("appRevision", "inputsSha256")):
            raise RuntimeError("build revision differs from the shared plan")
        print(f'{target} appRevision={recorded["appRevision"]} inputsSha256={recorded["inputsSha256"]}', flush=True)
        if target == "oci":
            package = bundle
            image = "localhost/cage-revisions/" + work.name.lower() + ":" + label
            if subprocess.run(["podman", "image", "exists", image]).returncode != 1:
                raise RuntimeError("Refuse to reuse an existing image tag")
            result = capture(label + "-export", [*cage, "export", "oci", bundle, "--graphics", "desktop",
                                                "--engine", "podman", "--context-dir", directory / "export",
                                                "--tag", image])
            plan = result["plan"]
            assert plan["labels"]["io.cage.app.revision"] == str(revision)
            assert json.loads(plan["labels"]["io.cage.components"]) == plan["components"]
        else:
            package = work / (label + (".flatpak" if target == "flatpak" else ".AppImage"))
            extra = (["--allow-host-access", "--tool-cache", os.environ.get("CAGE_TEST_TOOLS", work / "tools")]
                     if target == "appimage" else [])
            if target == "flatpak" and os.uname().machine == "x86_64":
                extra = ["--multiarch-for", app]
            receipt = capture(label + "-export", [*cage, "export", target, bundle, "--output", package,
                                                 "--context-dir", directory / "export", "--flatpak-store", store,
                                                 "--timeout", "1800", *extra], timeout=1900)
            plan = receipt["plan"]
            if target == "flatpak" and (args.release or revision == 1):
                branch = plan["target"]["branch"]
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-related",
                                "--or-update", "flathub", f"org.freedesktop.Platform.GL.default//{branch}"], check=True)
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-deps",
                                "--no-related", package], check=True)
            if target == "appimage" and (args.release or revision == 1):
                capture("install", [package, "--cage-install"], timeout=300)
        assert plan["appRevision"] == revision
        assert plan["components"] == recorded["components"]
        if not args.release and revision == 1:
            write_json(catalog, current)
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
            result = capture(label, [*cage, "run", package, "--graphics", "desktop", "--engine", "podman",
                                     "--network", "none", "--renderer", "software", "--timeout", "180",
                                     "--state-dir", state.parent, *(["--state-action", action] if action else [])])
            assert result["success"]
            output = result["stdout"] + "\n" + result["stderr"]
        else:
            if target == "appimage":
                command = [package, *(["--cage-" + action] if action else []), "--"]
            elif action:
                command = [*cage, action, "flatpak", package, "--previous-package", previous,
                           "--cache-dir", work / "recovery"]
            else:
                command = ["flatpak", "run", "--user", "--nodevice=dri", app]
            output = capture(label, command, combined=True, timeout=480)
        check(output, releases[revision])
        record = _read_generations(state)
        prefix = state / record["active"]
        verify_files(prefix, releases[revision])
        if target == "oci" and not release_number:
            assert prefix_target(prefix, "C:/installed.txt").read_bytes() == b"i686"
        if target != "oci":
            report(label + "-installed", [app, "--format", target], revision)
        print(f"{target} {label} passed revision {revision} at {prefix}", flush=True)
        return prefix

    if args.release:
        launch("release", args.release, build(args.release))
        return
    write_json(catalog, old)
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
    from compat.static_analysis import pe_file_machine
    for name, machine in (("direct3d.exe", 0x8664), ("direct3d32.exe", 0x14c)):
        path = prefix_target(prefix, "C:/Demo/" + name)
        assert sha256_file(path) == sha256_file(Path(name)) and pe_file_machine(path) == machine
    for release in releases.values():
        for member, digest in release.files.items():
            width, name = member.split("/")
            directory, machine = ("system32", 0x8664) if width == "x64" else ("syswow64", 0x14c)
            path = prefix_target(prefix, f"C:/windows/{directory}/{name}")
            assert sha256_file(path) == digest and pe_file_machine(path) == machine, path


if __name__ == "__main__":
    main()
