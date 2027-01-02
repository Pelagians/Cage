"""Publisher tests use only synthetic, solid-colour Windows resources."""
from datetime import date
import hashlib
from io import BytesIO
import struct
from unittest.mock import patch
import zipfile

import pytest
from PIL import Image

from artifact import flatpak, shared_flatpak
from artifact.icons import installed_icon, portable_icon
from artifact.icon_render import render
from tests.test_desktop_export import bundle_at
from tests.test_first_launch import APP, COMMIT, REF, _download
from tests.test_static_analysis import pe


def icon_pe(*, png=False, multiple=False):
    # Use different colours for the small and large frames.
    images = {}
    if png:
        stream = BytesIO()
        Image.new("RGBA", (16, 16), (10, 20, 30, 128)).save(stream, "PNG")
        images[16] = stream.getvalue()
    else:
        # 8x8 bottom-up BGRA and its 1-bit, row-padded AND mask.
        images[8] = struct.pack("<IiiHH24x", 40, 8, 16, 1, 32) + bytes((30, 20, 10, 128)) * 64 + bytes(32)
    if multiple:
        stream = BytesIO()
        Image.new("RGB", (256, 256), (255, 0, 0)).save(stream, "PNG")
        images[256] = stream.getvalue()

    data = pe()
    # Put the resource directory partway into the fixture's existing section.
    root = 0x400
    rva = 0x1200

    def table(offset, *rows):
        struct.pack_into("<H", data, root + offset + 14, len(rows))
        for i, row in enumerate(rows):
            struct.pack_into("<II", data, root + offset + 16 + 8 * i, *row)

    table(0, (3, 0x80000020), (14, 0x80000040))
    table(0x20, *((7 + i, 0x80000060 + 32 * i) for i in range(len(images))))
    table(0x40, (101, 0x800000a0))
    table(0xa0, (1033, 0xe0))
    group = struct.pack("<HHH", 0, 1, len(images))
    for i, (size, image) in enumerate(images.items()):
        table(0x60 + 32 * i, (1033, 0xc0 + 16 * i))
        struct.pack_into("<II", data, root + 0xc0 + 16 * i, rva + len(data) - root, len(image))
        data.extend(image)
        group += struct.pack("<BBBBHHIH", size % 256, size % 256, 0, 0, 1, 32, len(image), 7 + i)
    struct.pack_into("<II", data, root + 0xe0, rva + 0x100, len(group))
    data[root + 0x100:root + 0x100 + len(group)] = group
    struct.pack_into("<II", data, 0x98 + 112 + 16, rva, len(data) - root)
    struct.pack_into("<I", data, 0x98 + 240 + 16, len(data) - 0x200)
    return data


def check_theme(files, app):
    theme = files / "share/icons/hicolor"
    assert not list(theme.rglob("*.svg"))
    for size in (64, 128, 256):
        with Image.open(theme / f"{size}x{size}/apps/{app}.png") as image:
            assert image.size == (size, size)
            assert image.getpixel((0, 0)) == pytest.approx((10, 20, 30, 128), abs=1)
    assert f"Icon={app}\n" in (files / f"share/applications/{app}.desktop").read_text()


def test_eager_uses_verified_executable(tmp_path):
    with patch("tests.test_desktop_export.pe", return_value=icon_pe()):
        bundle = bundle_at(tmp_path)
    plan = flatpak.create_flatpak_export_plan(bundle)

    def initialize(path, *args):
        (path / "files/bin").mkdir(parents=True)

    with (patch.object(flatpak, "initialize_flatpak", side_effect=initialize),
          patch.object(flatpak, "run_flatpak", return_value=str(tmp_path / "platform")),
          patch.object(flatpak, "stage_desktop_fonts")):
        build = flatpak.prepare_flatpak_context(bundle, plan, tmp_path / "context", store=tmp_path / "store")
    check_theme(build / "files", plan["desktop"]["id"])


@pytest.mark.parametrize("direct", [False, True])
def test_shared_pinned_executable(tmp_path, direct):
    raw, _ = _download(direct)
    source = raw["sources"][0]
    local = tmp_path / ("app.exe" if direct else "payload.zip")
    binary = icon_pe(png=True)
    if direct:
        local.write_bytes(binary)
    else:
        with zipfile.ZipFile(local, "w") as archive:
            archive.writestr("other.exe", pe())
            archive.writestr("app.exe", binary)
    source["sha256"] = hashlib.sha256(local.read_bytes()).hexdigest()
    raw["modules"][-1]["file"]["sha256"] = hashlib.sha256(binary).hexdigest()
    with (patch.object(shared_flatpak, "_stage_launcher"), patch.object(shared_flatpak, "_public_key", return_value=b"key"),
          patch.object(shared_flatpak, "_signed"), patch("subprocess.run")):
        shared_flatpak.stage_application(tmp_path / "app", raw, REF, COMMIT, portable=local,
                                         updates=dict(profile="editor/v1", settings=[], documents=[]),
                                         reviewer=b"test", sign=None, release_date=date.today())
    check_theme(tmp_path / "app/files", APP)


@pytest.mark.parametrize("offset", [0x410, 0x4c0, 0x4e4, 0x512, 0x804])
def test_malformed_resource_falls_back(tmp_path, offset):
    data = icon_pe()
    struct.pack_into("<I", data, offset, 0xffffffff)
    (tmp_path / "drive_c").mkdir()
    (tmp_path / "drive_c/app.exe").write_bytes(data)
    plan = {"desktop": {"name": "Test"}, "launch": {"entrypoint": "C:/app.exe"}}
    assert installed_icon(tmp_path, plan).selected["method"] == "fallback"


def test_executable_catalog(tmp_path):
    import shutil
    import subprocess
    from tests.test_desktop_export import ROOT
    from core.manifest import load_manifest

    if (not shutil.which("desktop-file-validate") or not shutil.which("appstreamcli")
            or subprocess.run(["appstreamcli", "compose", "--help"], capture_output=True).returncode):
        pytest.skip("needs desktop-file-utils and AppStream Compose")
    exe = tmp_path / "icon.exe"
    exe.write_bytes(icon_pe(png=True))
    recipe = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml")
    app = recipe.desktop["id"]
    files = tmp_path / "files"
    flatpak.stage_desktop_files(files, {"desktop": recipe.desktop}, "cage-desktop-launch",
                                release=(recipe.version, date.today()), artwork=render(exe.read_bytes(), {}))
    command = [ROOT / "scripts/compose-flatpak-catalog.sh", files, app]
    subprocess.run(command, check=True)
    for size in (64, 128):
        png = files / f"share/app-info/icons/flatpak/{size}x{size}/{app}.png"
        with Image.open(png) as image:
            assert image.size == (size, size)
            assert image.convert("RGBA").getpixel((0, 0)) == pytest.approx((10, 20, 30, 128), abs=2)
    (files / f"share/icons/hicolor/128x128/apps/{app}.png").unlink()
    assert subprocess.run(command).returncode != 0


def test_unpinned_zip_member_does_not_supply_artwork(tmp_path):
    from core.manifest import Manifest

    raw, _ = _download(False)
    local = tmp_path / "payload.zip"
    with zipfile.ZipFile(local, "w") as archive:
        archive.writestr("app.exe", icon_pe())
    raw["sources"][0]["sha256"] = hashlib.sha256(local.read_bytes()).hexdigest()
    assert portable_icon(Manifest.from_dict(raw), local, None).artwork is None


def test_multiple_sizes_keep_their_own_pixels(tmp_path):
    exe = tmp_path / "app.exe"
    exe.write_bytes(icon_pe(png=True, multiple=True))
    icons = render(exe.read_bytes(), {}).pngs
    for size, pixel in ((16, (10, 20, 30, 128)), (64, (255, 0, 0, 255)), (256, (255, 0, 0, 255))):
        with Image.open(BytesIO(icons[size])) as image:
            assert image.getpixel((0, 0)) == pixel


@pytest.mark.parametrize("embedded", [True, False])
def test_appimage_thumbnail_and_installation(tmp_path, monkeypatch, embedded):
    from artifact.appimage import stage_appimage_desktop
    from runtime.appimage_launch import integrate
    from runtime.desktop_launch import DesktopError
    import json
    from pathlib import Path

    root = tmp_path / "AppDir"
    seed = root / "usr/share/cage" / APP / "seed/drive_c"
    seed.mkdir(parents=True)
    (seed / "App.exe").write_bytes(icon_pe(png=True) if embedded else pe())
    plan = {"desktop": {"id": APP, "name": "App", "summary": "Fixture", "categories": ["Utility"]},
            "launch": {"entrypoint": "C:/app.exe"}}
    stage_appimage_desktop(root, plan)
    ext = "png" if embedded else "svg"
    thumbnail = root / ".DirIcon"
    assert thumbnail.readlink() == Path(f"{APP}.{ext}")
    assert f"Icon={APP}\n" in (root / f"{APP}.desktop").read_text()
    if embedded:
        with Image.open(thumbnail) as image:
            assert image.size == (256, 256)
            assert image.getpixel((0, 0)) == pytest.approx((10, 20, 30, 128), abs=1)
    else:
        assert thumbnail.read_text() == flatpak.ICON

    source = tmp_path / "fixture.AppImage"
    source.write_bytes(b"\x7fELFfixture")
    data = tmp_path / "data"
    monkeypatch.setenv("APPIMAGE", str(source))
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    result = integrate(root, plan)
    desktop = Path(result["desktop"])
    assert f"Icon={APP}.CageAppImage\n" in desktop.read_text()
    size = "256x256" if embedded else "scalable"
    icon = data / f"icons/hicolor/{size}/apps/{APP}.CageAppImage.{ext}"
    assert icon.read_bytes() == thumbnail.read_bytes()
    if not embedded:
        # Pre-icon-format receipts must still uninstall cleanly.
        receipt = Path(result["installed"]).with_name("installation.json")
        record = json.loads(receipt.read_text())
        record.pop("iconFormat", None)
        receipt.write_text(json.dumps(record))
    icon.write_bytes(b"user edit")
    with pytest.raises(DesktopError, match="changed"):
        integrate(root, plan, remove=True)
    assert desktop.exists() and icon.read_bytes() == b"user edit"
    icon.write_bytes(thumbnail.read_bytes())
    integrate(root, plan, remove=True)
    assert not desktop.exists() and not icon.exists()


def ico(*frames):
    header = struct.pack("<HHH", 0, 1, len(frames))
    payload = b""
    for size, color in frames:
        data = BytesIO()
        Image.new("RGBA", (size, size), color).save(data, "PNG")
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data.getvalue()),
                              6 + 16 * len(frames) + len(payload))
        payload += data.getvalue()
    return header + payload


def test_only_visible_ico_frames_participate_in_selection():
    clear, small, large = (255, 0, 0, 0), (0, 255, 0, 128), (0, 0, 255, 255)
    for frames, expected in (
        ([(64, clear), (256, large)], [large] * 3),
        ([(64, small), (256, clear)], [small] * 3),
        ([(64, clear), (64, small), (256, large)], [small, large, large]),
    ):
        artwork = render(ico(*frames), {})
        for size, color in zip((64, 128, 256), expected):
            with Image.open(BytesIO(artwork.pngs[size])) as frame:
                assert frame.getpixel((0, 0)) == color
    with pytest.raises(ValueError, match="visible"):
        render(ico((32, clear), (256, clear)), {})


@pytest.mark.parametrize("data", [pytest.param(icon_pe(png=True, multiple=True), id="PE"),
                                  pytest.param(ico((16, "blue"), (256, "red")), id="ICO")])
def test_padded_native_frames_remain_visible(data):
    artwork = render(data, {"padding": "49%", "fit": "cover"})
    assert set(artwork.pngs) == {16, 64, 128, 256}
    for size, png in artwork.pngs.items():
        with Image.open(BytesIO(png)) as frame:
            assert frame.size == (size, size)
            assert frame.getbbox() and frame.getpixel((0, 0))[3] == 0
