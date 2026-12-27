"""Recipe, acquisition and sealing checks for the optional native translators."""
from dataclasses import replace
import hashlib
import io
import json
import struct
import tarfile
from unittest.mock import patch

import pytest

from artifact.desktop import validate_desktop_recipe
from builder import direct3d
from builder.pipeline import build_plan
from cage.cli import main
from core.capabilities import compile_capabilities
from core.compatibility import compatibility_environment
from core.manifest import Manifest, ManifestError
from core.modules.direct3d import HISTORY, RELEASES
from runtime.desktop_launch import DesktopError
from runtime.shared_flatpak.first_launch import compile_plan
from tests.test_component_updates import advance
from tests.test_desktop_export import app
from tests.test_first_launch import COMMIT, REF, recipe as portable
from tests.test_graphics import graphical


DXVK = dict(type="dxvk", version=RELEASES["dxvk"].version)
VKD3D = dict(type="vkd3d-proton", version=RELEASES["vkd3d-proton"].version)


def recipe(*modules, **policy):
    return Manifest.from_dict({**app(), "modules": list(modules), "compatibility": policy})


@pytest.mark.parametrize("modules,names", [
    ([DXVK], "d3d8 d3d9 d3d10core d3d11 dxgi"),
    ([VKD3D], "d3d12 d3d12core dxgi"),
    ([DXVK, VKD3D], "d3d8 d3d9 d3d10core d3d11 d3d12 d3d12core dxgi"),
    ([VKD3D, DXVK], "d3d8 d3d9 d3d10core d3d11 d3d12 d3d12core dxgi"),
])
@pytest.mark.parametrize("arch", ["win64", "win32"])
def test_ordered_plan(monkeypatch, modules, names, arch):
    monkeypatch.setattr(direct3d, "open_publisher_download", lambda *_a, **_kw: pytest.fail("network in plan"))
    manifest = recipe(*modules, arch=arch, dllPolicy={"mshtml": "disabled", "DxGi.DLL": "native"})
    assert manifest.to_dict()["modules"] == modules
    assert manifest.build.network == "none"
    assert set(compatibility_environment(manifest.compatibility)["WINEDLLOVERRIDES"].split(";")) == {
        "mshtml=", "mscoree=", "winemenubuilder.exe=", *(f"{name}=n" for name in names.split())}
    steps = [step for step in build_plan(manifest) if "moduleType" in step]
    assert [step["moduleType"] for step in steps] == [m["type"] for m in modules]
    files = [file for step in steps for file in step["metadata"]["files"]]
    expected = [(target, name + ".dll") for name in names.split()
                for target in (["system32", "syswow64"] if arch == "win64" else ["system32"])]
    assert sorted((f["target"], f["member"].split("/")[1]) for f in files) == sorted(expected)
    assert steps[0]["metadata"]["archives"]["dxvk"]["sha256"] == RELEASES["dxvk"].sha256
    for f in files:
        assert f["member"].startswith("x64/") == (arch == "win64" and f["target"] == "system32")
        assert f["sha256"] == RELEASES[f["project"]].files[f["member"]]
    raw = manifest.to_dict()
    assert Manifest.from_dict(raw).to_dict() == raw
    assert build_plan(Manifest.from_dict(raw, stored=True)) == build_plan(manifest)


@pytest.mark.parametrize("modules", [
    [dict(type="dxvk")], [dict(type="vkd3d-proton")],
    [dict(type="dxvk"), dict(type="vkd3d-proton")],
    [VKD3D, dict(type="dxvk")], [DXVK, dict(type="vkd3d-proton")],
])
def test_omitted_versions_resolve_to_the_same_pinned_build(modules):
    resolved = recipe(*modules)
    pinned = recipe(*[dict(m, version=RELEASES[m["type"]].version) for m in modules])
    assert resolved.to_dict() == pinned.to_dict()
    assert build_plan(resolved) == build_plan(pinned)
    assert Manifest.from_dict(resolved.to_dict(), stored=True) == resolved


def test_only_source_recipes_follow_the_qualified_default(monkeypatch):
    raw = {**app(), "modules": [{"type": "dxvk"}]}
    with pytest.raises(ManifestError, match="version"):
        Manifest.from_dict(raw, stored=True)
    original = Manifest.from_dict(raw).to_dict()
    previous = RELEASES["dxvk"]
    advance(monkeypatch, "dxvk")
    assert RELEASES["dxvk"].version != previous.version
    assert Manifest.from_dict(raw).modules[0].version == RELEASES["dxvk"].version
    assert original["modules"] == [DXVK]
    assert Manifest.from_dict(original, stored=True).to_dict() == original
    for modules in ([DXVK, VKD3D], [VKD3D, DXVK]):
        first = recipe(*modules).modules[0]
        archive = first.build()[0].metadata["archives"]["dxvk"]
        assert (archive["version"], archive["sha256"]) == (previous.version, previous.sha256)


@pytest.mark.parametrize("modules", [
    [dict(DXVK, version=None)], [dict(VKD3D, version="")], [dict(DXVK, version="3.0")],
    [dict(DXVK, version="latest")], [dict(VKD3D, version=3.2)],
    [dict(DXVK, url="https://example.org")], [dict(VKD3D, sha256="0" * 64)],
    [DXVK, DXVK], [VKD3D, VKD3D], [DXVK, dict(type="dll", overrides={"D3D11.DLL": "builtin"})],
    [VKD3D, dict(type="dll", install=dict(source="foo/DXGI.dll", target="system32", sha256="0" * 64))],
])
def test_reject_unsupported_and_competing_modules(modules):
    with pytest.raises(ManifestError):
        recipe(*modules)


@pytest.mark.parametrize("policy", [dict(dllPolicy={"DxGi.dll": "builtin"}),
                                     dict(env={"WINEDLLOVERRIDES": "d3d12=b"}),
                                     dict(env={"WINEARCH": "win32"})])
def test_conflicting_policy(policy):
    with pytest.raises(ManifestError, match="Direct3D|WINEDLLOVERRIDES"):
        recipe(VKD3D, **policy)


def test_generated_overrides_preserve_unattended_desktop_startup():
    assert "WINEDLLOVERRIDES" not in compatibility_environment(recipe().compatibility)
    for policy in ({}, {"mscoree": "builtin"}):
        manifest = recipe(VKD3D, dllPolicy=policy)
        overrides = compatibility_environment(manifest.compatibility)["WINEDLLOVERRIDES"].split(";")
        assert {"mscoree=b" if policy else "mscoree=", "mshtml=", "winemenubuilder.exe=",
                "dxgi=n", "d3d12=n", "d3d12core=n"} == set(overrides)


def test_no_permission_or_offline_workflow_changes():
    raw = graphical()
    before = compile_capabilities(Manifest.from_dict(raw).to_dict(), "flatpak")
    manifest = Manifest.from_dict({**raw, "modules": [DXVK, VKD3D]})
    assert compile_capabilities(manifest.to_dict(), "flatpak")["contractDigest"] == before["contractDigest"]
    normal = recipe(DXVK, VKD3D)
    assert validate_desktop_recipe(normal)["architecture"] == "x86_64"
    shared, _ = portable()
    shared["modules"][1:1] = [DXVK, VKD3D]
    with pytest.raises(DesktopError, match="offline recipe"):
        compile_plan(shared, REF, COMMIT)
    with pytest.raises(DesktopError, match="module"):
        validate_desktop_recipe(normal, locked_dependencies=True)
    with pytest.raises(DesktopError, match="win64"):
        validate_desktop_recipe(recipe(DXVK, arch="win32"))


@pytest.mark.parametrize("target", ["flatpak", "appimage"])
def test_desktop_dry_run_does_not_acquire(target, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(direct3d, "open_publisher_download", lambda *_a, **_kw: pytest.fail("network in dry run"))
    source = tmp_path / "recipe.json"
    source.write_text(json.dumps({**app(), "modules": [dict(type="dxvk"), dict(type="vkd3d-proton")]}))
    cache = tmp_path / "cache"
    assert main(["build", str(source), "--target", target, "--dry-run", "--module-cache-dir", str(cache)]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert [s["moduleType"] for s in plan["phases"] if "moduleType" in s] == ["dxvk", "vkd3d-proton"]
    for step in plan["phases"]:
        if "moduleType" in step:
            name = step["moduleType"]
            assert step["metadata"]["archives"][name]["version"] == RELEASES[name].version
    assert not cache.exists()


def test_no_raw_launch_overrides_or_unknown_policy_schema():
    raw = app()
    raw["launch"]["env"] = {"WINEDLLOVERRIDES": "dxgi=b"}
    with pytest.raises(ManifestError, match="WINEDLLOVERRIDES"):
        Manifest.from_dict({**raw, "modules": [DXVK]})
    with pytest.raises(ManifestError, match="schemaVersion"):
        recipe(DXVK, schemaVersion="unknown")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fixture(monkeypatch, fault=None):
    """A tiny deterministic PE fixture. The real upstream files stay out of the repo."""
    pe = bytearray(88)
    struct.pack_into("<2s58xI4sH16xH", pe, 0, b"MZ", 64, b"PE\0\0",
                     0x14C if fault == "machine" else 0x8664, 0 if fault == "exe" else 0x2000)
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        archive.addfile(tarfile.TarInfo("../outside"))
        member = tarfile.TarInfo(f"dxvk-{DXVK['version']}/x64/dxgi.dll")
        member.size = len(pe)
        if fault == "link":
            member.type, member.linkname, member.size = tarfile.SYMTYPE, "../outside", 0
        if fault != "missing":
            archive.addfile(member, io.BytesIO(pe))
    data = stream.getvalue()
    release = replace(RELEASES["dxvk"], size=len(data), sha256=digest(data),
                      files={"x64/dxgi.dll": digest(pe) if fault != "member" else "0" * 64})
    monkeypatch.setitem(HISTORY["dxvk"], release.version, release)
    monkeypatch.setitem(RELEASES, "dxvk", release)
    requests = []

    def download(request, *, timeout):
        requests.append(request.full_url)
        payload = {"length": data + b"x", "archive": b"x" + data[1:]}.get(fault, data)
        response = io.BytesIO(payload)
        response.geturl = lambda: "http://insecure.example/" if fault == "redirect" else release.url
        return response

    monkeypatch.setattr(direct3d, "open_publisher_download", download)
    return release, pe, requests


def test_cache_reuse_and_sealed_prefix(tmp_path, monkeypatch):
    release, pe, requests = fixture(monkeypatch)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    manifest = recipe(DXVK)
    for folder in ("one", "two"):
        direct3d.stage(manifest, tmp_path / folder)
        assert (tmp_path / folder / "x64/dxgi.dll").read_bytes() == pe
    assert requests == [release.url]
    assert not (tmp_path / "outside").exists()
    cache = tmp_path / "cage/direct3d" / release.sha256
    cache.write_bytes(b"x" * release.size)
    with pytest.raises(ValueError, match="SHA-256"):
        direct3d.stage(manifest, tmp_path / "three")
    assert requests == [release.url]
    system = tmp_path / "drive_c/Windows/System32"
    system.mkdir(parents=True)
    dll = system / "DxGi.dll"
    dll.write_bytes(pe)
    direct3d.verify_install(manifest, tmp_path)
    dll.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="changed"):
        direct3d.verify_install(manifest, tmp_path)
    dll.write_bytes(pe)
    local = tmp_path / "drive_c" / manifest.launch.entrypoint.replace("\\", "/")[3:]
    local.parent.mkdir(parents=True, exist_ok=True)
    local.with_name("DxGi.dll").write_bytes(b"shadow")
    with pytest.raises(ValueError, match="app-local"):
        direct3d.verify_install(manifest, tmp_path)


def test_both_system_dlls_checked_with_one_app_local_lookup(tmp_path, monkeypatch):
    release, pe, _ = fixture(monkeypatch)
    monkeypatch.setitem(release.files, "x32/dxgi.dll", digest(b"32-bit"))
    manifest = recipe(DXVK, arch="win64")
    windows = tmp_path / "drive_c/Windows"
    for folder, data in (("System32", pe), ("SysWOW64", b"32-bit")):
        (windows / folder).mkdir(parents=True)
        (windows / folder / "dxgi.dll").write_bytes(data)
    with patch.object(direct3d, "prefix_target", wraps=direct3d.prefix_target) as resolve:
        direct3d.verify_install(manifest, tmp_path)
    local = manifest.launch.entrypoint.rsplit("/", 1)[0] + "/dxgi.dll"
    assert [call.args[1] for call in resolve.call_args_list].count(local) == 1
    (windows / "SysWOW64/dxgi.dll").write_bytes(b"changed")
    with pytest.raises(ValueError, match="changed"):
        direct3d.verify_install(manifest, tmp_path)


@pytest.mark.parametrize("fault", ["length", "archive", "redirect", "missing", "member", "link", "machine", "exe"])
def test_acquisition_fails_closed(tmp_path, monkeypatch, fault):
    release, _, _ = fixture(monkeypatch, fault)
    with pytest.raises(ValueError):
        direct3d.stage(recipe(DXVK), tmp_path / "stage", tmp_path)
    assert not (tmp_path / "stage/x64/dxgi.dll").exists()
    if fault in {"archive", "length", "redirect"}:
        assert not (tmp_path / "direct3d" / release.sha256).exists()


def test_cache_link_rejected(tmp_path, monkeypatch):
    release, _, requests = fixture(monkeypatch)
    (tmp_path / "direct3d").mkdir()
    (tmp_path / "direct3d" / release.sha256).symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="unsafe"):
        direct3d.stage(recipe(DXVK), tmp_path / "stage", tmp_path)
    assert requests == []
