"""Exercise Flatpak's staged hook with no network, downloaded commands or real provider."""
from configparser import ConfigParser
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import tarfile

import pytest

from artifact.shared_runtime import _proton_downloads
from runtime import desktop_launch as desktop
from runtime.shared_flatpak import apply_extra, proton


def archive(path, members):
    with tarfile.open(path, "w:gz" if path.suffix == ".gz" else "w:xz") as tar:
        for name, data in members:
            item = tarfile.TarInfo(name)
            item.mode = 0o755
            if isinstance(data, bytes):
                item.size = len(data)
                tar.addfile(item, BytesIO(data))
            else:
                item.type, item.linkname = data
                tar.addfile(item)


@pytest.mark.parametrize("name,link", [
    ("/outside", b"x"), ("other/file", b"x"), ("root/../bad", b"x"),
    ("root/device", (tarfile.FIFOTYPE, "")),
    ("root/alias", (tarfile.SYMTYPE, "../escape")),
    ("root/alias", (tarfile.SYMTYPE, "/absolute")),
    ("root/alias", (tarfile.LNKTYPE, "../outside")),
    ("root/app", b"again"), ("root/huge", b"0123456789"),
])
def test_refuse_unsafe_members(tmp_path, name, link):
    source = tmp_path / "root.tar.gz"
    archive(source, [("root/app", b"first"), (name, link)])
    with pytest.raises(ValueError):
        apply_extra.unpack(source, tmp_path / "ge", 10)
    assert list(tmp_path.iterdir()) == [source]


@pytest.mark.parametrize("arch,suffix", [("aarch64", "-arm64"), ("x86_64", "")])
def test_pinned_urls_and_sizes(arch, suffix):
    ge, depot = f"GE-Proton11-20-{arch}.tar.gz", f"SteamLinuxRuntime_4{suffix}.tar.xz"
    pin = dict(size=123, sha256="a" * 64)
    target = dict(architecture=arch, release="GE-Proton11-20", steamRuntime="4.0.20261209.273066",
                  archives={ge: pin, depot: pin})
    rows = [dict(path=p, bytes=i) for i, p in enumerate(("ge/file", "pv/tool", "depot/file"), 1)]
    one, two = _proton_downloads(target, rows)
    assert one["url"] == "https://github.com/GloriousEggroll/proton-ge-custom/releases/download/GE-Proton11-20/" + ge
    assert two["url"] == "https://repo.steampowered.com/steamrt4/images/4.0.20261209.273066/" + depot
    assert (one["installedSize"], two["installedSize"]) == (1, 3)
    for change in (dict(release="latest"), dict(steamRuntime="latest-public-beta"), dict(archives={ge: pin}),
                   dict(archives={ge: dict(pin, size=True), depot: pin}), dict(archives={ge: dict(pin, sha256="a"), depot: pin})):
        with pytest.raises(desktop.DesktopError):
            _proton_downloads(dict(target, **change), rows)


@pytest.mark.skipif(not shutil.which("flatpak"), reason="needs flatpak build-finish")
def test_independent_payload_metadata(tmp_path, monkeypatch):
    from artifact import shared_runtime

    hook = library = b"original"

    def prepare(files, platform, arch):
        (files / "share/cage").mkdir(parents=True)
        (files / "apply_extra").write_bytes(hook if files.parent.name == "ge" else b"original")
        (files / "liblzma").write_bytes(library if files.parent.name == "depot" else b"original")

    monkeypatch.setattr(shared_runtime, "_stage_preparation", prepare)
    downloads = [dict(name=name, url="https://example.invalid/" + name, size=123, sha256=digit * 64)
                 for name, digit in (("tool.tar.gz", "1"), ("runtime.tar.xz", "2"))]
    ref = "org.example.Shared/x86_64/"

    def stage(branch):
        output = tmp_path / branch
        (output / "files/share/cage").mkdir(parents=True)
        parent = ConfigParser()
        parent.read_string("".join(shared_runtime._stage_payloads(output, ref + branch, "x86_64", [], downloads)))
        return parent

    parent = stage("a")
    for name, item in zip(("ge", "depot"), downloads, strict=True):
        extension = parent["Extension " + proton.PAYLOADS[name]]
        assert extension["directory"] == "share/cage/" + name
        assert not extension.getboolean("no-autodownload")
        metadata = ConfigParser()
        metadata.read(tmp_path / "a" / name / "metadata")
        assert metadata["ExtensionOf"]["ref"] == "runtime/" + ref + "a"
        assert "sdk" not in metadata["Runtime"]
        extra = metadata["Extra Data"]
        assert extra.getboolean("NoRuntime")
        assert extra["checksum"] == item["sha256"] and "checksum1" not in extra

    def versions(config):
        return [config["Extension " + proton.PAYLOADS[name]]["version"] for name in ("ge", "depot")]

    ge, depot = versions(parent)
    assert versions(stage("b")) == [ge, depot]
    hook = b"corrected"
    changed, same = versions(stage("c"))
    assert changed != ge and same == depot
    library = b"updated"
    same, changed_depot = versions(stage("d"))
    assert same == changed and changed_depot != depot
    downloads[0]["sha256"] = "3" * 64
    new_ge, same = versions(stage("e"))
    assert new_ge != changed and same == changed_depot
    downloads[1]["sha256"] = "4" * 64
    same, new_depot = versions(stage("f"))
    assert same == new_ge and new_depot != changed_depot


def fixture(files):
    extra, cage, share = (files / name for name in ("archives", "cage", "share/cage"))
    for path in (extra, cage, share):
        path.mkdir(parents=True)
    for name in ("ge", "depot"):
        (cage / name).symlink_to(f"../share/cage/{name}/extra/{name}")
    name = "pressure-vessel-wrap"
    ge, rt = extra / "tool.tar.gz", extra / "runtime.tar.xz"
    archive(ge, [("tool", (tarfile.DIRTYPE, "")), ("tool/proton", b"tool"), ("tool/hard", (tarfile.LNKTYPE, "tool/proton")),
                 ("tool/soft", (tarfile.SYMTYPE, "proton"))])
    archive(rt, [("runtime/pressure-vessel/bin/" + name, b"original"),
                 ("runtime/pressure-vessel/bin/pv-verify", b"verifier")])
    downloads = [dict(name=p.name, size=p.stat().st_size, installedSize=32) for p in (ge, rt)]
    expected = files / "expected"
    (expected / "ge").mkdir(parents=True)
    (expected / "ge/soft").symlink_to("proton")
    for file in ("proton", "hard"):
        (expected / "ge" / file).write_bytes(b"tool")
    directory = expected / "depot/pressure-vessel/bin"
    directory.mkdir(parents=True)
    (directory / name).write_bytes(b"original")
    (directory / "pv-verify").write_bytes(b"verifier")
    for path in expected.rglob("*"):
        if not path.is_symlink():
            path.chmod(0o755)
    digest = desktop.digest_json(desktop.inventory_tree(expected))
    parts = {}
    for name, item in zip(("ge", "depot"), downloads, strict=True):
        part = share / name
        (part / "extra").mkdir(parents=True)
        (part / "share/cage").mkdir(parents=True)
        (extra / item["name"]).rename(part / "extra" / item["name"])
        rows = [r for r in desktop.inventory_tree(expected) if r["path"].split("/", 1)[0] == name]
        config = dict(architecture=os.uname().machine, directory=name, download=item,
                      stagedInventorySha256=desktop.digest_json(rows))
        parts[name] = part, config
    return parts, dict(extraDigest=digest, pins={})


def prepare(part, config):
    (part / "share/cage/component-sources.json").write_text(json.dumps(config))
    apply_extra.prepare(part)


def test_hook_preserves_depot_and_checks_untracked_files(tmp_path):
    parts, target = fixture(tmp_path)
    cage = tmp_path / "cage"
    for part, config in parts.values():
        prepare(part, config)
        for row in apply_extra.normalized(desktop.inventory_tree(part / "extra")):
            if row["type"] != "symlink":
                (part / "extra" / row["path"]).chmod(row["mode"])
    extra = parts["depot"][0] / "extra"
    assert sorted(p.name for p in extra.iterdir()) == ["depot", "pv"]
    assert not list((extra / "pv/bin").iterdir())
    assert not (extra / "pv/stock-bin/pressure-vessel-wrap").exists()
    assert (extra / "pv/stock-bin/pv-verify").samefile(extra / "depot/pressure-vessel/bin/pv-verify")
    assert (cage / "ge/hard").samefile(cage / "ge/proton")
    assert (cage / "ge/soft").readlink() == Path("proton")
    assert (cage / "depot/pressure-vessel/bin/pressure-vessel-wrap").read_bytes() == b"original"
    proton.verify_installed(cage, target)
    (cage / "ge/hard").write_bytes(b"evil")
    with pytest.raises(desktop.DesktopError, match="inventory"):
        proton.verify_installed(cage, target)
    (cage / "depot").unlink()
    (cage / "depot").symlink_to("ge")
    with pytest.raises(desktop.DesktopError, match="layout"):
        proton.verify_installed(cage, target)


@pytest.mark.parametrize("fault", ("wrong-arch", "missing", "unexpected", "malformed", "truncated", "inventory"))
def test_incomplete_or_wrong_downloads_fail(tmp_path, fault):
    parts, _ = fixture(tmp_path)
    part, config = parts["ge"]
    ge = part / "extra/tool.tar.gz"
    if fault == "wrong-arch":
        config["architecture"] = "another"
    elif fault == "missing":
        ge.unlink()
    elif fault == "unexpected":
        ge.with_suffix(".other").touch()
    elif fault == "inventory":
        config["stagedInventorySha256"] = "0" * 64
    else:
        ge.write_bytes(b"malformed archive" if fault == "malformed" else ge.read_bytes()[:19])
        config["download"]["size"] = ge.stat().st_size
    with pytest.raises((ValueError, tarfile.TarError, EOFError)):
        prepare(part, config)


@pytest.mark.skipif(not shutil.which("flatpak"), reason="needs flatpak build-finish")
def test_preparation_closure(tmp_path, monkeypatch):
    from artifact import shared_runtime

    platform = tmp_path / "platform"
    lib = platform / "lib/x86_64-linux-gnu"
    for directory in (lib, platform / "lib/python3.13", platform / "bin"):
        directory.mkdir(parents=True)
    for file in ("ld-linux-x86-64.so.2", "libc.so.6", "libreadline.so.8", "libtinfo.so.6",
                 "libtinfow.so.6", "libncursesw.so.6", "libm.so.6", "libz.so.1", "liblzma.so.5", "libpython3.13.so.1.0"):
        (lib / file).write_bytes(b"bootstrap")
    for name in ("bash", "python3"):
        (platform / "bin" / name).write_bytes(b"program")
    runtime = tmp_path / "runtime"
    runtime.mkdir()
    launcher = runtime / "desktop_launch.py"
    shutil.copyfile(desktop.__file__, launcher)
    monkeypatch.setattr(desktop, "__file__", str(launcher))
    monkeypatch.setattr(proton, "__file__", str(runtime / "shared_flatpak/proton.py"))
    downloads = [dict(name=name, url="https://example.invalid/" + name, size=123, sha256=digit * 64)
                 for name, digit in (("tool.tar.gz", "1"), ("runtime.tar.xz", "2"))]

    def stage(branch):
        output = tmp_path / branch
        output.mkdir()
        shutil.copytree(platform, output / "files")
        (output / "files/share/cage").mkdir(parents=True)
        parent = ConfigParser()
        ref = "org.example.Shared/x86_64/" + branch
        parent.read_string("".join(shared_runtime._stage_payloads(output, ref, "x86_64", [], downloads)))
        return tuple(parent["Extension " + name]["version"] for name in proton.PAYLOADS.values())

    initial = stage("one")
    assert stage("repeat") == initial
    launcher.write_text(launcher.read_text().replace("Terminal=false", "Terminal=true"))
    assert stage("metadata") == initial
    launcher.write_text(launcher.read_text().replace("def host_dpi():", "def host_dpi():\n    return 120"))
    for name in ("umu-run", "pressure-vessel-wrap"):
        (platform / "bin" / name).write_bytes(b"changed")
    assert stage("launch") == initial
    (lib / "libz.so.1").write_bytes(b"changed")
    assert all(a != b for a, b in zip(stage("bootstrap"), initial))
    inventory = runtime / "desktop_inventory.py"
    inventory.write_bytes(Path(apply_extra.desktop.__file__).read_bytes())
    monkeypatch.setattr(apply_extra.desktop, "__file__", str(inventory))
    previous = stage("stable")
    inventory.write_bytes(inventory.read_bytes() + b"\n")
    assert all(a != b for a, b in zip(stage("updated"), previous))
