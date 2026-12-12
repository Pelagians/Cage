"""CI cleanup must never retire state without a matching successful proof."""
import json

from scripts.application_workflows import claim_proof_state, retire_proof_windows


def test_proof_cleanup_requires_passing_saved_state_and_keeps_documents(tmp_path, monkeypatch):
    monkeypatch.setenv("CAGE_TEST_DISCARD_PREFIXES", "1")
    state = tmp_path / "state"
    claim = claim_proof_state(state)
    generation = state / "prefix"
    windows = generation / "drive_c/windows"
    windows.mkdir(parents=True)
    (windows / "runtime.dll").write_bytes(b"runtime fixture")
    document = generation / "drive_c/users/document.txt"
    document.parent.mkdir()
    document.write_text("preserved")
    identity = {"seed": "fixture"}
    (generation / ".cage-state.json").write_text(json.dumps(identity))
    generations = {"schemaVersion": "cage.desktop-generations/v1", "active": "prefix",
                   "generations": [{"prefix": "prefix", "identity": identity}]}
    state_record = state / "state.json"
    state_record.write_text(json.dumps(generations))

    for status in ("failed", "passed"):
        evidence = tmp_path / status
        evidence.mkdir()
        result = evidence / "result.json"
        result.write_text(json.dumps({"status": status, "generations": generations}))
        retire_proof_windows(state, claim, evidence)
        assert windows.exists() == (status == "failed")
        assert result.exists() and state_record.exists()
        assert document.read_text() == "preserved"
