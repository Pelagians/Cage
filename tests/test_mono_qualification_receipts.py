import json

import pytest

from foundations.mono import qualification_receipts as receipts


def qualified(directory, key):
    for name in receipts.expected_files():
        file = directory / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name)
    (directory / "local-qualification.json").write_text(json.dumps({
        "family": "wine", "constructionSha256": key, "publicWorkloads": "PASS",
    }))
    receipts.write(directory)


def test_unchanged_qualification_is_reused_only_for_the_same_inputs(tmp_path):
    key = "a" * 64
    qualified(tmp_path, key)
    assert receipts.is_current(tmp_path, "wine", key)
    assert not receipts.is_current(tmp_path, "soda", key)
    assert not receipts.is_current(tmp_path, "wine", "b" * 64)


@pytest.mark.parametrize("fault", ["changed", "missing", "partial-index", "symlink"])
def test_modified_or_incomplete_proof_requires_requalification(tmp_path, fault):
    key = "a" * 64
    qualified(tmp_path, key)
    receipt = tmp_path / "jq-run-2/data.bin"
    if fault == "changed":
        receipt.write_bytes(b"wrong output")
    elif fault == "missing":
        receipt.unlink()
    elif fault == "partial-index":
        index = tmp_path / "receipt-files.json"
        reduced = json.loads(index.read_bytes())
        del reduced["jq-run-2/data.bin"]
        index.write_text(json.dumps(reduced))
    else:
        substitute = tmp_path / "substitute"
        receipt.rename(substitute)
        receipt.symlink_to(substitute)
    assert not receipts.is_current(tmp_path, "wine", key)
