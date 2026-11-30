import json

import pytest

from cage.cli import main
from artifact.bundle import create_bundle
from artifact.inspection import verify_bundle
from core.manifest import Manifest
from core.windows_paths import (
    WindowsPathError, audit_drive, component_key, copy_into_drive, prefix_target, resolve_drive, split_path,
)


def test_preserves_spelling_and_architecture(tmp_path):
    drive = tmp_path / "drive_c"
    for name in ("System32", "SysWOW64", "Program Files"):
        (drive / "Windows" / name).mkdir(parents=True)
    assert prefix_target(tmp_path, "c:\\windows/SysWOW64\\Demo.dll") == drive / "Windows/SysWOW64/Demo.dll"
    assert prefix_target(tmp_path, "C:/windows/system32/Demo.dll") == drive / "Windows/System32/Demo.dll"
    assert prefix_target(tmp_path, "C:/WINDOWS/program files/Démo.exe") == drive / "Windows/Program Files/Démo.exe"


def test_ordinal_names_do_not_expand_or_normalize():
    assert component_key("DÉMO") == component_key("démo")
    assert component_key("ᾀ") == component_key("ᾈ")
    assert component_key("\u0264") == component_key("\ua7cb")
    assert component_key("\u1c8a") == component_key("\u1c89")
    for a, b in [("Straße", "STRASSE"), ("K", "K"), ("é", "e\u0301"), ("𐐀", "𐐨"), ("ς", "σ")]:
        assert component_key(a) != component_key(b)


@pytest.mark.parametrize("path", ["C:relative", "//server/share", "C:/..", "C:/A//B", "C:/aux.txt",
                                 "C:/test.", "C:/test ", "C:/file:stream", "C:/A/\x00"])
def test_rejects_ambiguous_or_unscoped_paths(path):
    with pytest.raises(WindowsPathError):
        split_path(path)


def test_audit_reports_collisions_even_with_exact_match(tmp_path, capsys):
    drive = tmp_path / "drive_c"
    (drive / "Mixed/Program").mkdir(parents=True)
    (drive / "Mixed/PROGRAM").write_text("file collides with directory")
    (drive / "Mixed/Foo").write_text("identical")
    (drive / "Mixed/FOO").write_text("identical")
    outside = tmp_path / "outside"
    outside.mkdir()
    (drive / "Link").symlink_to(outside)
    before = sorted(drive.rglob("*"))
    assert main(["prefix", "audit", str(tmp_path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["caseCollisions"] == [["Mixed/FOO", "Mixed/Foo"], ["Mixed/PROGRAM", "Mixed/Program"]]
    assert result["unsafePaths"] == ["Link"]
    assert sorted(drive.rglob("*")) == before
    for path in [("Mixed", "Program"), ("Link", "file")]:
        with pytest.raises(WindowsPathError):
            resolve_drive(drive, path)
    assert not audit_drive(drive, case_sensitive={("Mixed",)}).collisions
    assert resolve_drive(drive, ("mixed", "Program"), case_sensitive={("Mixed",)}).is_dir()


def test_merge_refuses_conflicts_before_copying(tmp_path):
    source, drive = tmp_path / "source", tmp_path / "drive"
    source.mkdir()
    (source / "a-new").write_bytes(b"new")
    (source / "b-dir").mkdir()
    (drive / "App").mkdir(parents=True)
    (drive / "App/B-DIR").write_bytes(b"original")
    with pytest.raises(WindowsPathError, match="file/directory collision"):
        copy_into_drive(drive, ("app",), source, merge=True)
    assert sorted(entry.name for entry in (drive / "App").iterdir()) == ["B-DIR"]


def test_bundle_rejects_an_ambiguous_windows_directory(tmp_path):
    from tests.bundle_fixtures import materialize_runnable_prefix

    manifest = Manifest.from_dict({"schemaVersion": "cage.app/v0", "name": "proof", "version": "1",
                                   "runtime": {"provider": "wine", "version": "11.0"},
                                   "launch": {"entrypoint": "C:/Windows/notepad.exe"}})
    bundle = create_bundle(manifest, tmp_path, dry_run=True)
    materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
    assert verify_bundle(bundle)["runnable"]
    (bundle / "prefix/drive_c/Windows").mkdir()
    result = verify_bundle(bundle)
    assert not result["runnable"]
    collision = next(check for check in result["runnabilityChecks"] if check["id"] == "windows-path-collisions")
    assert collision["details"]["collisions"] == [["Windows", "windows"]]
