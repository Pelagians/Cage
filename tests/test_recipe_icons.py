"""End-to-end recipe artwork, deterministic discovery and cross-format parity."""
from datetime import date
import hashlib
from io import BytesIO
import json
from pathlib import Path
import struct
from unittest.mock import patch
import zipfile

from PIL import Image
import pytest

from artifact import appimage, flatpak, shared_flatpak
from artifact.icon_render import render
from artifact.icons import installed_icon, publisher_source
from artifact.inspection import verify_bundle
from artifact.revisions import identity
from builder.flatpak import build_flatpak_bundle
from cage.cli import main
from core.manifest import Manifest, ManifestError, load_manifest
from runtime.desktop_launch import DesktopError, windows_path
from tests.bundle_fixtures import materialize_runnable_prefix, record_materialization
from tests.test_desktop_export import app
from tests.test_executable_icon import icon_pe
from tests.test_first_launch import APP, REF, COMMIT, _download
from tests.test_static_analysis import pe

SVG = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 80 40"><rect width="80" height="40" fill="red"/></svg>'


def image(fmt="PNG", size=(64, 64), color="blue"):
    stream = BytesIO()
    Image.new("RGB", size, color).save(stream, fmt)
    return stream.getvalue()


def recipe(tmp_path, icon):
    raw = app()
    if icon is not None:
        raw["desktop"]["icon"] = icon
    exe = raw["launch"]["entrypoint"]
    source = tmp_path / "app.exe"
    source.write_bytes(icon_pe())
    raw["sources"] = [dict(id="program", path=source.name, type="files", policy="bring-your-own-files",
                           sha256=hashlib.sha256(source.read_bytes()).hexdigest())]
    raw["modules"] = [dict(type="files", mappings=[dict(source=source.name, target=exe)])]
    folder = tmp_path / "recipes"
    folder.mkdir(exist_ok=True)
    path = folder / "game.json"
    path.write_text(json.dumps(raw))
    return path


def build(tmp_path, monkeypatch, manifest, *, embedded=True):
    monkeypatch.setenv("CAGE_REVISION_DIR", str(tmp_path / "ledger"))
    dest = tmp_path / "output"

    def run(args, **kwargs):
        if args[-1] == "--version":
            return "wine-11.0"
        bundle = next(dest.iterdir())
        materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
        prefix = bundle / "prefix"
        (prefix / "dosdevices").mkdir()
        (prefix / "dosdevices/c:").symlink_to("../drive_c")
        exe = windows_path(prefix, manifest.launch.entrypoint)
        exe.write_bytes(icon_pe() if embedded else pe())
        (exe.parent / "GameIcon.ico").write_bytes(image("ICO"))
        (exe.parent / "unins000.exe").write_bytes(icon_pe())
        record_materialization(bundle)
        return "built"

    with patch("builder.flatpak.ensure_target", return_value={}), patch("builder.flatpak.initialize_flatpak"), \
            patch("builder.flatpak.run_flatpak", run):
        result = build_flatpak_bundle(manifest, dest, workspace=tmp_path, store=tmp_path / "store")
    return Path(result["bundle"])


@pytest.mark.parametrize("icon,fmt", [("./artwork.svg", "SVG"), ("./artwork.png", "PNG"),
                                      (r"C:\Program Files\Notepad++\gameicon.ico", "ICO"),
                                      ({"path": "C:/Program Files/Notepad++/notepad++.exe", "index": 0}, "PE")])
def test_same_icon_both_exports_and_preview(tmp_path, monkeypatch, capsys, icon, fmt):
    recipe_file = recipe(tmp_path, icon)
    local = fmt in ("SVG", "PNG")
    if local:
        asset = recipe_file.parent / icon
        asset.write_bytes(SVG.replace(b'<svg ', b'<svg width="80" height="80" preserveAspectRatio="none" ')
                          if fmt == "SVG" else image())
    manifest = load_manifest(recipe_file)
    bundle = build(tmp_path, monkeypatch, manifest)
    if local:
        asset.write_bytes(image(color="green"))
        assert identity(load_manifest(recipe_file)) != identity(manifest)
        asset.unlink()
    fp = flatpak.create_flatpak_export_plan(bundle)
    ai = appimage.create_appimage_export_plan(bundle, allow_host_access=True)
    assert fp["icon"] == ai["icon"]
    assert fp["icon"]["format"] == fmt
    assert fp["icon"]["method"] == "recipe"
    app_id = fp["desktop"]["id"]

    def init(path, *args):
        (path / "files/bin").mkdir(parents=True)

    with patch.object(flatpak, "initialize_flatpak", init), patch.object(flatpak, "run_flatpak", return_value="runtime"), \
            patch.object(flatpak, "stage_desktop_fonts"):
        files = flatpak.prepare_flatpak_context(bundle, fp, tmp_path / "fp", store=tmp_path) / "files"
    from artifact.desktop import stage_desktop_seed
    root = tmp_path / "AppDir"
    dest = root / "usr/share/cage" / app_id
    dest.mkdir(parents=True)
    stage_desktop_seed(bundle, dest, ai)
    appimage.stage_appimage_desktop(root, ai, source=bundle / "metadata/icon-source")
    theme = files / "share/icons/hicolor"
    icon_file = theme / ("scalable" if fmt == "SVG" else "256x256") / "apps" / (root / ".DirIcon").readlink()
    assert icon_file.read_bytes() == (root / ".DirIcon").read_bytes()
    if fmt == "SVG":
        assert b"<rect" in icon_file.read_bytes()
        for size in fp["icon"]["sizes"]:
            raster = theme / f"{size}x{size}/apps/{app_id}.png"
            with Image.open(raster) as im:
                assert im.size == (size, size) and im.getbbox() == (0, 0, size, size)
            with capsys.disabled():
                print("Desktop artwork SHA-256", f"SVG{size}", hashlib.sha256(raster.read_bytes()).hexdigest())
    sheet = tmp_path / "icons.png"
    assert main(["inspect", "icons", str(bundle), "--preview", str(sheet)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["selected"] == fp["icon"]
    assert len(report["candidates"]) >= 2
    assert any(x.endswith("unins000.exe") for x in report["excluded"])
    with Image.open(sheet) as im:
        assert im.width >= 448
    assert main(["inspect", "icons", str(bundle), "--preview", str(sheet)]) != 0
    with capsys.disabled():
        print("Desktop artwork SHA-256", fmt, hashlib.sha256(icon_file.read_bytes()).hexdigest())
    if local:
        (bundle / "metadata/icon-source").write_bytes(b"tampered")
        assert not verify_bundle(bundle)["valid"]
        with pytest.raises(DesktopError):
            flatpak.create_flatpak_export_plan(bundle)


@pytest.mark.parametrize("fmt", ["PNG", "BMP", "JPEG", "WEBP", "ICO", "ICNS"])
def test_raster_formats(fmt):
    art = render(image(fmt), {})
    assert {64, 128, 256} <= art.pngs.keys()
    assert art.format == fmt


@pytest.mark.parametrize("source", [SVG, image(size=(80, 40), color="red")])
@pytest.mark.parametrize("fit", ["contain", "cover"])
def test_geometry(source, fit):
    art = render(source, {"fit": fit, "padding": "10%", "background": "#0000ff"})
    with Image.open(BytesIO(art.pngs[256])) as im:
        assert im.getpixel((128, 128)) == (255, 0, 0, 255)
        assert im.getpixel((128, 1)) == (0, 0, 255, 255)
        assert im.getpixel((128, 36)) == ((255, 0, 0, 255) if fit == "cover" else (0, 0, 255, 255))


@pytest.mark.parametrize("icon", ["../secret.png", "/tmp/icon", "D:/icon.ico", "C:/../icon",
                                  {"url": "https://example.org/icon"}, {"url": "http://example.org", "sha256": "a"*64},
                                  {"path": "icon", "padding": "50%"}, {"path": "icon", "fit": "stretch"},
                                  {"path": "icon", "index": True}, {"path": "icon", "extra": True}])
def test_invalid_options(icon):
    raw = app()
    raw["desktop"]["icon"] = icon
    with pytest.raises(ManifestError):
        Manifest.from_dict(raw)


@pytest.mark.parametrize("unsafe", [b'<script/>', b'<image href="file:///tmp/x"/>', b'<style>@import "x";</style>',
                                    b'<path fill="url(https://example.org/)"/>', b'<g onload="x"/>'])
def test_active_svg_rejected(unsafe):
    with pytest.raises(ValueError):
        render(SVG.replace(b"</svg>", unsafe + b"</svg>"), {})


def test_remote_pin_cache_offline_build_and_failure(tmp_path, monkeypatch):
    data = image("JPEG")
    pin = hashlib.sha256(data).hexdigest()
    path = recipe(tmp_path, {"url": "https://example.org/thumb", "sha256": pin})
    args = ["sources", "prepare", str(path), "--icon-only", "--workspace", str(tmp_path)]
    cache = tmp_path / "sources/.cage-icons" / pin
    with patch("core.icon_sources.build_opener") as opener:
        download = opener.return_value.open
        response = download.return_value.__enter__.return_value
        response.geturl.return_value = "http://example.org/other"
        assert main(args) != 0 and not cache.exists()
        response.geturl.return_value = "https://example.org/other"
        response.read.return_value = b"incorrect"
        assert main(args) != 0 and not cache.exists()
        response.read.return_value = data
        assert main(args) == 0 and cache.read_bytes() == data
        download.reset_mock()
        assert main(args) == 0
        assert main(["sources", "verify", str(path), "--workspace", str(tmp_path)]) == 0
        bundle = build(tmp_path, monkeypatch, load_manifest(path))
        cache.write_bytes(b"bad")
        with pytest.raises(DesktopError, match="checksum"):
            publisher_source(load_manifest(path), tmp_path)
        info = flatpak.create_flatpak_export_plan(bundle)["icon"]
        assert info["sha256"] == pin
        assert info == appimage.create_appimage_export_plan(bundle, allow_host_access=True)["icon"]
        download.assert_not_called()


def link(target, icon, index=0):
    header = bytearray(76)
    header[:20] = bytes.fromhex("4c000000 01140200 00000000 c0000000 00000046")
    struct.pack_into("<I", header, 20, 8 | 64 | 128)
    struct.pack_into("<i", header, 56, index)
    for name in (target, icon):
        header += struct.pack("<H", len(name)) + name.encode("utf-16le")
    return header


def test_discovery_priority_and_ambiguity(tmp_path):
    folder = tmp_path / "drive_c/Games/Example"
    folder.mkdir(parents=True)
    exe = folder / "Game.exe"
    exe.write_bytes(pe())
    plan = {"desktop": {"name": "Example"}, "launch": {"entrypoint": "C:/Games/Example/Game.exe"}}
    def selected():
        return installed_icon(tmp_path, plan).selected

    assert selected()["method"] == "fallback"
    icons = folder / "assets/icons"
    icons.mkdir(parents=True)
    (icons / "icon.png").write_bytes(image())
    assert selected()["format"] == "PNG"
    (icons / "logo.png").write_bytes(image(color="green"))
    assert selected()["method"] == "fallback"
    (folder / "game.ico").write_bytes(image("ICO"))
    assert selected()["format"] == "ICO"
    exe.write_bytes(icon_pe())
    assert selected()["method"] == "executable"
    menu = tmp_path / "drive_c/ProgramData/Microsoft/Windows/Start Menu/Programs"
    menu.mkdir(parents=True)
    shortcut = menu / "Game.lnk"
    shortcut.write_bytes(link("C:/Other.exe", "Game.ico"))
    assert selected()["method"] == "executable"
    shortcut.write_bytes(link(plan["launch"]["entrypoint"], "Game.ico"))
    assert selected()["method"] == "shortcut"
    shortcut.write_bytes(link(plan["launch"]["entrypoint"], "C:/Games/Example/Art.dll", -101))
    (folder / "Art.dll").write_bytes(icon_pe())
    assert selected()["index"] == -101
    shortcut.write_bytes(b"short")
    assert selected()["method"] == "executable"
    plan["desktop"]["icon"] = {"path": "C:/Games/Example/Art.dll", "index": 1}
    with pytest.raises(DesktopError):
        selected()


@pytest.mark.parametrize("local", [True, False])
def test_shared_artwork(tmp_path, local):
    raw, _ = _download(False)
    (tmp_path / "custom.svg").write_bytes(SVG)
    raw["desktop"]["icon"] = "./custom.svg" if local else "C:/Program Files/Portable/icon.png"
    archive = tmp_path / "portable.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("app.exe", b"application")
        out.writestr("icon.png", image())
    raw["sources"][0]["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
    with (patch.object(shared_flatpak, "_stage_launcher"), patch.object(shared_flatpak, "_public_key", return_value=b"key"),
          patch.object(shared_flatpak, "_signed"), patch("subprocess.run")):
        shared_flatpak.stage_application(tmp_path / "app", raw, REF, COMMIT, portable=archive,
                                         updates=dict(profile="editor/v1", settings=[], documents=[]),
                                         reviewer=b"test", sign=None, release_date=date.today(), recipe_dir=tmp_path)
    files = tmp_path / "app/files/share"
    info = json.loads((files / "cage/icon.json").read_bytes())
    assert info["format"] == ("SVG" if local else "PNG")
    assert (files / f"icons/hicolor/128x128/apps/{APP}.png").is_file()


def test_reject_insecure_redirect_before_following():
    from core.icon_sources import _IconRedirect
    with pytest.raises(ValueError, match="HTTPS"):
        _IconRedirect().redirect_request(None, None, 302, "", {}, "http://example.org/thumb")


def test_local_asset_link_and_invalid_image(tmp_path):
    path = recipe(tmp_path, "./assets/icon.svg")
    (tmp_path / "icon.svg").write_bytes(SVG)
    (path.parent / "assets").symlink_to(tmp_path)
    with pytest.raises(ManifestError, match="linked"):
        load_manifest(path)
    with pytest.raises(DesktopError, match="decode"):
        publisher_source(load_manifest(recipe(tmp_path, "game.json")), tmp_path)


def test_nested_ico_and_unicode_linkinfo(tmp_path):
    folder = tmp_path / "drive_c/Games/Example"
    (folder / "bin").mkdir(parents=True)
    (folder / "bin/Play.exe").write_bytes(pe())
    art = folder / "data/locale/custom"
    art.mkdir(parents=True)
    (art / "Édition.ico").write_bytes(image("ICO"))
    launch = "C:/Games/Example/bin/Play.exe"
    plan = {"desktop": {"name": "Example"}, "launch": {"entrypoint": launch}}
    assert installed_icon(tmp_path, plan).selected["method"] == "other-icon"
    (folder / "bin/Play.exe").write_bytes(icon_pe())
    menu = tmp_path / "drive_c/users/Alice/Desktop"
    menu.mkdir(parents=True)
    header = link("", "")[:76]
    struct.pack_into("<I", header, 20, 2 | 64 | 128)
    target = (launch + "\0").encode("utf-16-le")
    info = struct.pack("<9I", 36 + len(target) + 2, 36, 1, 0, 0, 0, 0, 36, 36 + len(target))
    icon = "C:/Games/Example/data/locale/custom/Édition.ico"
    (menu / "Play.lnk").write_bytes(header + info + target + b"\0\0"
                                    + struct.pack("<H", len(icon)) + icon.encode("utf-16-le"))
    assert installed_icon(tmp_path, plan).selected["source"] == icon
    (folder / "icon.png").write_bytes(image())
    (menu / "Other.lnk").write_bytes(link(launch, "C:/Games/Example/icon.png"))
    assert installed_icon(tmp_path, plan).selected["method"] == "executable"
    (menu / "Other.lnk").write_bytes(link(launch, launch))
    assert installed_icon(tmp_path, plan).selected["source"] == launch


def test_invalid_auto_candidate_skipped(tmp_path):
    folder = tmp_path / "drive_c/Games/Example"
    folder.mkdir(parents=True)
    (folder / "Game.exe").write_bytes(pe())
    (folder / "Game.ico").write_bytes(b"corrupt")
    (folder / "icon.png").write_bytes(image())
    plan = {"desktop": {"name": "Example"}, "launch": {"entrypoint": "C:/Games/Example/Game.exe"}}
    result = installed_icon(tmp_path, plan)
    assert result.selected["format"] == "PNG"
    assert "C:/Games/Example/Game.ico" in result.excluded
    plan["desktop"]["icon"] = {"path": "C:/Games/Example/Game.ico"}
    with pytest.raises(DesktopError, match="cannot decode"):
        installed_icon(tmp_path, plan)


@pytest.mark.parametrize("target", ["flatpak", "appimage"])
@pytest.mark.parametrize("remote", [False, True])
def test_dependency_icon_replay(tmp_path, capsys, target, remote):
    from builder.dependency_lock import read_lock
    from tests.test_dependency_lock import recipe as dependency, definition, catalog

    work = tmp_path / "project"
    folder = work / "recipes/editor"
    folder.mkdir(parents=True)
    data = image(color="green")
    pin = hashlib.sha256(data).hexdigest()
    ref = "fixture@1/neutral"
    raw = dependency(ref)
    del raw["runtime"]["image"]
    icon = {"url": "https://example.org/art.png", "sha256": pin} if remote else "art.png"
    raw.update(desktop=dict(app()["desktop"], icon=icon), launch={"entrypoint": "C:/windows/system32/cmd.exe"})
    path = folder / "recipe.json"
    path.write_text(json.dumps(raw))
    (folder / "art.png").write_bytes(data)
    (work / "art.png").write_bytes(image(color="red"))
    cat = work / "catalog.json"
    cat.write_text(json.dumps(catalog(**{ref: definition("fixture")})))
    with patch("core.icon_sources.build_opener") as opener:
        response = opener.return_value.open.return_value.__enter__.return_value
        response.geturl.return_value = "https://example.org/art.png"
        response.read.return_value = data
        assert main(["sources", "prepare", str(path), "--icon-only", "--workspace", str(work)]) == 0
        assert json.loads(capsys.readouterr().out)["iconSha256"] == pin
        assert opener.call_count == int(remote)
    assert main(["dependency", "lock", str(path), "--workspace", str(work), "--target", target,
                 "--catalog", str(cat), "--catalog-sha256", hashlib.sha256(cat.read_bytes()).hexdigest()]) == 0
    lock = tmp_path / "lock.json"
    lock.write_text(capsys.readouterr().out)
    assert str(work) not in lock.read_text()
    value = json.loads(lock.read_bytes())
    spec = value["manifest"]["desktop"]["icon"]
    assert spec["sha256"] == pin
    work = work.rename(tmp_path / "moved")
    asset = work / ("sources/.cage-icons/" + pin if remote else "recipes/editor/art.png")

    def replay():
        digest = hashlib.sha256(lock.read_bytes()).hexdigest()
        manifest = read_lock(lock, digest, work, None, target=target)[0]
        return publisher_source(manifest, work)

    with patch("core.icon_sources.build_opener", side_effect=AssertionError("offline")):
        assert replay() == data
        asset.write_bytes(image())
        with pytest.raises(ValueError, match="checksum"):
            replay()
        asset.unlink()
        with pytest.raises(ValueError, match="missing"):
            replay()
    if not remote:
        spec.pop("sha256")
        lock.write_text(json.dumps(value))
        with pytest.raises(ManifestError, match="regenerate"):
            replay()


@pytest.mark.parametrize("width,height", [(40, 20), (20, 40), (40, 40)])
@pytest.mark.parametrize("fit", ["contain", "cover"])
@pytest.mark.parametrize("viewport", ["percent", "numeric", "offset", "pixels", "relative"])
def test_svg_source_viewport(width, height, fit, viewport):
    x, y = (7, -5) if viewport == "offset" else (0, 0)
    bounds = f'viewBox="{x} {y} {width} {height}"'
    if viewport == "pixels":
        bounds = f'width="{width}px" height="{height}px"'
    if viewport == "relative":
        bounds += ' width="100%" height="100%"'
    shape = f'width="{width}" height="{height}"' if viewport == "numeric" else 'width="100%" height="100%"'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" {bounds}>'
           f'<rect x="{x}" y="{y}" {shape} fill="red" opacity="0.5"/></svg>')
    artwork = render(svg.encode(), {"fit": fit})
    for size, png in artwork.pngs.items():
        dx = size // 4 if fit == "contain" and width < height else 0
        dy = size // 4 if fit == "contain" and height < width else 0
        with Image.open(BytesIO(png)) as frame:
            assert frame.getbbox() == (dx, dy, size - dx, size - dy)
            assert frame.getpixel((size // 2, size // 2)) == (255, 0, 0, 128)


@pytest.mark.parametrize("alignment,bounds", [
    ("none", (0, 0, 4, 4)),
    ("", (0, 1, 4, 3)),
    ("xMidYMin meet", (0, 0, 4, 2)),
    ("xMaxYMid slice", (0, 0, 4, 4)),
])
@pytest.mark.parametrize("shape", ['width="100" height="50"', 'width="100%" height="100%"'])
@pytest.mark.parametrize("fit", ["contain", "cover"])
def test_svg_internal_alignment(alignment, bounds, shape, fit):
    from xml.etree import ElementTree as ET
    aspect = f'preserveAspectRatio="{alignment}"' if alignment else ""
    source = f"""<svg width="100px" height="100" viewBox="7 -5 100 50" {aspect}>
        <rect x="7" y="-5" {shape} fill="red"/>
        <rect x="7" y="-5" width="50" height="50" fill="blue"/></svg>"""
    art = render(source.encode(), {"fit": fit})
    assert art.dimensions == [(100, 100)]
    original = next(e for e in ET.fromstring(art.svg).iter() if e.get("viewBox") == "7 -5 100 50")
    assert original.get("preserveAspectRatio") == (alignment or "xMidYMid meet")
    for size, png in art.pngs.items():
        with Image.open(BytesIO(png)) as im:
            assert im.getbbox() == tuple(value * size // 4 for value in bounds)
            assert im.getpixel((size // 4, size // 3)) == (
                (255, 0, 0, 255) if "slice" in alignment else (0, 0, 255, 255))


@pytest.mark.parametrize("width,height", [(80, 40), (40, 80)])
@pytest.mark.parametrize("fit", ["contain", "cover"])
def test_fit_uses_svg_viewport(width, height, fit):
    source = f"""<svg width="{width}" height="{height}" viewBox="0 0 20 20" preserveAspectRatio="none">
        <rect width="100%" height="100%" fill="red"/></svg>"""
    art = render(source.encode(), dict(fit=fit, padding="10%", background="#0000ff"))
    for size, png in art.pngs.items():
        with Image.open(BytesIO(png)) as im:
            assert im.getpixel((0, 0)) == (0, 0, 255, 255)
            point = (size // 2, size // 5) if width > height else (size // 5, size // 2)
            assert im.getpixel(point) == ((255, 0, 0, 255) if fit == "cover" else (0, 0, 255, 255))


def test_svg_padded_crop_preserves_gradient_clip_and_alpha():
    svg = b"""<svg viewBox="0 0 40 20">
        <defs><linearGradient id="paint"><stop offset="0" stop-color="red"/>
        <stop offset="1" stop-color="blue"/></linearGradient>
        <clipPath id="clip"><rect width="20" height="20"/></clipPath></defs>
        <g clip-path="url(#clip)"><rect width="100%" height="100%" style="fill:url(#paint)"/></g></svg>"""
    art = render(svg, {"fit": "cover", "padding": "10%", "background": "#00ff0080"})
    for size, png in art.pngs.items():
        with Image.open(BytesIO(png)) as frame:
            for x in (0, 3 * size // 4):
                assert frame.getpixel((x, size // 2)) == (0, 255, 0, 128)
            r, g, b, a = frame.getpixel((size // 4, size // 2))
            assert r > b > g == 0 and a == 255


def test_icon_revision_is_independent_of_runtime_selection(tmp_path):
    from artifact.revisions import next_counter
    path = tmp_path / "editor.yaml"
    original = Path(__file__).resolve().parents[1] / "recipes/notepadplusplus-portable.cage.yaml"
    path.write_text(original.read_text().replace("desktop:\n", "desktop:\n  icon: art.png\n"))
    art = tmp_path / "art.png"
    art.write_bytes(image())
    recipe = load_manifest(path)
    key, digest = identity(recipe)
    first = next_counter(None, digest)
    for arch in ("x86_64", "aarch64"):
        assert identity(recipe.for_target(arch)) == (key, digest)
    art.write_bytes(image(color="green"))
    new_key, changed = identity(load_manifest(path))
    assert new_key == key
    assert next_counter(first, changed)["appRevision"] == 2


@pytest.mark.parametrize("fmt", ["png", "svg"])
@pytest.mark.parametrize("background", ["transparent", "#123456"])
def test_empty_cover_rejected_before_build(tmp_path, monkeypatch, capsys, fmt, background):
    path = recipe(tmp_path, dict(path=f"edge.{fmt}", fit="cover", background=background))
    file = path.parent / f"edge.{fmt}"
    if fmt == "svg":
        file.write_bytes(b'<svg viewBox="0 0 256 64"><rect width="32" height="64"/></svg>')
    else:
        source = Image.new("RGBA", (256, 64))
        source.paste("red", (0, 0, 32, 64))
        source.save(file)
    assert main(["sources", "verify", str(path), "--workspace", str(tmp_path)]) != 0
    assert "no visible artwork at 64x64" in capsys.readouterr().err
    with pytest.raises(DesktopError, match="no visible artwork"):
        build(tmp_path, monkeypatch, load_manifest(path))
    assert not (tmp_path / "output").exists()
    art = render(file.read_bytes(), {"fit": "contain"})
    for size, png in art.pngs.items():
        with Image.open(BytesIO(png)) as frame:
            assert frame.size == (size, size) and frame.getbbox()


def test_detail_must_survive_every_output_size(tmp_path):
    folder = tmp_path / "drive_c/Games/Example"
    folder.mkdir(parents=True)
    file = folder / "Game.png"
    plan = {"desktop": {"name": "Example"}, "launch": {"entrypoint": "C:/Games/Example/Game.exe"}}
    tiny = Image.new("RGBA", (256, 256))
    tiny.putpixel((128, 128), (255, 0, 0, 1))
    tiny.save(file)
    assert tiny.getbbox()
    with pytest.raises(ValueError, match="64x64"):
        render(file.read_bytes(), {})
    assert installed_icon(tmp_path, plan).selected["method"] == "fallback"
    (folder / "icon.png").write_bytes(image())
    assert installed_icon(tmp_path, plan).selected["source"].endswith("/icon.png")
    tiny.putpixel((128, 128), (255, 0, 0, 255))
    tiny.save(file)
    assert installed_icon(tmp_path, plan).selected["source"].endswith("/Game.png")
