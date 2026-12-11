# SPDX-License-Identifier: GPL-3.0-only
"""Validate Windows servicing evidence and perform a prefix-local restart."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess


PATTERN = re.compile(
    rb"CAGE_WINDOWS_SERVICE code=(\d{1,10}) before=(-?\d{1,3}) after=(-?\d{1,3}) "
    rb"state=([01]) restored=([01]) restart=([01])\r?\n"
)


def read_receipt(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Windows servicing receipt is missing")
    with path.open("rb") as stream:
        match = PATTERN.fullmatch(stream.read(513))
    if not match or int(match[1]) > 0xFFFFFFFF or (match[6] == b"1") != (int(match[1]) == 3010):
        raise ValueError("Windows servicing receipt is malformed")
    return {"windowsCode": int(match[1]), "productStateBefore": int(match[2]),
            "productStateAfter": int(match[3]), "expectedState": match[4] == b"1",
            "windowsVersionRestored": match[5] == b"1", "restartRequested": match[6] == b"1"}


def read_completion(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file():
        raise ValueError("Wine restart completion is missing")
    with path.open("rb") as stream:
        value = json.loads(stream.read(513))
    if (not isinstance(value, dict) or set(value) != {"receiptSha256", "probeSha256"}
            or any(not isinstance(item, str) or not re.fullmatch(r"[a-f0-9]{64}", item) for item in value.values())):
        raise ValueError("Wine restart completion is malformed")
    return value


def complete_restart(receipt_path, policy, probe=None, expected_sha256=None, *, wine_prefix=None):
    """Restart only a fresh build prefix and require a newly produced marker."""
    receipt = read_receipt(receipt_path)
    if (not receipt["expectedState"] or not receipt["windowsVersionRestored"]
            or receipt["windowsCode"] not in (0, 3010)
            or (receipt["restartRequested"] and policy == "forbid")):
        raise ValueError("Windows service did not meet its exit, state or restart policy")
    subprocess.run(["wineserver", "-w"], check=True, timeout=45)
    if not receipt["restartRequested"] or policy != "wine-reboot":
        return
    prefix = Path(wine_prefix or os.environ["WINEPREFIX"])
    probe = Path(probe)
    receipt_path = Path(receipt_path)
    completion = receipt_path.with_suffix(".restart.json")
    if (prefix.is_symlink() or not prefix.is_dir() or not probe.is_relative_to(prefix / "drive_c")
            or probe.parent.resolve() != probe.parent or probe.exists() or probe.is_symlink()
            or completion.exists() or completion.is_symlink()):
        raise ValueError("Wine restart requires a fresh, absent prefix-local proof marker")
    receipt_sha256 = hashlib.sha256(receipt_path.read_bytes()).hexdigest()
    try:
        subprocess.run(["wineboot", "--restart"], check=True, timeout=70)
        subprocess.run(["wineserver", "-w"], check=True, timeout=45)
        if probe.is_symlink() or not probe.is_file() or probe.stat().st_size > 64 * 1024:
            raise ValueError("Wine restart did not produce a bounded proof marker")
        found_sha256 = hashlib.sha256(probe.read_bytes()).hexdigest()
        if found_sha256 != expected_sha256:
            raise ValueError("Wine restart proof marker hash mismatch")
        with completion.open("x", encoding="ascii") as output:
            json.dump({"receiptSha256": receipt_sha256, "probeSha256": found_sha256}, output)
    except (OSError, ValueError, subprocess.SubprocessError):
        # This is the disposable builder's server, not a launch prefix. Never
        # retry a partially restarted prefix or leave a completion receipt.
        try:
            subprocess.run(["wineserver", "-k"], check=False, timeout=8)
            subprocess.run(["wineserver", "-w"], check=False, timeout=8)
        except (OSError, subprocess.SubprocessError):
            pass
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("policy", choices=("forbid", "receipt-only", "wine-reboot"))
    parser.add_argument("--probe", type=Path)
    parser.add_argument("--sha256")
    args = parser.parse_args()
    try:
        complete_restart(args.receipt, args.policy, args.probe, args.sha256)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"cage Windows servicing: {exc}\n")
