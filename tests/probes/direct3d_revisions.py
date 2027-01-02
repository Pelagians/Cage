"""Direct3D smoke, translator upgrades and a switch from pinned to automatic DXVK."""
import argparse
from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from uuid import uuid4

from core.modules.direct3d import CATALOG, RELEASES, Release
from core.sources import sha256_file
from core.windows_paths import prefix_target
from runtime.desktop_launch import _read_generations
from runtime.release_candidate import write_json
from scripts.flatpak_consumer import private_home
from scripts.qualification import check_space, podman_image, prune_export, retire_stage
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


def capture(label, args, *, combined=False, timeout=1800, env=None):
    print(f"Running {label} ({check_space('.')['freeBefore'] / 2**30:.1f} GiB free)", flush=True)
    path = Path(os.environ["CAGE_TEST_EVIDENCE"]) / (label + (".log" if combined else ".json"))
    with path.open("xb") as log, tempfile.TemporaryDirectory(dir=Path.cwd()) as temporary:
        # Keep large AppImage extractions on disk and retire each after shutdown.
        result = subprocess.run(args, env={**(env or os.environ), "TMPDIR": temporary}, timeout=timeout,
                                stdout=log, stderr=subprocess.STDOUT if combined else None)
    output = path.read_text(errors="replace")
    if result.returncode:
        raise RuntimeError(f"{label} exited {result.returncode}\n{output[-3000:]}")
    return output if combined else json.loads(output)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--smoke", action="store_true")
    mode.add_argument("--prepare-release", type=int, choices=(1, 2))
    mode.add_argument("--release", type=int, choices=(1, 2))
    parser.add_argument("--target", choices=("oci", "flatpak", "appimage"))
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("image", nargs="?")
    args = parser.parse_args()
    if args.smoke and not args.target:
        args.target = "oci"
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
    app = "local.cage.Direct3DRelease" if release_number else "local.cage.Direct3DRevision" + uuid4().hex
    recipe = probe_recipe(revision_app_id=None if args.smoke else app,
                          installer=target == "oci" and not (release_number or args.smoke))
    app = recipe["desktop"]["id"]
    cage = [sys.executable, "-m", "cage"]
    pinned = {"dxvk"} if release_number == 1 else set()
    if args.smoke:
        releases = {1: RELEASES}
    elif release_number:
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

    if args.release:
        assert json.loads(Path("proof.json").read_text()) == recipe
    else:
        write_json(Path("proof.json"), recipe)
        if args.prepare_release:
            return
    evidence = Path(os.environ["CAGE_TEST_EVIDENCE"])
    shutil.copyfile("proof.json", evidence / "proof.json")
    launch_env = None
    if target == "oci":
        state = work / "state" / app
        build_args = ["--engine", "podman", *(["--runtime-image", args.image] if args.image else [])]
    else:
        # Keep the checked translator archive cache. All consumer writes,
        # including ~/.var/app, belong to this invocation.
        cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "cage"
        home = private_home(work, runtime=False)
        consumer = Path(os.environ["FLATPAK_USER_DIR"])
        store = Path(os.environ.get("CAGE_TEST_STORE", consumer))
        build_args = ["--target", target, "--flatpak-store", store, "--module-cache-dir", cache]
        os.environ.update(CAGE_RENDERER="software", CAGE_GRAPHICS_DIAGNOSTICS="1")
        if target == "flatpak":
            state = home / ".var/app" / app / "data" / app
            if store != consumer:
                # Use a borrowed build store for the runtime only. Deploy the
                # app and GL extension in our own fresh user installation.
                launch_env = dict(os.environ, FLATPAK_SYSTEM_DIR=str(store))
        else:
            os.environ["APPIMAGE_EXTRACT_AND_RUN"] = "1"
            state = Path(os.environ["XDG_DATA_HOME"]) / "cage/appimage" / app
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
        label = "" if args.smoke else f"r{revision}-"
        directory = work / ("dist" if args.smoke else f"r{revision}")
        directory.mkdir()
        result = capture(label + "build", [*cage, "build", "proof.json", "--workspace", work,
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
        context = directory / "export"
        if target == "oci":
            if args.smoke:
                return bundle
            package = bundle
            image = "localhost/cage-revisions:" + uuid4().hex
            extra = ["--graphics", "desktop", "--engine", "podman", "--tag", image]
        else:
            package = work / (("probe" if args.smoke else f"r{revision}") +
                              (".flatpak" if target == "flatpak" else ".AppImage"))
            extra = ["--output", package, "--flatpak-store", store, "--timeout", "1800"]
            if target == "appimage":
                extra.extend(["--allow-host-access", "--tool-cache", os.environ.get("CAGE_TEST_TOOLS", work / "tools")])
            elif os.uname().machine == "x86_64":
                extra.extend(["--multiarch-for", app])
        with podman_image(image, context) if target == "oci" else nullcontext():
            result = capture(label + "export", [*cage, "export", target, bundle, "--context-dir", context, *extra],
                             timeout=1900)
            prune_export(context, evidence / (label + "storage.json"))
            plan = result["plan"]
            assert plan["appRevision"] == revision and plan["components"] == recorded["components"]
            if target == "oci":
                assert plan["labels"]["io.cage.app.revision"] == str(revision)
                assert json.loads(plan["labels"]["io.cage.components"]) == plan["components"]
            if target == "flatpak" and (args.release or revision == 1):
                if launch_env:
                    subprocess.run(["flatpak", "remote-add", "--user", "flathub", plan["target"]["remoteUrl"]],
                                   check=True, env=launch_env)
                branch = plan["target"]["branch"]
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-related",
                                "--or-update", "flathub", f"org.freedesktop.Platform.GL.default//{branch}"],
                               check=True, env=launch_env)
                subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", "--no-deps",
                                "--no-related", package], check=True, env=launch_env)
            if target == "appimage" and not args.smoke and (args.release or revision == 1):
                capture("install", [package, "--cage-install"], timeout=300)
            if not args.smoke:
                if not args.release and revision == 1:
                    write_json(catalog, current)
                report(label + "components", [bundle], revision)
                if target == "oci":
                    report(label + "image", [image, "--format", "oci", "--engine", "podman"], revision)
                else:
                    report(label + "package", [package], revision)
        # Only the OCI launch still needs its source bundle.
        retire_stage(context if target == "oci" else directory)
        return package

    def launch(label, revision, package, action=None, previous=None):
        if target == "oci":
            persistent = [] if args.smoke else ["--state-dir", state.parent]
            result = capture(label, [*cage, "run", package, "--graphics", "desktop", "--engine", "podman",
                                     "--network", "none", "--renderer", "software", "--timeout",
                                     "120" if args.smoke else "180", *persistent,
                                     *(["--state-action", action] if action else [])])
            assert result["success"]
            output = result["stdout"] + "\n" + result["stderr"]
            (evidence / (label + ".log")).write_text(output)
        else:
            if target == "appimage":
                command = [package, *(["--cage-" + action] if action else []), "--"]
            elif action:
                command = [*cage, action, "flatpak", package, "--previous-package", previous,
                           "--cache-dir", work / "recovery"]
            else:
                command = ["flatpak", "run", "--user", "--nodevice=dri", app]
            output = capture(label, command, combined=True, timeout=180 if args.smoke else 480, env=launch_env)
        check(output, releases[revision])
        if args.smoke:
            return
        record = _read_generations(state)
        prefix = state / record["active"]
        verify_files(prefix, releases[revision])
        if target == "oci" and not release_number:
            assert prefix_target(prefix, "C:/installed.txt").read_bytes() == b"i686"
        if target != "oci":
            report(label + "-installed", [app, "--format", target], revision)
        print(f"{target} {label} passed revision {revision} at {prefix}", flush=True)
        return prefix

    if args.smoke or args.release:
        revision = args.release or 1
        launch("run" if args.smoke else "release", revision, build(revision))
        return
    write_json(evidence / "baseline-catalog.json", old)
    write_json(evidence / "candidate-catalog.json", current)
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
