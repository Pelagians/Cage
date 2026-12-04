#!/usr/bin/env python3
"""Host-only ARM64EC desktop proof with a separate Weston and X11 control."""

import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import stat
import subprocess
import sys
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from artifact.appimage import appimage_target, tools_lock
from artifact.desktop import validate_desktop_recipe
from core.manifest import Manifest, load_manifest
from core.sources import prepare_portable_source, sha256_file
from runtime import arm64ec
from runtime.desktop_launch import (
    DesktopError, digest_json, inventory_tree, plan_identity,
    runtime_migration_rule, verify_wayland_driver,
)


def run(*args, env=None, timeout=90):
    return subprocess.check_output(args, text=True, env=env, timeout=timeout).strip()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def window(pattern):
    handles = run("xdotool", "search", "--onlyvisible", "--name", pattern).splitlines()
    if len(handles) != 1:
        raise RuntimeError(f"expected one window matching {pattern}, found {handles}")
    return handles[0]


def application_modules(trace):
    modules = {}
    for pid, name in re.findall(
        r'(?im)^([0-9a-f]+):[0-9a-f]+:trace:loaddll:build_module Loaded L"[^"\r\n]*\\([^"\\\r\n]+)"',
        trace,
    ):
        modules.setdefault(pid, set()).add(name.lower())
    applications = [loaded for loaded in modules.values() if "notepad++.exe" in loaded]
    assert len(applications) == 1, "expected exactly one Notepad++ Wine process in the loader trace"
    return applications[0]


def session(gui, command, label, document, evidence, env, *, compositor=None, compositor_window=None):
    wayland = compositor is not None
    offset = compositor.stat().st_size if wayland else 0
    expected = document.read_text() + label.replace("-", " ") + "\n"
    log = evidence / (label + ".log")
    with log.open("wb") as output:
        process = subprocess.Popen([*command, str(document)], env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            def rendered():
                if process.poll() is not None:
                    raise RuntimeError(f"{label}: application stopped before rendering ({process.returncode})")
                if not wayland:
                    return window(re.escape(document.name) + r".*Notepad\+\+")
                with compositor.open("rb") as source:
                    source.seek(offset)
                    observations = source.read().decode(errors="replace")
                if (re.search(r'\.set_title\("[^"]*' + re.escape(document.name) + r'[^"]*Notepad\+\+', observations)
                        and re.search(r"wl_surface[@#]\d+\.attach\(wl_buffer", observations)):
                    (evidence / (label + "-compositor.log")).write_text(observations)
                    return compositor_window
                return None

            handle = gui.wait_for(rendered, label + " application window", seconds=180)
            gui.focus_editor(handle)
            run("xdotool", "key", "--clearmodifiers", "ctrl+End")
            run("xdotool", "type", "--clearmodifiers", "--delay", "40", label.replace("-", " "))
            run("xdotool", "key", "--clearmodifiers", "Return", "ctrl+s")
            gui.wait_for(lambda: document.read_text() == expected, label + " exact saved text", seconds=25)
            # Invoke Notepad++ File > Exit. An outer window manager would
            # interpret Alt+F4 as closing the entire nested compositor.
            run("xdotool", "key", "--clearmodifiers", "--delay", "200", "alt+f", "End", "Return")
            assert process.wait(timeout=90) == 0, f"{label}: nonzero shutdown"
        finally:
            if process.poll() is None:
                # Clean up only this disposable launched process.
                process.terminate()
                process.wait(timeout=10)
    modules = application_modules(log.read_text(errors="replace"))
    loaded = modules & {"winewayland.drv", "winex11.drv"}
    assert loaded == ({"winewayland.drv"} if wayland else {"winex11.drv"}), (label, loaded)
    assert "libarm64ecfex.dll" in modules, label
    return {"backend": "wayland" if wayland else "x11", "loadedDrivers": sorted(loaded),
            "translationModule": "libarm64ecfex.dll", "savedSha256": sha256_file(document), "exitCode": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--evidence", type=Path, required=True)
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true" or platform.machine() != "aarch64" or os.getuid() == 0:
        parser.error("requires a disposable ARM64 GitHub-hosted job")
    from importlib.util import module_from_spec, spec_from_file_location
    spec = spec_from_file_location("desktop_gui", ROOT / "scripts/test-flatpak-poc.py")
    gui = module_from_spec(spec)
    spec.loader.exec_module(gui)
    work, evidence = args.workspace.resolve(), args.evidence.resolve()
    work.mkdir(mode=0o700)
    evidence.mkdir(parents=True)
    store = work / "flatpak"
    env = {**os.environ, "FLATPAK_USER_DIR": str(store), "XDG_DATA_HOME": str(work / "data"),
           "APPIMAGE_EXTRACT_AND_RUN": "1"}
    manifest = load_manifest(ROOT / "recipes/notepadplusplus-portable-arm64.cage.yaml")
    raw = manifest.to_dict()
    raw.get("compatibility", {}).pop("schemaVersion", None)
    app = raw["desktop"]["id"] + ".HostedWayland"
    raw["desktop"]["id"] = app
    # Attribute drivers to the actual editor process. Wine startup helpers
    # may probe and unload winex11 before the editor opens its native surface.
    raw["launch"]["env"] = {"WINEDEBUG": "+pid,+loaddll"}
    raw["entrypoints"][0]["env"] = raw["launch"]["env"]
    write(evidence / "application-source.json",
          prepare_portable_source(manifest, workspace=work, stage_name="notepadplusplus-portable"))

    def build(label):
        recipe = work / (label + ".json")
        output = work / label
        write(recipe, raw)
        with (evidence / (label + "-build.log")).open("wb") as log:
            subprocess.run([sys.executable, "-m", "cage", "build", str(recipe),
                            "--workspace", str(work), "--target", "flatpak", "--flatpak-store",
                            str(store), "--output", str(output)],
                           env=env, stdout=log, stderr=subprocess.STDOUT,
                           check=True, timeout=1500)
        return output / (manifest.name + "-" + manifest.version)

    def export(bundle, label):
        outputs = {}
        for kind, suffix in (("flatpak", ".flatpak"), ("appimage", ".AppImage")):
            package = work / (label + suffix)
            options = ["--allow-host-access"] if kind == "appimage" else []
            subprocess.run([sys.executable, "-m", "cage", "export", kind, str(bundle),
                            "--flatpak-store", str(store), "--timeout", "1800", "--output", str(package),
                            *options], check=True, timeout=1900)
            receipt = json.loads(Path(str(package) + ".json").read_text())
            assert receipt["sha256"] == sha256_file(package)
            write(evidence / (label + "-" + kind + "-export.json"), receipt)
            outputs[kind] = (package, receipt)
        return outputs

    baseline = export(build("baseline"), "baseline")
    raw["runtime"]["wineGraphics"] = "wayland"
    target = validate_desktop_recipe(Manifest.from_dict(raw))
    rules = []
    for kind, (_, receipt) in baseline.items():
        previous = receipt["plan"]
        candidate_target = appimage_target(target, tools_lock()) if kind == "appimage" else target
        rules.append(runtime_migration_rule(previous, {**previous, "target": candidate_target},
                                            display_backend="wayland"))
    raw["desktop"]["updates"]["runtimeMigrations"] = rules
    candidate = export(build("wayland"), "wayland")
    for kind, (_, receipt) in candidate.items():
        assert any(rule["toRuntimeDigest"] == plan_identity(receipt["plan"])["runtimeDigest"] for rule in rules), kind
    cache = store / "arm64ec"
    with patch.object(arm64ec, "acquire_packages", side_effect=AssertionError("unexpected download on warm path")):
        payload = arm64ec.materialize_payload(cache)
    driver = verify_wayland_driver(payload / "bin/wine", target)
    os_release = platform.freedesktop_os_release()
    result = {"status": "running", "sourceRevision": run("git", "rev-parse", "HEAD"),
              "host": {"os": os_release["PRETTY_NAME"], "architecture": platform.machine(),
                       "kernel": platform.release(), "pageSize": os.sysconf("SC_PAGE_SIZE")},
              "driverFiles": driver["files"], "runtime": target, "sessions": {}}
    write(evidence / "result.json", result)
    runtime_dir = work / "wayland-socket"
    runtime_dir.mkdir(mode=0o700)
    wayland = {k: v for k, v in env.items() if k not in ("DISPLAY", "XAUTHORITY", "WAYLAND_SOCKET")}
    wayland.update(XDG_RUNTIME_DIR=str(runtime_dir), WAYLAND_DISPLAY="cage-arm")
    compositor = evidence / "weston.log"
    with compositor.open("wb") as log:
        weston = subprocess.Popen(
            ["weston", "--no-config", "--backend=x11-backend.so", "--use-pixman", "--shell=kiosk-shell.so",
             "--socket=cage-arm", "--idle-time=0", "--width=1280", "--height=800"],
            env={**env, "XDG_RUNTIME_DIR": str(runtime_dir), "WAYLAND_DEBUG": "server"},
            stdout=log, stderr=subprocess.STDOUT,
        )
    try:
        socket = runtime_dir / "cage-arm"
        gui.wait_for(socket.is_socket, "isolated Weston socket", seconds=25)
        # Weston reports its exact X11 output window. Xvfb does not reliably
        # expose Weston's _NET_WM_NAME through xdotool's name search.
        output = re.search(r"x11 output \d+x\d+, window id (\d+)", compositor.read_text())
        assert output, "Weston did not report an X11 output window"
        compositor_window = output[1]
        info = socket.stat()
        assert info.st_uid == os.getuid() and stat.S_IMODE(runtime_dir.stat().st_mode) == 0o700
        result["compositorSocket"] = {"device": info.st_dev, "inode": info.st_ino, "owner": info.st_uid}
        docs = Path.home() / "Documents" / "Cage"
        docs.mkdir(parents=True, exist_ok=True)
        flatpak = ["flatpak", "run", "--user", app]
        for kind in baseline:
            old, old_receipt = baseline[kind]
            new, new_receipt = candidate[kind]
            document = docs / (kind + "-arm-wayland-proof.txt")
            with document.open("x") as output:
                output.write("original document\n")
            if kind == "flatpak":
                run("flatpak", "install", "--user", "--noninteractive", "-y", "--no-deps", str(old), env=env)
                state = Path.home() / ".var/app" / app / "data" / app
                initial = flatpak + ["--"]
                update = [sys.executable, "-m", "cage", "update", "flatpak", str(new),
                          "--previous-package", str(old), "--cache-dir", str(work / "recovery")]
                rollback = [sys.executable, "-m", "cage", "rollback", "flatpak", str(old),
                            "--previous-package", str(new), "--cache-dir", str(work / "recovery")]
                relaunch = initial
            else:
                installed = json.loads(run(str(old), "--cage-install", env=env))["installed"]
                state = work / "data/cage/appimage" / app
                initial = relaunch = [installed, "--"]
                update = [str(new), "--cage-update", "--"]
                rollback = [str(old), "--cage-rollback", "--"]
            sessions = result["sessions"][kind] = {}
            sessions["baseline"] = session(gui, initial, kind + "-baseline", document, evidence, env)
            ledger = state / "state.json"
            before = ledger.read_bytes()
            original = state / json.loads(before)["active"]
            original_digest = digest_json(inventory_tree(original, state_snapshot=True))
            if kind == "appimage":
                refused = subprocess.run([str(new), "--", str(document)], env=wayland, text=True,
                                         capture_output=True, timeout=60)
                assert refused.returncode and "different seed/runtime" in refused.stderr, refused.stderr
                assert ledger.read_bytes() == before
            sessions["update"] = session(gui, update, kind + "-update", document, evidence, wayland,
                                         compositor=compositor, compositor_window=compositor_window)
            assert digest_json(inventory_tree(original, state_snapshot=True)) == original_digest
            migrated = json.loads(ledger.read_text())
            active = next(row for row in migrated["generations"] if row["prefix"] == migrated["active"])
            assert active["identity"] == plan_identity(new_receipt["plan"])
            assert active["runtimeMigration"] in rules
            if kind == "flatpak":
                permissions = run("flatpak", "info", "--user", "--show-permissions", app, env=wayland)
                (evidence / "flatpak-permissions.txt").write_text(permissions + "\n")
                parser = configparser.ConfigParser()
                parser.read_string(permissions)
                assert set(parser["Context"]["sockets"].strip(";").split(";")) == {"wayland"}
                assert "network" not in parser["Context"].get("shared", "").split(";")
            sessions["relaunch"] = session(gui, relaunch, kind + "-relaunch", document, evidence, wayland,
                                           compositor=compositor, compositor_window=compositor_window)
            assert json.loads(ledger.read_text()) == migrated
            sessions["rollback"] = session(gui, rollback, kind + "-rollback", document, evidence, env)
            rolled_back = json.loads(ledger.read_text())
            recovered = next(row for row in rolled_back["generations"] if row["prefix"] == rolled_back["active"])
            assert recovered["identity"] == plan_identity(old_receipt["plan"])
            assert digest_json(inventory_tree(original, state_snapshot=True)) == original_digest
            write(evidence / (kind + "-rollback-state.json"), rolled_back)
            write(evidence / "result.json", result)
    except BaseException:
        result["status"] = "failed"
        write(evidence / "result.json", result)
        raise
    finally:
        weston.terminate()
        weston.wait(timeout=10)
    # The cache is private and disposable. Restore original bytes even on a
    # failed assertion; qualification never edits a shared or existing cache.
    driver_path = payload / driver["files"][0]["path"]
    original_bytes = driver_path.read_bytes()
    try:
        driver_path.write_bytes(original_bytes + b"tamper")
        try:
            arm64ec.materialize_payload(cache)
        except DesktopError:
            result["tamperedCacheRejected"] = True
        else:
            raise AssertionError("modified pinned payload was accepted")
    finally:
        driver_path.write_bytes(original_bytes)
    assert sha256_file(driver_path) == hashlib.sha256(original_bytes).hexdigest()
    result.update(status="passed", verifiedWarmCache=True)
    write(evidence / "result.json", result)


if __name__ == "__main__":
    main()
