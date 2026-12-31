"""Builder-only checks. No credentials, package stores or host Wine required."""
import configparser
import json
from pathlib import Path

import pytest

from artifact import shared_runtime as runtime
from artifact.storage import StorageError
from runtime.desktop_launch import DesktopError, digest_json, inventory_tree
from tests.test_static_analysis import pe

REF = "org.example.Cage.Wine/x86_64/11.22-r4"
ELF = b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00"


def inputs(root):
    platform, wine = root / "platform", root / "wine"
    for tree in (platform, wine):
        (tree / "bin").mkdir(parents=True)
    for directory in ("share/licenses", "etc", "lib"):
        (platform / directory).mkdir(parents=True)
    (platform / ".ref").touch()
    (platform / "etc/resolv.conf").symlink_to("/run/host/monitor/resolv.conf")
    (platform / "share/licenses/link").symlink_to("/usr/share/licenses/common")
    (platform / "lib/i386-linux-gnu").symlink_to("../../app/lib/i386-linux-gnu")
    for path in [platform / "bin" / cmd for cmd in ("bash", "gpgv", "zenity", "python3.14")] + [
            wine / "bin/wine", wine / "bin/wineserver"]:
        path.write_bytes(ELF)
        path.chmod(0o755)
    (platform / "bin/python3").symlink_to("python3.14")
    for alias in ("wineboot", "winecfg"):
        (wine / "bin" / alias).symlink_to("wine")
    for arch in ("x86_64-unix", "x86_64-windows", "i386-windows"):
        (wine / "lib/wine" / arch).mkdir(parents=True)
    (wine / "lib/wine/x86_64-unix/ntdll.so").write_bytes(ELF)
    (wine / "lib/wine/x86_64-windows/ntdll.dll").write_bytes(pe(dll=True))
    (wine / "lib/wine/i386-windows/ntdll.dll").write_bytes(pe(0x14C, dll=True))
    (wine / "share/wine").mkdir(parents=True)
    (wine / "share/wine/wine.inf").write_text("fixture")
    return platform, wine


def pins(platform, wine):
    return dict(platform_commit=runtime.desktop_target()["platformCommit"],
                platform_digest=digest_json(inventory_tree(platform, state_snapshot=True)),
                wine_digest=digest_json(inventory_tree(wine)),
                wine_source="https://example.org/wine/releases/11.22-r4", wine_version="11.22")


def test_complete_runtime_preserves_platform_without_shadowing_tools(tmp_path):
    platform, wine = inputs(tmp_path)
    expected = pins(platform, wine)
    output = runtime.stage_runtime(tmp_path / "context", platform, wine, REF, **expected)
    config = configparser.ConfigParser()
    config.read(output / "metadata")
    assert dict(config["Runtime"]) == dict(name=REF.split("/")[0], runtime=REF, sdk=REF)
    assert dict(config["Extension io.github.Pelagians.Cage.Policy"]) == {
        "directory": "share/cage/policy", "version": "1", "no-autodownload": "false", "autodelete": "false"}
    assert len(config.sections()) == 3
    gl = config["Extension org.freedesktop.Platform.GL"]
    assert gl["versions"] == "26.08;26.08-extra;1.4"
    assert gl["enable-if"] == gl["download-if"] == "active-gl-driver"
    assert gl["directory"] == "lib/x86_64-linux-gnu/GL"
    assert "lib/dri" in gl["merge-dirs"].split(";")
    assert (output / "export").is_dir()
    files = output / "files"
    share = files / "share/cage"
    assert not list((share / "policy").iterdir())
    assert not (files / ".ref").exists()
    assert (files / "etc/resolv.conf").readlink() == Path("/run/host/monitor/resolv.conf")
    assert (files / "cage/lib/wine/i386-windows/ntdll.dll").is_file()
    assert (files / "cage/bin/wineboot").readlink() == Path("wine")
    assert not (files / "cage/bin/wine").samefile(wine / "bin/wine")
    sources = json.loads((share / "component-sources.json").read_bytes())
    assert sources["platform"]["inventorySha256"] == expected["platform_digest"]
    assert sources["wine"]["inventorySha256"] == expected["wine_digest"]
    assert sources["wine"]["stagedInventorySha256"] == digest_json(inventory_tree(files / "cage"))
    assert expected == pins(platform, wine)
    with pytest.raises(FileExistsError):
        runtime.stage_runtime(output, platform, wine, REF, **expected)


@pytest.mark.parametrize("field,bad", [
    ("ref", REF + "\n[Environment]"), ("ref", "org.example.Wine/aarch64/11"),
    ("wine_source", "https://secret@example.org/download"), ("wine_source", ""),
    ("wine_version", "11.22-r4"), ("platform_commit", "a" * 64),
    ("platform_digest", "a" * 64), ("wine_digest", "a" * 64),
])
def test_reject_unreviewed_runtime(tmp_path, field, bad):
    trees = inputs(tmp_path)
    values = dict(ref=REF, **pins(*trees))
    values[field] = bad
    with pytest.raises(DesktopError):
        runtime.stage_runtime(tmp_path / "context", *trees, **values)
    assert not (tmp_path / "context").exists()


@pytest.mark.parametrize("member,content", [
    ("wine/bin/gpgv", ELF), ("wine/bin/wineboot", ELF), ("wine/bin/wine", b"#!/bin/bash"),
    ("wine/lib/wine/i386-unix", b"x"), ("wine/share/cage", b"x"),
    ("wine/lib/wine/x86_64-windows/ntdll.dll", pe(0x14C, dll=True)),
    ("wine/lib/wine/i386-windows/ntdll.dll", pe(dll=True)),
    ("platform/bin/zenity", None), ("platform/bin/gpgv", None), ("platform/bin/gpgv", "bash"),
    ("platform/share/cage", "/tmp"), ("platform/etc/untrusted", "/home"),
    ("platform/bin/python3", "bash"), ("wine/share/wine/wine.inf", "../../bin/wine"),
    ("wine/lib/wine/x86_64-unix/alias", "../../../bin/wine"),
    ("wine/share/wine/wine.inf", None), ("wine/bin/winecfg", "wineserver"),
])
def test_reject_invalid_layout_even_when_pinned(tmp_path, member, content):
    trees = inputs(tmp_path)
    path = tmp_path / member
    path.unlink(missing_ok=True)
    if isinstance(content, (bytes, bytearray)):
        path.write_bytes(content)
        path.chmod(0o755)
    elif content:
        path.symlink_to(content)
    with pytest.raises(DesktopError):
        runtime.stage_runtime(tmp_path / "context", *trees, REF, **pins(*trees))
    assert not (tmp_path / "context/metadata").exists()


def test_refuse_output_and_source_aliases(tmp_path):
    platform, wine = inputs(tmp_path)
    values = pins(platform, wine)
    (tmp_path / "outside").symlink_to(wine)
    with pytest.raises(StorageError):
        runtime.stage_runtime(tmp_path / "outside/out", platform, wine, REF, **values)
    with pytest.raises(DesktopError):
        runtime.stage_runtime(platform / "out", platform, wine, REF, **values)
    (wine / "share/wine/alias").symlink_to(platform / "bin/gpgv")
    with pytest.raises(DesktopError, match="escaping"):
        runtime.stage_runtime(tmp_path / "out", platform, wine, REF, **values)


@pytest.mark.parametrize("name", ["gpgv", "wineserver"])
def test_reverify_staged_content(tmp_path, monkeypatch, name):
    trees = inputs(tmp_path)
    copy = runtime.copy_file

    def change(source, destination):
        copy(source, destination)
        if Path(source).name == name:
            Path(destination).write_bytes(ELF + b"changed")

    monkeypatch.setattr(runtime, "copy_file", change)
    with pytest.raises(DesktopError, match="inventory mismatch|staged platform changed"):
        runtime.stage_runtime(tmp_path / "context", *trees, REF, **pins(*trees))
    assert set(tmp_path.iterdir()) == set(trees)


def test_local_mono_requires_mixed_pe_and_independent_receipt(tmp_path):
    platform, wine = inputs(tmp_path)
    expected = pins(platform, wine)
    expected["wine_version"] = runtime.desktop_target()["version"]
    definition = runtime.mono_definition(expected["platform_digest"], expected["wine_digest"], "a" * 64)
    assert definition["publication"] == "local-only"
    assert all("  /usr/cage/" in line for line in definition["loaderInventory"][1:])
    foundation = tmp_path / "foundation"
    foundation.mkdir()
    (foundation / "receipt.json").write_text("{}")
    output = tmp_path / "context"
    with pytest.raises(DesktopError, match="unreviewed local Mono"):
        runtime.stage_runtime(output, platform, wine, REF, mono=(foundation, "0" * 64), **expected)
    assert not (output / "metadata").exists()
    (wine / "lib/wine/i386-windows/ntdll.dll").unlink()
    with pytest.raises(DesktopError, match="mixed-architecture"):
        runtime._wine_files(wine, digest_json(inventory_tree(wine)), mono=True)


def test_legacy_amd64_without_wow64_still_stages(tmp_path):
    platform, wine = inputs(tmp_path)
    wow = wine / "lib/wine/i386-windows"
    (wow / "ntdll.dll").unlink()
    with pytest.raises(DesktopError):
        runtime.stage_runtime(tmp_path / "partial", platform, wine, REF, **pins(platform, wine))
    wow.rmdir()
    out = runtime.stage_runtime(tmp_path / "context", platform, wine, REF, **pins(platform, wine))
    assert not (out / "files/cage/lib/wine/i386-windows").exists()
    with pytest.raises(DesktopError, match="mixed-architecture"):
        runtime._wine_files(wine, digest_json(inventory_tree(wine)), mono=True)


def test_arm_stage_uses_only_exact_arm_payload(tmp_path, monkeypatch):
    platform, wine = inputs(tmp_path)
    arm = runtime.desktop_target("wine-arm64ec")
    ref = "org.example.Wine/aarch64/11"
    pins_arm = dict(pins(platform, wine), wine_source=arm["baseSource"], wine_version=arm["version"],
                    platform_commit=arm["platformCommit"])
    out = tmp_path / "runtime"
    with pytest.raises(DesktopError, match="locked ARM"):
        runtime.stage_runtime(out, platform, wine, ref, **pins_arm)
    (platform / "lib/i386-linux-gnu").unlink()
    (platform / "lib/arm-linux-gnueabihf").symlink_to("/app/lib/arm-linux-gnueabihf")
    for path in (platform / "bin").iterdir():
        if not path.is_symlink():
            path.write_bytes(ELF[:-2] + (183).to_bytes(2, "little"))
    for program in ("wine", "wineserver"):
        path = wine / "bin" / program
        binary = path.rename(path.with_name(program + "64"))
        path.symlink_to(binary.name)
        binary.write_bytes(ELF[:-2] + (183).to_bytes(2, "little"))
    tree = wine / "lib64/wine-wow64/wine"
    tree.parent.mkdir(parents=True)
    (wine / "lib/wine").rename(tree)
    for kind in ("unix", "windows"):
        (tree / ("x86_64-" + kind)).rename(tree / ("aarch64-" + kind))
    (tree / "aarch64-windows/ntdll.dll").write_bytes(pe(0xaa64, dll=True))
    arm["payloadDigest"] = digest_json(inventory_tree(wine))
    monkeypatch.setattr(runtime, "desktop_target", lambda provider: arm)
    pins_arm.update(wine_digest=arm["payloadDigest"],
                    platform_digest=digest_json(inventory_tree(platform, state_snapshot=True)))
    with pytest.raises(DesktopError):
        runtime.stage_runtime(out, platform, wine, ref, mono=("unused", "a"*64), **pins_arm)
    runtime.stage_runtime(out, platform, wine, ref, **pins_arm)
    assert "directory=lib/aarch64-linux-gnu/GL" in (out / "metadata").read_text()
    assert (out / "files/cage/bin/wine").readlink() == Path("wine64")
    assert (out / "files/cage/lib64/wine-wow64/wine/i386-windows/ntdll.dll").is_file()
