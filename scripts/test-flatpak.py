#!/usr/bin/env python3
"""Real installed Notepad++ GUI workflow; requires an X11 test desktop."""
from contextlib import contextmanager
from pathlib import Path
import os
import subprocess
import sys
import configparser
import shutil

import proof_diagnostics as gui
from proof_diagnostics import APP, ROOT, command, screenshot, wait_for
from qualification import cleanup, qualification, save_copy

EVIDENCE = Path(os.environ.get("CAGE_TEST_EVIDENCE", str(ROOT / "dist/desktop-evidence")))


@contextmanager
def gui_log():
    # Capture inherited tool descriptors too. Restore the terminal before
    # Python emits its traceback, including when a GUI subprocess fails.
    path = EVIDENCE / "gui-test.log"
    with path.open("xb") as log, os.fdopen(os.dup(1), "wb") as out, os.fdopen(os.dup(2), "wb") as err:
        try:
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
            yield
        finally:
            with cleanup("finish desktop log"):
                try:
                    sys.stdout.flush()
                    sys.stderr.flush()
                    os.fsync(log.fileno())
                finally:
                    os.dup2(out.fileno(), 1)
                    os.dup2(err.fileno(), 2)
                with path.open("rb") as saved:
                    shutil.copyfileobj(saved, err if sys.exception() else out)


def launch(desktop, document):
    subprocess.run(["gio", "launch", str(desktop), str(document)], check=True)
    return gui.focus_document(document, seconds=120)


def main(home, package):
    assert not command("flatpak", "ps", "--columns=instance")
    if package:
        assert not command("flatpak", "list", "--user")
        subprocess.run(["flatpak", "remote-add", "--user", "flathub",
                        "https://dl.flathub.org/repo/flathub.flatpakrepo"], check=True)
        subprocess.run(["flatpak", "install", "--user", "--noninteractive", "-y", package], check=True)
    (EVIDENCE / "consumer-installed.txt").write_text(command("flatpak", "list", "--user") + "\n")
    docs = home / "Documents/Cage"
    docs.mkdir(parents=True, exist_ok=True)
    name = os.environ.get("CAGE_TEST_DOCUMENT", "Desktop proof café.txt")
    if name != Path(name).name:
        raise ValueError("expected a document filename")
    document = docs / name
    document.write_text("Original document\n")
    user_store = Path(os.environ["FLATPAK_USER_DIR"])
    desktop = user_store / "exports/share/applications" / (APP + ".desktop")
    assert desktop.is_file(), "installed desktop entry missing"
    installed_apps = command("flatpak", "list", "--user", "--app", "--columns=application").splitlines()
    assert installed_apps == [APP], installed_apps
    permissions = command("flatpak", "info", "--user", "--show-permissions", APP)
    permission_data = configparser.ConfigParser()
    permission_data.read_string(permissions)
    assert "network" not in permission_data.get("Context", "shared", fallback="").split(";"), permissions
    assert "filesystems=xdg-documents/Cage:create;" in permissions, permissions
    (EVIDENCE / "permissions.txt").write_text(permissions + "\n")
    print("Installed application and permissions verified", flush=True)
    immutable = command("flatpak", "info", "--user", "--show-commit", APP)
    handle = launch(desktop, document)
    print("Installed desktop entry opened the requested document", flush=True)
    expected = gui.save(document, "Cage Flatpak saved through the real application")
    gui.zoom_in(EVIDENCE / "zoom-menu.png")
    command("xdotool", "key", "--clearmodifiers", "ctrl+s")
    wait_for(lambda: document.read_text() == expected and not command("xdotool", "getwindowname", handle).startswith("*"),
             "document is unchanged by zoom and has no unsaved marker")
    print("Real application saved the edited document", flush=True)
    screenshot(EVIDENCE / "first-launch-saved.png")
    gui.close_application()
    print("Application and its Wine services stopped", flush=True)
    prefix = home / ".var/app" / APP / "data" / APP / "prefix"
    with gui.relaunch(prefix.parent) as (config, zoom, _):
        save_copy(config, EVIDENCE / "persisted-config.xml")
        launch(desktop, document)
        gui.save(document, "Relaunch verified", expected, seconds=30)
        print("Relaunched application reopened, extended and saved the original text", flush=True)
        screenshot(EVIDENCE / "relaunch-reopened.png")
        gui.close_application()
    assert command("flatpak", "info", "--user", "--show-commit", APP) == immutable
    # Verify the mounted seed is still sealed after actual application use.
    subprocess.run(["flatpak", "run", "--user", "--command=python3", APP, "-c",
        "import json,sys;sys.path.insert(0,'/app/libexec');import importlib.util;"
        "s=importlib.util.spec_from_file_location('launch','/app/libexec/cage-desktop-launch.py');"
        "m=importlib.util.module_from_spec(s);s.loader.exec_module(m);"
        "from pathlib import Path;p=Path('/app/share/cage/" + APP + "');"
        "m.verify_inventory(p/'seed',json.loads((p/'seed-inventory.json').read_text()))"], check=True)
    runtime_ref = command("flatpak", "info", "--user", "--show-runtime", APP)
    # Record the actual mounted deployment, including a borrowed runtime.
    instance = configparser.ConfigParser()
    instance.read_string(command("flatpak", "run", "--user", "--command=cat", APP, "/.flatpak-info"))
    runtime_commit = instance.get("Instance", "runtime-commit")
    wine_version = command("flatpak", "run", "--user", "--command=wine", APP, "--version")
    assert wine_version == os.environ.get("CAGE_TEST_WINE_VERSION", "wine-11.0"), wine_version
    result = {"schemaVersion": "cage.desktop-functional-test/v0", "status": "passed", "appId": APP,
              "packageCommit": immutable, "install": True, "desktopLaunch": True, "save": True,
              "relaunch": True, "secondSaveContents": document.read_text(), "settingsZoom": zoom,
              "settingsPath": str(config.relative_to(prefix)),
              "sameStateGeneration": True, "immutableSeedVerified": True,
              "session": "Xvfb X11 with Openbox", "applicationVersion": "8.8.8",
              "runtimeRef": runtime_ref, "runtimeCommit": runtime_commit, "wineVersion": wine_version,
              "host": command("uname", "-srmo"), "flatpakVersion": command("flatpak", "--version")}
    result["kernelPageSize"] = os.sysconf("SC_PAGE_SIZE")
    result["installedRef"] = command("flatpak", "info", "--user", "--show-ref", APP)
    gui.save_result(EVIDENCE, result)


if __name__ == "__main__":
    from flatpak_consumer import private_home

    package = sys.argv[1] if len(sys.argv) > 1 else None
    with qualification(EVIDENCE, "consumer-installed.txt", "functional-test.json", "permissions.txt",
                       "persisted-config.xml", "zoom-menu.png", "first-launch-saved.png",
                       "relaunch-reopened.png", "gui-test.log") as work, gui_log():
        home = private_home(work, installed=not package)
        try:
            with gui.gui_session(EVIDENCE, home / ".var/app" / APP / "data" / APP):
                main(home, package)
        except BaseException:
            with cleanup("stop private Flatpak"):
                # gio launches asynchronously. This fresh XDG_RUNTIME_DIR
                # contains only instances created by the current proof.
                for instance in command("flatpak", "ps", "--columns=instance").splitlines():
                    if not instance.isdigit() or not (work / "run/.flatpak" / instance / "info").is_file():
                        raise RuntimeError(f"Unexpected Flatpak instance {instance}")
                    command("flatpak", "kill", instance)
                wait_for(lambda: not command("flatpak", "ps", "--columns=instance"), "Flatpak shutdown", 30)
            raise
