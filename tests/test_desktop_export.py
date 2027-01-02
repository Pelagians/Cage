"""Desktop target integrity, persistence, and existing-workflow boundaries."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import copy
import json
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
import zipfile

import pytest

from artifact.bundle import create_bundle
from artifact.inspection import verify_bundle
from artifact.desktop import (create_desktop_export_plan, desktop_target, seal_desktop_bundle,
                              stored_desktop_target, validate_desktop_recipe)
from artifact.flatpak import create_flatpak_export_plan, prepare_flatpak_context, stage_desktop_files
from artifact.oci import create_oci_export_plan, OCIExportError
from artifact.kube import create_kube_export_plan, KubeExportError
from builder.flatpak import build_flatpak_bundle, ensure_flatpak_refs, ensure_target, snapshot_sources
from core.manifest import Manifest, ManifestError, load_manifest
from core.media import stage_media
from runtime import desktop_launch
from runtime.desktop_launch import DesktopError, digest_json, initialize_state, inventory_tree, verify_inventory, windows_path, _run_application
from runtime.launcher import build_run_plan, RunError
from tests.bundle_fixtures import materialize_runnable_prefix
from tests.test_static_analysis import pe

ROOT = Path(__file__).resolve().parents[1]
FLATHUB = "flathub\thttps://dl.flathub.org/repo/"


@pytest.mark.parametrize(("error", "expected_fallback"), [
    ("Server returned HTTP 503", True),
    ("Invalid signature", False),
])
def test_arm_sdk_delta_fallback_preserves_commit_verification(error, expected_fallback):
    target = desktop_target("wine-arm64ec")
    installs = []

    def flatpak(arguments, *, store):
        operation, ref = arguments[0], arguments[-1]
        if operation == "remotes":
            return FLATHUB
        if operation == "info":
            if "--show-origin" in arguments:
                return target["remote"]
            if "org.freedesktop.Platform/" in ref:
                return target["platformCommit"]
            if not installs:
                raise DesktopError("SDK not installed")
            return "0" * 64
        if operation == "install":
            installs.append(arguments)
            if "--no-static-deltas" not in arguments:
                raise DesktopError(error)
        if operation == "update":
            assert f"--commit={target['sdkCommit']}" in arguments
            assert "--no-static-deltas" in arguments

    with patch("builder.flatpak.platform.machine", return_value="aarch64"), \
            patch("builder.flatpak.run_flatpak", side_effect=flatpak):
        result = "runtime identity mismatch" if expected_fallback else error
        with pytest.raises(DesktopError, match=result):
            ensure_target(target, ".unused")
    assert len(installs) == (2 if expected_fallback else 1)
    assert ("--no-static-deltas" in installs[-1]) is expected_fallback


@pytest.mark.parametrize("row", ["", "flathub\thttps://example.org/repo/", FLATHUB + "\tno-gpg-verify"])
def test_reused_store_requires_verified_flathub_before_install(row):
    with patch("builder.flatpak.run_flatpak", return_value=row) as command, pytest.raises(DesktopError):
        ensure_flatpak_refs(desktop_target(), ".unused")
    expected = ["remotes"] if row else ["remotes", "remote-add", "remotes"]
    assert [call.args[0][0] for call in command.call_args_list] == expected


@pytest.mark.parametrize("offline", [True, False])
def test_prepared_store_uses_exact_user_deployments_without_remote_changes(offline):
    target = desktop_target()
    pins = {
        "runtime/org.freedesktop.Platform/x86_64/26.08": target["platformCommit"],
        "runtime/org.freedesktop.Sdk/x86_64/26.08": target["sdkCommit"],
        "app/org.winehq.Wine/x86_64/stable": target["baseCommit"],
    }
    checked = set()

    def flatpak(arguments, *, store):
        assert "--user" in arguments
        if arguments[0] == "remotes":
            return "another\tfile:///local/\tno-gpg-verify\n" + FLATHUB
        assert arguments[0] == "info"
        ref = arguments[-1]
        if "--show-origin" in arguments:
            checked.add(ref)
            return "flathub"
        if "--show-runtime" in arguments:
            assert ref == "app/org.winehq.Wine/x86_64/stable"
            return "org.freedesktop.Platform/x86_64/26.08"
        assert "--show-commit" in arguments
        return pins[ref]

    with patch("builder.flatpak.platform.machine", return_value="x86_64"), \
            patch("builder.flatpak.platform.system", return_value="Linux"), \
            patch("builder.flatpak.run_flatpak", side_effect=flatpak):
        assert ensure_target(target, ".unused", offline=offline) == pins
    assert checked == set(pins)


@pytest.mark.parametrize("fault", ["wrong-origin", "wrong-before-update", "changed-origin", "missing-pin", "offline-mismatch"])
def test_flatpak_refused_before_using_unapproved_deployment(fault):
    target = desktop_target()
    ref = "runtime/org.freedesktop.Platform/x86_64/26.08"
    pin = target["platformCommit"]
    updates = []

    def flatpak(arguments, *, store):
        if arguments[0] == "remotes":
            return "flathub\thttps://flathub.org/repo/"
        if arguments[0] == "remote-add":
            assert fault != "offline-mismatch"
            return
        assert arguments[-1] == ref
        if "--show-origin" in arguments:
            return "other" if fault in ("wrong-origin", "wrong-before-update") or updates else "flathub"
        if "--show-commit" in arguments:
            return pin if fault == "wrong-origin" or updates else "0" * 64
        assert arguments[0] == "update" and f"--commit={pin}" in arguments
        updates.append(arguments)
        if fault == "missing-pin":
            raise DesktopError("Server returned status 404")

    with patch("builder.flatpak.run_flatpak", side_effect=flatpak), pytest.raises(DesktopError) as failure:
        ensure_flatpak_refs(target, ".unused", offline=fault == "offline-mismatch")
    assert f"flathub:{ref}@{pin}" in str(failure.value)
    if fault == "missing-pin":
        assert "404" in str(failure.value)
    assert len(updates) == int(fault in ("missing-pin", "changed-origin"))


def test_offline_missing_runtime_does_not_install():
    with patch("builder.flatpak.run_flatpak", side_effect=[FLATHUB, DesktopError("missing")]) as command, \
            pytest.raises(DesktopError, match="offline desktop runtime is missing"):
        ensure_flatpak_refs(desktop_target(), ".unused", offline=True)
    assert [call.args[0][0] for call in command.call_args_list] == ["remotes", "info"]


def test_beta_bundle_keeps_its_exact_pins_on_reexport(tmp_path):
    from artifact.appimage import create_appimage_export_plan
    previous = json.loads((ROOT / "runtime/legacy/desktop-wine-11.0.json").read_text())
    assert previous != desktop_target()
    bundle = bundle_at(tmp_path, target=previous)
    assert verify_bundle(bundle)["valid"]
    assert create_flatpak_export_plan(bundle)["target"] == previous
    assert create_appimage_export_plan(bundle, allow_host_access=True)["sourceTarget"] == previous
    with pytest.raises(DesktopError, match="unknown desktop runtime"):
        stored_desktop_target(Manifest.from_dict(app()), {**previous, "sdkCommit": desktop_target()["sdkCommit"]})


@pytest.mark.parametrize("graphics", ["x11", "wayland"])
def test_beta_arm_runtime_requires_the_exact_graphics_and_payload(graphics):
    from runtime.arm64ec import existing_runtime_target
    previous = json.loads((ROOT / "runtime/legacy/wine-arm64ec-11.20-fex-2610-exit1.json").read_text())
    manifest = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").to_dict()
    if graphics == "wayland":
        manifest["runtime"]["wineGraphics"] = graphics
        previous = dict(previous, graphics=graphics, id=previous["id"] + "-wayland")
    recipe = Manifest.from_dict(manifest).for_target("aarch64")
    assert existing_runtime_target(previous) == stored_desktop_target(recipe, previous) == previous
    assert previous != validate_desktop_recipe(recipe)
    for suffix in ("", "-cage1"):
        old = json.loads((ROOT / f"runtime/legacy/wine-arm64ec-11.20-fex-2610{suffix}.json").read_text())
        assert existing_runtime_target(old) == old
        with pytest.raises(DesktopError):
            stored_desktop_target(recipe, old)


def app():
    value = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").to_dict()
    value.pop("execution")
    value["name"] = "desktop-fixture"
    value.pop("sources")
    value.pop("modules")
    return value


@pytest.mark.parametrize("drift", [False, True])
def test_desktop_build_checks_snapshot_and_runtime_before_sealing(tmp_path, drift, monkeypatch):
    monkeypatch.setenv("CAGE_REVISION_DIR", str(tmp_path / "ledger"))
    raw = app()
    exe = raw["launch"]["entrypoint"]
    source = tmp_path / "app.exe"
    source.write_bytes(b"private")
    (tmp_path / "unrelated").touch()
    raw["sources"] = [dict(id="program", path=source.name, type="files",
                           policy="bring-your-own-files", sha256=hashlib.sha256(source.read_bytes()).hexdigest())]
    raw["modules"] = [dict(type="files", mappings=[dict(source=source.name, target=exe)])]

    def run(args, **kwargs):
        if args[-1] == "--version":
            return "wine-11.0"
        assert "--unshare=network" in args
        bundle = next((tmp_path / "out").iterdir())
        inputs = bundle / "build/inputs"
        assert list(inputs.iterdir()) == [inputs / source.name]
        assert (inputs / source.name).read_bytes() == source.read_bytes()
        materialize_runnable_prefix(bundle, entrypoint=exe)
        (bundle / "prefix/dosdevices").mkdir()
        (bundle / "prefix/dosdevices/c:").symlink_to("../drive_c")
        return "built"

    commits = [{}, {"runtime": "changed"} if drift else {}]
    with patch("builder.flatpak.ensure_target", side_effect=commits) as ensure, \
            patch("builder.flatpak.initialize_flatpak"), patch("builder.flatpak.run_flatpak", run):
        args = dict(workspace=tmp_path, store=tmp_path / "store")
        if drift:
            with pytest.raises(DesktopError, match="runtime changed"):
                build_flatpak_bundle(Manifest.from_dict(raw), tmp_path / "out", **args)
        else:
            build_flatpak_bundle(Manifest.from_dict(raw), tmp_path / "out", **args)
    assert ensure.call_args.kwargs["offline"]
    bundle = next((tmp_path / "out").iterdir())
    assert (bundle / "metadata/desktop-build.json").exists() == (not drift)
    assert verify_bundle(bundle)["runnable"] == (not drift)


def bundle_at(directory, machine=b"\x64\x86", *, target=None):
    manifest = Manifest.from_dict(app())
    bundle = create_bundle(manifest, Path(directory), dry_run=True)
    materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
    prefix = bundle / "prefix"
    (prefix / "dosdevices").mkdir()
    (prefix / "dosdevices/c:").symlink_to("../drive_c")
    executable = windows_path(prefix, manifest.launch.entrypoint)
    executable.write_bytes(pe(int.from_bytes(machine, "little")))
    target = target or desktop_target()
    seal_desktop_bundle(bundle, target, {"wineVersion": "wine-11.0"})
    (bundle / "metadata/execution-target.json").write_text(json.dumps(target))
    return bundle


@pytest.mark.parametrize("mismatch", ["exe", "prefix"])
def test_declared_width_is_required_for_runnable_bundle(tmp_path, monkeypatch, mismatch):
    fixture = app()
    fixture["execution"] = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").execution
    monkeypatch.setattr("platform.machine", lambda: "AMD64")
    monkeypatch.setattr("tests.test_desktop_export.app", lambda: fixture)
    bundle = bundle_at(tmp_path, b"\x4c\x01" if mismatch == "exe" else b"\x64\x86")
    if mismatch == "prefix":
        assert verify_bundle(bundle)["runnable"]
        for hive in (bundle / "prefix").glob("*.reg"):
            hive.write_bytes(hive.read_bytes().replace(b"win64", b"win32"))
        seal_desktop_bundle(bundle, desktop_target(), {"wineVersion": "wine-11.0"})
    assert not verify_bundle(bundle)["runnable"]
    with pytest.raises(DesktopError):
        create_desktop_export_plan(bundle)


def test_multiarch_needs_both_target_request_and_matching_flatpak_publisher(tmp_path, monkeypatch):
    from tests.test_first_launch import APP, COMMIT, REF, recipe
    from runtime.shared_flatpak.first_launch import compile_plan

    raw = recipe()[0]
    rows = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").to_dict()["execution"]["runtimeTargets"]
    raw["execution"] = dict(runtimeTargets=rows)
    amd = next(row for row in rows if row["architecture"] == "x86_64")
    arm = next(row for row in rows if row["architecture"] == "aarch64")
    amd["windowsArchitecture"] = arm["windowsArchitecture"] = "i386"
    assert "multiarchFor" not in compile_plan(raw, REF, COMMIT)[0]
    with pytest.raises(DesktopError, match="multiarch"):
        compile_plan(raw, REF, COMMIT, multiarch_for=APP)
    amd["flatpakMultiarchFor"] = APP
    for approval in (None, APP + "Other"):
        with pytest.raises(DesktopError, match="multiarch"):
            compile_plan(raw, REF, COMMIT, multiarch_for=approval)
    assert compile_plan(raw, REF, COMMIT, multiarch_for=APP)[0]["multiarchFor"] == APP
    assert "multiarchFor" not in compile_plan(raw, REF.replace("x86_64", "aarch64"), COMMIT)[0]
    arm["flatpakMultiarchFor"] = APP
    with pytest.raises(ManifestError, match="multiarch"):
        Manifest.from_dict(raw)
    del arm["flatpakMultiarchFor"]
    monkeypatch.setattr("platform.machine", lambda: "x86_64")
    fixture = app()
    amd["flatpakMultiarchFor"] = name = fixture["desktop"]["id"]
    fixture["execution"] = raw["execution"]
    monkeypatch.setattr("tests.test_desktop_export.app", lambda: fixture)
    bundle = bundle_at(tmp_path, b"\x4c\x01")
    for approval in (None, name + "Other"):
        with pytest.raises(DesktopError, match="multiarch"):
            create_flatpak_export_plan(bundle, multiarch_for=approval)
    assert "--allow=multiarch" in create_flatpak_export_plan(bundle, multiarch_for=name)["permissions"]


def test_flatpak_metainfo_and_shared_catalog(tmp_path):
    from datetime import date
    import gzip
    from xml.etree import ElementTree
    from artifact import shared_flatpak as publisher
    from tests.test_first_launch import APP, COMMIT, REF, recipe

    raw, _ = recipe()
    raw["desktop"]["name"] = "Editor & Viewer"
    raw["version"] = '1 & "2"'
    meta = Path("share/metainfo") / (APP + ".metainfo.xml")
    eager = tmp_path / "eager"
    stage_desktop_files(eager, {"desktop": Manifest.from_dict(raw).desktop}, "cage-desktop-launch")
    plain = (eager / meta).read_bytes()
    assert plain.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n<component ')
    assert b"<releases>" not in plain

    shared = tmp_path / "shared"
    with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
          patch.object(publisher, "_signed"), patch.object(subprocess, "run")):
        publisher.stage_application(shared, raw, REF, COMMIT, updates=dict(profile="editor/v1", settings=[], documents=[]),
                                    reviewer=b"test", sign=None, release_date=date(2026, 12, 27))
    body = (shared / "files" / meta).read_bytes()
    assert body.startswith(b"\n<component ")
    component = ElementTree.fromstring(body)
    assert component.findtext("name") == raw["desktop"]["name"]
    assert component.find("releases/release").attrib == {"version": raw["version"], "date": "2026-12-27"}
    catalog = shared / "files/share/app-info/xmls" / (APP + ".xml.gz")
    assert catalog.read_bytes() == gzip.compress(b"<components>" + body + b"</components>", mtime=0)


def test_incomplete_composition_preserves_catalog(tmp_path, monkeypatch):
    recipe = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml")
    app = recipe.desktop["id"]
    share = tmp_path / "files/share"
    stage_desktop_files(share.parent, {"desktop": recipe.desktop}, "cage-desktop-launch")
    xml = f"xml/{app}.xml.gz"
    small = f"icons/{app}/64x64/{app}.png"
    large = f"icons/{app}/128x128/{app}.png"
    outputs = tmp_path / "outputs"
    staged = []
    for name in (xml, small, large):
        path = outputs / name
        path.parent.mkdir(parents=True)
        path.write_bytes(b"new")
        target = share / "app-info" / name.replace("xml/", "xmls/").replace(f"icons/{app}/", "icons/flatpak/")
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        staged.append(target)

    # Even a successful composer can omit a requested size.
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setenv("TMPDIR", str(scratch))
    (tmp_path / "desktop-file-validate").symlink_to("/bin/true")
    composer = tmp_path / "appstreamcli"
    composer.write_text("""#!/bin/sh
set -e
[ "$1" = compose ] || exit 0
for arg do
    case "$arg" in
        --result-root=*) mkdir "${arg#*=}/share"; cp -R "$outputs" "${arg#*=}/share/swcatalog" ;;
    esac
done
exit "$status"
""")
    composer.chmod(0o755)

    def refused(status=0):
        command = [ROOT / "scripts/compose-flatpak-catalog.sh", share.parent, app]
        env = dict(os.environ, outputs=str(outputs), status=str(status))
        assert subprocess.run(command, env=env).returncode != 0
        assert all(path.read_bytes() == b"old" for path in staged)
        assert not list(scratch.iterdir())

    refused(status=1)
    for name in (xml, small, large):
        path = outputs / name
        path.unlink()
        refused()
        path.touch()
        refused()
        path.unlink()
        path.symlink_to(composer)
        refused()
        path.unlink()
        path.write_bytes(b"new")


def test_compose_shared_flatpak_catalog(tmp_path):
    from datetime import date, datetime, timezone
    import struct
    import gzip
    import shutil
    from xml.etree import ElementTree

    if not shutil.which("desktop-file-validate") or not shutil.which("appstreamcli"):
        pytest.skip("needs desktop-file-utils and AppStream")
    if subprocess.run(["appstreamcli", "compose", "--help"], capture_output=True).returncode:
        pytest.skip("needs the AppStream Compose add-on")

    recipe = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml")
    app = recipe.desktop["id"]
    files = tmp_path / "staged café"
    stage_desktop_files(files, {"desktop": recipe.desktop}, "cage-desktop-launch",
                        release=(recipe.version, date(2026, 12, 27)))
    command = [ROOT / "scripts/compose-flatpak-catalog.sh", files, app]
    subprocess.run(command, check=True)
    info = files / "share/app-info"
    catalog = info / "xmls" / (app + ".xml.gz")
    original = catalog.read_bytes()
    component = ElementTree.fromstring(gzip.decompress(original)).find("component")
    assert component.findtext("id") == app
    release = component.find("releases/release")
    assert release.get("version") == recipe.version
    assert datetime.fromtimestamp(int(release.attrib["timestamp"]), timezone.utc).date() == date(2026, 12, 27)
    assert {node.text for node in component.findall("categories/category")} == set(recipe.desktop["categories"])
    icons = component.findall("icon[@type='cached']")
    assert {icon.get("width") for icon in icons} == {"64", "128"}
    for icon in icons:
        size = icon.get("width")
        assert icon.text == app + ".png"
        png = (info / "icons/flatpak" / f"{size}x{size}" / icon.text).read_bytes()
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        assert struct.unpack(">II", png[16:24]) == (int(size), int(size))

    before = {path: path.read_bytes() for path in info.rglob("*.png")}
    subprocess.run(command, check=True)
    assert all(path.read_bytes() == body for path, body in before.items())
    assert gzip.decompress(catalog.read_bytes()) == gzip.decompress(original)
    repeated = catalog.read_bytes()
    assert subprocess.run([*command[:-1], "../" + app]).returncode == 2
    for path in (f"applications/{app}.desktop", f"metainfo/{app}.metainfo.xml",
                 f"icons/hicolor/scalable/apps/{app}.svg"):
        source = files / "share" / path
        body = source.read_bytes()
        source.unlink()
        assert subprocess.run(command).returncode != 0
        assert catalog.read_bytes() == repeated
        source.write_bytes(body)


@pytest.mark.parametrize("mono", [False, True])
def test_flatpak_stages_its_own_seed_inventory(tmp_path, mono):
    bundle = bundle_at(tmp_path)
    prefix = bundle / "prefix"
    (prefix / "drive_c").chmod(0o700)
    (prefix / "user.reg").chmod(0o600)
    (prefix / "system.reg").chmod(0o744)
    evidence = {"wineVersion": "wine-11.0"}
    if mono:
        evidence["foundation"] = {"construction": {"format": "flatpak"}}
    original = seal_desktop_bundle(bundle, desktop_target(), evidence)["inventory"]

    def initialize(path, *args):
        (path / "files/bin").mkdir(parents=True)

    with patch("builder.desktop_mono.validate_requests"):
        plan = create_flatpak_export_plan(bundle)
    with patch("artifact.flatpak.initialize_flatpak", side_effect=initialize), \
            patch("artifact.flatpak.run_flatpak", return_value=str(tmp_path / "platform")), \
            patch("artifact.flatpak.stage_desktop_fonts"):
        build = prepare_flatpak_context(bundle, plan, tmp_path / "context", store=tmp_path / "store")

    metadata = build / "files/share/cage" / plan["desktop"]["id"]
    inventory = json.loads((metadata / "seed-inventory.json").read_text())
    modes = {row["path"]: row["mode"] for row in inventory}
    assert plan["sourceBundleSeedDigest"] == digest_json(original)
    assert plan["seedDigest"] == digest_json(inventory) != plan["sourceBundleSeedDigest"]
    assert json.loads((metadata / "desktop.json").read_text()) == plan
    assert modes["drive_c"] == modes["system.reg"] == 0o755
    assert modes["user.reg"] == 0o644
    assert (metadata / "seed/dosdevices/c:").readlink() == Path("../drive_c")
    verify_inventory(metadata / "seed", inventory)
    verify_inventory(prefix, original)


def test_appimage_seals_extracted_directories_without_changing_private_files(tmp_path):
    from artifact.appimage import create_appimage_export_plan
    from artifact.desktop import stage_desktop_seed

    bundle = bundle_at(tmp_path)
    prefix = bundle / "prefix"
    (prefix / "drive_c").chmod(0o700)
    (prefix / "user.reg").chmod(0o600)
    original = seal_desktop_bundle(bundle, desktop_target(), {})["inventory"]
    plan = create_appimage_export_plan(bundle, allow_host_access=True)
    assert plan["sourceBundleSeedDigest"] == digest_json(original)
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    stage_desktop_seed(bundle, metadata, plan)
    inventory = json.loads((metadata / "seed-inventory.json").read_text())
    assert digest_json(inventory) == plan["seedDigest"]
    modes = {row["path"]: row["mode"] for row in inventory}
    assert modes["drive_c"] == 0o755
    assert modes["user.reg"] == 0o600
    verify_inventory(metadata / "seed", inventory)
    verify_inventory(prefix, original)

    # Do not let packaging permissions conceal a changed source after planning.
    (prefix / "drive_c").chmod(0o755)
    with pytest.raises(DesktopError, match="inventory mismatch"):
        stage_desktop_seed(bundle, tmp_path / "retry", plan)


@pytest.mark.parametrize(("locks", "environment", "overrides"), [
    ({"sourceXdt": {}}, {}, "winemenubuilder.exe=d;mscoree=b;mshtml="),
    ({}, {}, "winemenubuilder.exe=d;mscoree,mshtml="),
    ({"sourceXdt": {}}, {"WINEDLLOVERRIDES": ""}, ""),
])
def test_desktop_launch_preserves_the_selected_mscoree_policy(tmp_path, locks, environment, overrides):
    prefix = tmp_path / "prefix"
    (prefix / "dosdevices").mkdir(parents=True)
    (prefix / "drive_c").mkdir()
    (prefix / "drive_c/tool.exe").touch()
    plan = {
        "format": "flatpak",
        "layout": {"runtime": "/app"},
        "target": {"wine": "bin/wine", "wineserver": "bin/wineserver", "graphics": "x11"},
        "environment": environment,
        "foundation": {"construction": {"componentLocks": locks}},
        "launch": {"entrypoint": r"C:\tool.exe"},
    }
    with patch.object(desktop_launch, "assert_quiescent"), \
            patch.object(desktop_launch, "prepare_generation", return_value=(prefix, None)), \
            patch.object(desktop_launch, "configure_fonts"), \
            patch.object(desktop_launch, "configure_display"), \
            patch.object(desktop_launch, "_run_application", return_value=0) as launch:
        desktop_launch._launch_locked(None, [], plan, [], tmp_path, None, None, None, None)
    assert launch.call_args.args[2]["WINEDLLOVERRIDES"] == overrides


def initialize_worker(values):
    seed, inventory, state, identity = values
    return str(initialize_state(seed, inventory, state, identity))


class DesktopContractTests(unittest.TestCase):
    def test_cli_desktop_dry_run_does_not_materialize_a_bundle(self):
        with tempfile.TemporaryDirectory() as td:
            output = Path(td) / "absent"
            result = subprocess.run([sys.executable, "-m", "cage", "build",
                "recipes/notepadplusplus-portable.cage.yaml", "--target", "flatpak", "--dry-run",
                "--output", str(output)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            from runtime.catalog import host_architecture
            import platform
            self.assertEqual(json.loads(result.stdout)["target"]["architecture"], host_architecture(platform.machine()))
            self.assertFalse(output.exists())

    def test_metadata_roundtrip_and_strict_validation(self):
        value = app()
        self.assertEqual(Manifest.from_dict(value).to_dict(), value)
        for key, invalid in (("id", "org.example/escape"), ("documentsDirectory", "../Secrets"), ("name", "bad\nExec=evil")):
            candidate = copy.deepcopy(value)
            candidate["desktop"][key] = invalid
            with self.assertRaises(ManifestError):
                Manifest.from_dict(candidate)

    def test_target_rejects_foundation_and_unqualified_runtime_features(self):
        value = app()
        for changed in ({"runtime": {**value["runtime"], "version": "latest"}},
                        {"runtime": {**value["runtime"], "network": "bridge"}},
                        {"modules": [{"type": "script", "run": "true", "outputs": ["/opt/example"]}]},
                        {"launch": {**value["launch"], "env": {"WINEPREFIX": "/tmp/other"}}}):
            with self.assertRaises(DesktopError):
                validate_desktop_recipe(Manifest.from_dict({**value, **changed}))
        foundation = load_manifest(ROOT / "recipes/7zip.cage.yaml")
        with self.assertRaises(DesktopError):
            validate_desktop_recipe(foundation)

    def test_tampered_same_length_executable_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = bundle_at(td)
            plan = create_desktop_export_plan(bundle)
            executable = windows_path(bundle / "prefix", plan["launch"]["entrypoint"])
            data = bytearray(executable.read_bytes()); data[-1] ^= 1
            executable.write_bytes(data)
            self.assertFalse(verify_bundle(bundle)["valid"])
            with self.assertRaises(DesktopError):
                create_desktop_export_plan(bundle)

    def test_native_wine_accepts_wow64_and_rejects_other_pe_architectures(self):
        for machine in (b"\x64\x86", b"\x4c\x01"):
            with self.subTest(machine=machine), tempfile.TemporaryDirectory() as td:
                self.assertEqual(create_desktop_export_plan(bundle_at(td, machine))["target"]["architecture"], "x86_64")
        for machine in (b"\x64\xaa", b"\xc4\x01", b"\0\0"):
            with self.subTest(machine=machine), tempfile.TemporaryDirectory() as td:
                with self.assertRaisesRegex(DesktopError, "architecture is unsupported"):
                    create_desktop_export_plan(bundle_at(td, machine))

    def test_old_bundle_cannot_be_silently_rebound(self):
        with tempfile.TemporaryDirectory() as td:
            manifest = Manifest.from_dict(app())
            bundle = create_bundle(manifest, Path(td), dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
            self.assertTrue(verify_bundle(bundle)["valid"])
            with self.assertRaisesRegex(DesktopError, "no qualified desktop build"):
                create_desktop_export_plan(bundle)

    def test_container_and_oci_reject_desktop_bundles(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = bundle_at(td)
            with self.assertRaises(RunError):
                build_run_plan(bundle)
            with self.assertRaises(OCIExportError):
                create_oci_export_plan(bundle, tag="test:desktop")
            with self.assertRaises(KubeExportError):
                create_kube_export_plan(bundle, image="example.invalid/app@sha256:" + "a" * 64)

    def test_runtime_and_recipe_seals_are_checked(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = bundle_at(td)
            receipt = bundle / "metadata/desktop-build.json"
            payload = json.loads(receipt.read_text())
            payload["target"]["baseCommit"] = "0" * 64
            receipt.write_text(json.dumps(payload))
            with self.assertRaises(DesktopError):
                create_desktop_export_plan(bundle)

    def test_flatpak_layout_uses_one_helper_and_narrow_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = bundle_at(td)
            plan = create_flatpak_export_plan(bundle)
            def initialize(path, *args):
                (path / "files/bin").mkdir(parents=True)
            with patch("artifact.flatpak.initialize_flatpak", side_effect=initialize), \
                    patch('artifact.flatpak.run_flatpak', return_value=str(Path(td) / 'platform')), \
                    patch('artifact.flatpak.stage_desktop_fonts'):
                build = prepare_flatpak_context(bundle, plan, Path(td) / "context", store=Path(td) / "store")
            self.assertIn("--unshare=network", plan["permissions"])
            self.assertNotIn("--filesystem=home", plan["permissions"])
            self.assertTrue((build / "files/libexec/cage-desktop-launch.py").is_file())
            self.assertNotIn("cage.cli", (build / "files/libexec/cage-desktop-launch.py").read_text())
            self.assertTrue((build / "files/share/applications" / (plan["desktop"]["id"] + ".desktop")).is_file())


class DesktopStateTests(unittest.TestCase):
    def test_second_launch_cannot_stop_an_active_application(self):
        started, release = threading.Event(), threading.Event()
        calls = []
        def execute(command, **kwargs):
            calls.append(command)
            if command[0] == "fake-wine":
                started.set()
                self.assertTrue(release.wait(5))
            return subprocess.CompletedProcess(command, 0)
        with tempfile.TemporaryDirectory() as td, patch("runtime.desktop_launch.subprocess.run", side_effect=execute):
            root = Path(td)
            with ThreadPoolExecutor(1) as pool:
                first = pool.submit(_run_application, ["fake-wine", "App.exe"], "server", {}, root, root)
                self.assertTrue(started.wait(5))
                try:
                    with self.assertRaisesRegex(DesktopError, "already running"):
                        _run_application(["fake-wine", "App.exe"], "server", {}, root, root)
                    self.assertEqual(len(calls), 1, "a rejected launch must not terminate the active prefix")
                finally:
                    release.set()
                self.assertEqual(first.result(), 0)
            self.assertIn(["server", "-k"], calls)

    def seed(self, directory):
        root = Path(directory) / "seed"
        (root / "drive_c").mkdir(parents=True)
        (root / "drive_c/document").write_text("seed")
        return root, inventory_tree(root)

    def test_state_retains_app_changes_and_refuses_new_generation(self):
        with tempfile.TemporaryDirectory() as td:
            seed, inventory = self.seed(td)
            state = Path(td) / "state"
            identity = {"seed": digest_json(inventory), "runtime": "pinned"}
            prefix = initialize_state(seed, inventory, state, identity)
            (prefix / "drive_c/document").write_text("saved user settings")
            self.assertEqual(initialize_state(seed, inventory, state, identity), prefix)
            self.assertEqual((prefix / "drive_c/document").read_text(), "saved user settings")
            with self.assertRaisesRegex(DesktopError, "different seed/runtime"):
                initialize_state(seed, inventory, state, {"seed": "new"})
            verify_inventory(seed, inventory)

    def test_concurrent_first_use_and_interrupted_receipt_recover(self):
        with tempfile.TemporaryDirectory() as td:
            seed, inventory = self.seed(td)
            state = Path(td) / "state"
            values = (seed, inventory, state, {"seed": digest_json(inventory)})
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(initialize_worker, [values, values]))
            self.assertEqual(results[0], results[1])
            (state / "state.json").unlink()
            self.assertEqual(initialize_state(*values), Path(results[0]))

    def test_partial_copy_recovers_and_tampered_seed_fails(self):
        with tempfile.TemporaryDirectory() as td:
            seed, inventory = self.seed(td)
            state = Path(td) / "state"
            (state / "prefix.partial").mkdir(parents=True)
            (state / "prefix.partial/truncated").touch()
            prefix = initialize_state(seed, inventory, state, {"seed": "one"})
            self.assertFalse((prefix / "truncated").exists())
            self.assertTrue((state / "prefix.partial/truncated").exists())
            (seed / "drive_c/document").write_text("evil")
            with self.assertRaisesRegex(DesktopError, "inventory mismatch"):
                initialize_state(seed, inventory, Path(td) / "another", {"seed": "one"})

    def test_escaping_links_special_files_and_paths_fail(self):
        with tempfile.TemporaryDirectory() as td:
            seed, _ = self.seed(td)
            (seed / "escape").symlink_to("../../outside")
            with self.assertRaises(DesktopError):
                inventory_tree(seed)
            (seed / "escape").unlink()
            os.mkfifo(seed / "fifo")
            with self.assertRaisesRegex(DesktopError, "special payload"):
                inventory_tree(seed)
            for path in ("C:/../outside", "Z:/file", "C:/folder/../../secret"):
                with self.assertRaises(DesktopError):
                    windows_path(seed, path)

    def test_unpinned_directory_input_is_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            manifest = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml")
            workspace = Path(td) / "workspace"
            (workspace / manifest.modules[0].mappings[0]["source"]).mkdir(parents=True)
            with self.assertRaisesRegex(DesktopError, "media staging"):
                snapshot_sources(manifest, workspace, Path(td) / "inputs")

    def test_staged_directory_is_bound_to_archive_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            workspace = Path(td) / "workspace"
            archive = workspace / "sources/pinned.zip"
            archive.parent.mkdir(parents=True)
            with zipfile.ZipFile(archive, "w") as handle:
                handle.writestr("config.txt", "good")
            media = stage_media(archive, name="input", workspace=workspace)
            value = app()
            value["sources"] = [{"id": "input", "type": "archive", "policy": "synthetic-fixture",
                                  "path": "sources/pinned.zip", "sha256": hashlib.sha256(archive.read_bytes()).hexdigest()}]
            value["modules"] = [{"type": "files", "mappings": [{"source": "sources/input/media",
                                  "target": "C:/Program Files/App", "mode": "merge"}]}]
            manifest = Manifest.from_dict(value)
            snapshot_sources(manifest, workspace, Path(td) / "good")
            (Path(media["stagedPath"]) / "config.txt").write_text("evil")
            with self.assertRaisesRegex(DesktopError, "inventory mismatch"):
                snapshot_sources(manifest, workspace, Path(td) / "tampered")


if __name__ == "__main__":
    unittest.main()
