import json

from cage.cli import main
from core.windows_normalize import plan_normalization
from core.windows_paths import audit_drive


def test_normalization_is_explicit_auditable_and_idempotent(tmp_path, capsys):
    prefix = tmp_path / "prefix"
    drive = prefix / "drive_c"
    (drive / "Program/Tools").mkdir(parents=True)
    (drive / "PROGRAM/Tools").mkdir(parents=True)
    (drive / "Program/A.txt").write_bytes(b"a")
    (drive / "PROGRAM/B.txt").write_bytes(b"b")
    (drive / "Program/Tools/File").write_bytes(b"same")
    (drive / "PROGRAM/Tools/FILE").write_bytes(b"same")
    assert main(["prefix", "normalize", str(prefix), "--dry-run"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["output"] is None
    assert len(audit_drive(drive).collisions) == 1
    copy = tmp_path / "normalized"
    assert main(["prefix", "normalize", str(prefix), "--output", str(copy)]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert plan["operations"] == receipt["operations"]
    assert (drive / "Program/A.txt").read_bytes() == (copy / "PROGRAM/A.txt").read_bytes()
    assert (drive / "PROGRAM/B.txt").read_bytes() == (copy / "PROGRAM/B.txt").read_bytes()
    assert (copy / "PROGRAM/Tools/FILE").read_bytes() == b"same"
    assert not audit_drive(copy).collisions
    assert all(row["sources"] == [row["destination"]] for row in plan_normalization(copy)["operations"])


def test_normalization_rejects_conflicts_without_creating_output(tmp_path, capsys):
    prefix = tmp_path / "prefix"
    drive = prefix / "drive_c"
    drive.mkdir(parents=True)
    (drive / "Same").write_bytes(b"one")
    (drive / "SAME").write_bytes(b"two")
    (drive / "DIR").mkdir()
    (drive / "Dir").write_bytes(b"file")
    output = tmp_path / "output"
    assert main(["prefix", "normalize", str(prefix), "--output", str(output)]) == 1
    conflicts = json.loads(capsys.readouterr().out)["conflicts"]
    assert {row["reason"] for row in conflicts} == {"file bytes or access modes differ", "file/directory collision or unsafe object"}
    assert not output.exists()
