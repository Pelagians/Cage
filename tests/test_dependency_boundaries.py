import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from builder import dependency_lock
from compat.eagle_adapter import diagnose
from compat.static_analysis import AnalysisError
from core.bottles_cab import cab_members, extract_cab_chain
from core.manifest import ManifestError
from tests.test_dependency_lock import CATALOG_HASH, catalog, definition, recipe


@pytest.mark.parametrize("path", ["../bad", "folder/../bad", "/bad", "C:/bad", "bad*", "folder//bad"])
def test_cab_only_accepts_literal_relative_members(path):
    with pytest.raises(ValueError, match="literal"):
        cab_members([{"path": path, "sha256": "a" * 64}])


def test_cab_expansion_limit_and_symlink_destination(tmp_path, monkeypatch):
    payload = b"x" * 512
    cabinet = tmp_path / "input.cab"
    cabinet.write_bytes(b"MSCF" + bytes(32))
    tool = tmp_path / "cabextract"
    tool.write_text("#!/bin/sh\nhead -c 512 /dev/zero | tr '\\000' x\n")
    tool.chmod(0o755)
    monkeypatch.setattr("shutil.which", lambda name: str(tool))
    members = [{"path": "inner.dll", "sha256": hashlib.sha256(payload).hexdigest()}]
    output = tmp_path / "new-file"
    output.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="new file"):
        extract_cab_chain(cabinet, output, members, 32)
    output.unlink()
    with pytest.raises((ValueError, subprocess.CalledProcessError)):
        extract_cab_chain(cabinet, output, members, 32)
    assert not output.exists()
    assert list(tmp_path.glob(".cage-cab-*")) == []


def test_wrong_msi_product_code_is_rejected_before_any_install(tmp_path, monkeypatch):
    monkeypatch.setattr(dependency_lock, "_file_machine", lambda path: "x86")
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/msiinfo")

    def inspect(command, **kwargs):
        if command[1] == "suminfo":
            return "Template: Intel;1033\n"
        return "ProductCode\t{11000000-0000-0000-0000-000000000000}\n"

    monkeypatch.setattr(subprocess, "check_output", inspect)
    operation = {"type": "windows-service", "action": "msi-install", "architecture": "x86",
                 "source": "helper.exe", "payload": "payload.msi",
                 "productCode": "{22000000-0000-0000-0000-000000000000}"}
    with pytest.raises(ManifestError, match="ProductCode differs"):
        dependency_lock._verify_architecture([operation], "x86", tmp_path, "win64")


def test_desktop_lock_cannot_switch_formats(tmp_path):
    ref = "fixture@1/neutral"
    source = recipe(ref)
    source["runtime"] = {"provider": "wine", "version": "11.0", "network": "none"}
    source["desktop"] = {"id": "io.github.Pelagians.Cage.LockTest", "name": "Lock test",
                         "summary": "Lock test", "license": "GPL-3.0-only",
                         "homepage": "https://github.com/Pelagians/Cage", "categories": ["Utility"],
                         "documentsDirectory": "CageLockTest"}
    source["launch"] = {"entrypoint": "C:/windows/system32/cmd.exe"}
    value = dependency_lock.compile_lock(source, catalog(**{ref: definition("fixture")}), CATALOG_HASH,
                                         None, tmp_path, target="flatpak")
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(value))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    assert dependency_lock.read_lock(path, digest, tmp_path, None, target="flatpak")[1] is None
    with pytest.raises(ManifestError, match="desktop format differs"):
        dependency_lock.read_lock(path, digest, tmp_path, None, target="appimage")


def test_eagle_timeout_removes_only_its_named_container(monkeypatch):
    args = SimpleNamespace(image="registry.example/wine@sha256:" + "1" * 64, config_sha256="2" * 64,
                           eagle_sha256="3" * 64, providers_sha256="4" * 64,
                           target=None, profile=None, target_sha256=None)
    commands = []

    def output(command, **kwargs):
        commands.append(command)
        if command[1] == "info":
            return "true\n"
        if command[1] == "image":
            return json.dumps([{"Digest": "sha256:" + "1" * 64, "Id": "2" * 64,
                                "Os": "linux", "Architecture": "amd64"}])
        assert "--pull=never" in command and "--network=none" in command
        raise subprocess.TimeoutExpired(command, 145)

    def cleanup(command, **kwargs):
        commands.append(command)
        assert kwargs["check"] and kwargs["timeout"] == 20

    monkeypatch.setattr(subprocess, "check_output", output)
    monkeypatch.setattr(subprocess, "run", cleanup)
    with pytest.raises(AnalysisError, match="timed out"):
        diagnose(args)
    assert commands[-1] == ["podman", "rm", "-f", commands[-2][3]]
