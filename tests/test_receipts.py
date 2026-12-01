import hashlib
import os

import pytest

from runtime.receipts import MAX_BYTES, capture, prepare, validate_destination, verify


def test_stale_output_is_removed_and_fresh_bytes_do_not_waive_failure(tmp_path):
    prefix = tmp_path / "prefix"
    receipts = prefix / "drive_c/CageReceipts"
    receipts.mkdir(parents=True)
    stale = receipts / "TOKEN.txt"
    data = b"CAGE proof\r\n"
    stale.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    output = tmp_path / "output"
    output.mkdir()
    path = r"C:\CageReceipts\token.txt"
    run_id = "a" * 32

    prepare(prefix, path)
    assert not stale.exists()
    assert not verify(output, path, digest, run_id, 0)["independentlyVerified"]
    stale.write_bytes(data)
    capture(prefix, path, output, digest, run_id, 37)
    assert verify(output, path, digest, run_id, 37)["independentlyVerified"]
    assert not verify(output, path, digest, run_id, 0)["independentlyVerified"]
    assert not verify(output, path, digest, "b" * 32, 37)["independentlyVerified"]
    (output / "data.bin").write_bytes(b"changed")
    assert not verify(output, path, digest, run_id, 37)["independentlyVerified"]


def test_rejects_linked_fifo_or_oversized_output(tmp_path):
    directory = tmp_path / "drive_c/CageReceipts"
    directory.mkdir(parents=True)
    target = directory / "file.txt"
    path = "C:/CageReceipts/file.txt"
    outside = tmp_path / "original"
    outside.write_bytes(b"original")
    target.symlink_to(outside)
    with pytest.raises(ValueError, match="link"):
        prepare(tmp_path, path)
    assert outside.read_bytes() == b"original"
    target.unlink()
    os.mkfifo(target)
    with pytest.raises(ValueError, match="special"):
        prepare(tmp_path, path)
    target.unlink()
    with target.open("wb") as stream:
        stream.truncate(MAX_BYTES + 1)
    output = tmp_path / "output"
    output.mkdir()
    capture(tmp_path, path, output, "a" * 64, "b" * 32, 0)
    assert not (output / "data.bin").exists()
    assert not verify(output, path, "a" * 64, "b" * 32, 0)["independentlyVerified"]


def test_output_stays_outside_bundle_and_linked_parents(tmp_path):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    link = tmp_path / "linked"
    link.symlink_to(bundle)
    with pytest.raises(ValueError, match="separate"):
        validate_destination(bundle / "receipts", bundle)
    with pytest.raises(ValueError, match="unlinked"):
        validate_destination(link / "receipts", bundle)
