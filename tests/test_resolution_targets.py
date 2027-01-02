"""Exercise the shipped launcher with a small child in place of Wine."""
import json

import pytest

from artifact.desktop import validate_desktop_recipe
from core.manifest import Manifest
from runtime import desktop_launch as launch
from tests.test_desktop_export import app

MODES = [[1280, 720], [1600, 900], [1280, 960]]
INI = dict(path="C:/Demo/game.ini", section="Video", width="Width", height="Height", modes=MODES)
ARGS = dict(args=["-width", "{width}", "-height={height}", "--size={width}x{height}"], modes=MODES)
ORIGINAL = b"\xef\xbb\xbf[VIDEO]\r\n Width = 640 ; test\r\nHEIGHT=480\r\nOther=\xff\r\n[Editor]\r\nWidth=640"


@pytest.mark.parametrize("name,target", [("resolutionArgs", ARGS), ("resolutionIni", INI)])
def test_exported_resolution_relaunch(tmp_path, monkeypatch, capsys, name, target):
    raw = app()
    raw["desktop"][name] = target
    desktop = Manifest.from_dict(raw).desktop
    assert desktop[name] == target
    seed = tmp_path / "seed"
    path = seed / "drive_c/Demo"
    path.mkdir(parents=True)
    (seed / "dosdevices").mkdir()
    (seed / "user.reg").write_text('[Control Panel\\\\Desktop]\n"LogPixels"=dword:00000060\n')
    (path / "Game.INI").write_bytes(ORIGINAL)
    (path / "game.exe").touch()
    probe = tmp_path / "wine"
    probe.write_text("""#!/usr/bin/env python3
import json, sys
from pathlib import Path
Path("received.json").write_text(json.dumps([sys.argv[1:], Path("Game.INI").read_bytes().hex()]))
""")
    probe.chmod(0o700)
    inventory = launch.inventory_tree(seed)
    (tmp_path / "seed-inventory.json").write_text(json.dumps(inventory))
    plan = dict(desktop=desktop, environment={}, display=True, seedDigest=launch.digest_json(inventory),
                layout=dict(runtime=str(tmp_path)), target=dict(wine="wine", wineserver="/bin/true", graphics="x11"),
                launch=dict(entrypoint="C:/Demo/game.exe", args=["-intro", "literal {width}"]))
    metadata = tmp_path / "plan.json"
    metadata.write_text(json.dumps(plan))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    exported = dict(__name__="test_launcher", __package__=None)
    exec(compile(launch.standalone_bytes(), "launcher", "exec"), exported)
    exported.update(host_dpi=lambda: 96, configure_fonts=lambda *a: None)
    document = str(tmp_path / "a document.txt")
    report = tmp_path / desktop["id"] / "prefix/drive_c/Demo/received.json"
    for screen, width, height in [((1920, 1080), "1600", "900"), ((1280, 960), "1280", "960")]:
        exported["monitor_size"] = lambda: screen
        assert exported["launch"](metadata, ["--cage-display-info"]) == 0
        assert json.loads(capsys.readouterr().out)["resolution"] == [int(width), int(height)]
        assert not report.exists()
        assert exported["launch"](metadata, [document]) == 0
        argv, data = json.loads(report.read_text())
        report.unlink()
        args, expected = [], ORIGINAL
        if name == "resolutionArgs":
            args = ["-width", width, "-height=" + height, f"--size={width}x{height}"]
        else:
            expected = ORIGINAL.replace(b"640", width.encode(), 1).replace(b"480", height.encode())
        assert argv == ["C:/Demo/game.exe", "-intro", "literal {width}", *args, *launch.document_arguments([document])]
        assert bytes.fromhex(data) == expected
    launch.verify_inventory(seed, inventory)
    active = report.with_name("Game.INI")
    before = active.read_bytes()
    exported["monitor_size"] = lambda: (800, 600)
    with pytest.raises(ValueError, match="no configured resolution fits"):
        exported["launch"](metadata, [document])
    assert not report.exists() and active.read_bytes() == before


@pytest.mark.parametrize("bad", [
    dict(resolutionIni=INI, resolutionArgs=ARGS), dict(resolutionArgs=dict(args=["{width}"])),
    dict(resolutionArgs=dict(args=["{width}x{height}", "{path}"])), dict(resolutionArgs=dict(args=[1])),
    dict(resolutionIni=dict(INI, width="height")), dict(resolutionIni=dict(INI, path="D:/app.ini")),
    dict(resolutionIni=dict(INI, path="C:/../app.ini")), dict(resolutionIni=dict(INI, path="C:/app.exe")),
    dict(resolutionArgs=dict(ARGS, modes=[])), dict(resolutionIni=dict(INI, modes=[[1, True]])),
])
def test_reject_invalid_resolution_targets(bad):
    raw = app()
    raw["desktop"].update(bad)
    with pytest.raises(ValueError, match="resolution"):
        Manifest.from_dict(raw)


@pytest.mark.parametrize("data", [b"[video]\nwidth=1", b"[Video]\nwidth=x\nheight=2",
                                  ORIGINAL + b"\n[video]", b"[video]\nWIDTH=1\nwidth=1\nheight=2",
                                  b"\xff\xfe[\x00V", b"x" * (1024**2 + 1)])
def test_bad_ini_preserved(tmp_path, data):
    path = tmp_path / "drive_c/Demo/game.ini"
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    with pytest.raises(launch.DesktopError, match="resolutionIni"):
        launch._set_ini_resolution(tmp_path, INI, (800, 600))
    assert path.read_bytes() == data


def test_missing_linked_or_unchanged_ini(tmp_path):
    path = tmp_path / "drive_c/Demo/game.ini"
    path.parent.mkdir(parents=True)
    with pytest.raises(launch.DesktopError):
        launch._set_ini_resolution(tmp_path, INI, (800, 600))
    original = path.with_name("original.ini")
    original.write_bytes(ORIGINAL)
    path.symlink_to(original)
    with pytest.raises(launch.DesktopError):
        launch._set_ini_resolution(tmp_path, INI, (800, 600))
    path.unlink()
    path.hardlink_to(original)
    with pytest.raises(launch.DesktopError):
        launch._set_ini_resolution(tmp_path, INI, (800, 600))
    path.unlink()
    original.rename(path)
    before = path.stat()
    launch._set_ini_resolution(tmp_path, INI, (640, 480))
    assert path.stat().st_ino == before.st_ino and path.read_bytes() == ORIGINAL


@pytest.mark.parametrize("name,target", [("resolutionArgs", ARGS), ("resolutionIni", INI)])
def test_display_boundaries(name, target):
    from runtime.shared_flatpak.first_launch import compile_plan
    from tests.test_first_launch import COMMIT, REF, recipe
    from tests.test_wayland_permissions import wayland_recipe

    raw, _ = recipe()
    raw["desktop"][name] = target
    with pytest.raises(launch.DesktopError, match="eager construction"):
        compile_plan(raw, REF, COMMIT)
    raw = wayland_recipe()
    raw["desktop"][name] = target
    with pytest.raises(launch.DesktopError, match="require XWayland"):
        validate_desktop_recipe(Manifest.from_dict(raw))


def test_ini_slash_section_and_native_size(tmp_path, monkeypatch):
    raw = app()
    target = dict(path=INI["path"], section="/Script/Demo.Settings", width="ResX", height="ResY")
    raw["desktop"]["resolutionIni"] = target
    plan = dict(display=True, desktop=Manifest.from_dict(raw).desktop)
    path = tmp_path / "drive_c/Demo/game.ini"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"[/Script/Demo.Settings]\nResX=640\nResY=480")
    monkeypatch.setattr(launch, "monitor_size", lambda: (1366, 768))
    monkeypatch.setattr(launch, "host_dpi", lambda: 96)
    monkeypatch.setattr(launch, "prefix_dpi", lambda p: 96)
    assert launch.configure_display(plan, tmp_path, tmp_path, "wine", "server", {}, 7) == []
    assert path.read_bytes() == b"[/Script/Demo.Settings]\nResX=1366\nResY=768"


def test_ini_write_interrupted(tmp_path, monkeypatch):
    path = tmp_path / "drive_c/Demo/game.ini"
    path.parent.mkdir(parents=True)
    path.write_bytes(ORIGINAL)

    def interrupted(fd):
        raise OSError("interrupted")

    monkeypatch.setattr(launch.os, "fsync", interrupted)
    with pytest.raises(OSError, match="interrupted"):
        launch._set_ini_resolution(tmp_path, INI, (800, 600))
    assert path.read_bytes() == ORIGINAL
    assert list(path.parent.iterdir()) == [path]
