import hashlib
import subprocess

import pytest

from core import windows_receipt


REQUEST = b"CAGE_WINDOWS_SERVICE code=3010 before=-99 after=-99 state=1 restored=1 restart=1\r\n"


@pytest.mark.parametrize("value", [b"", REQUEST + REQUEST, REQUEST.replace(b"3010", b"194"),
                                   REQUEST.replace(b"3010", b"9999999999"), REQUEST.rstrip()])
def test_invalid_helper_receipt_is_refused(tmp_path, value):
    path = tmp_path / "receipt.txt"
    path.write_bytes(value)
    with pytest.raises(ValueError, match="malformed"):
        windows_receipt.read_receipt(path)


@pytest.mark.parametrize("failure", ["stale", "boot-timeout", "missing", "altered", None])
def test_restart_needs_fresh_post_boot_proof_and_never_resumes_failed_prefix(tmp_path, monkeypatch, failure):
    prefix = tmp_path / "prefix"
    (prefix / "drive_c").mkdir(parents=True)
    marker = prefix / "drive_c/restart.txt"
    receipt = tmp_path / "receipt.txt"
    receipt.write_bytes(REQUEST)
    completion = receipt.with_suffix(".restart.json")
    calls = []
    proof = b"runonce"
    expected = hashlib.sha256(proof).hexdigest()
    if failure == "stale":
        marker.write_bytes(proof)

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs["timeout"] <= 70
        if args == ["wineboot", "--restart"]:
            if failure == "boot-timeout":
                raise subprocess.TimeoutExpired(args, 70)
            if failure != "missing":
                marker.write_bytes(b"altered" if failure == "altered" else proof)

    monkeypatch.setattr(subprocess, "run", run)
    if failure is None:
        windows_receipt.complete_restart(receipt, "wine-reboot", marker, expected, wine_prefix=prefix)
        assert windows_receipt.read_completion(completion) == {
            "receiptSha256": hashlib.sha256(REQUEST).hexdigest(), "probeSha256": expected,
        }
        assert calls == [["wineserver", "-w"], ["wineboot", "--restart"], ["wineserver", "-w"]]
    else:
        with pytest.raises((ValueError, subprocess.TimeoutExpired)):
            windows_receipt.complete_restart(receipt, "wine-reboot", marker, expected, wine_prefix=prefix)
        assert not completion.exists()
        if failure == "stale":
            assert calls == [["wineserver", "-w"]]
        else:
            assert calls[-2:] == [["wineserver", "-k"], ["wineserver", "-w"]]


def test_request_only_does_not_reboot(tmp_path, monkeypatch):
    receipt = tmp_path / "receipt.txt"
    receipt.write_bytes(REQUEST)
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kwargs: calls.append(args))
    windows_receipt.complete_restart(receipt, "receipt-only")
    assert calls == [["wineserver", "-w"]]
    assert not receipt.with_suffix(".restart.json").exists()
