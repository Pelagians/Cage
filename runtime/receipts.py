"""Capture bounded output from a disposable Wine prefix."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

if __package__:
    from core.windows_paths import component_key, prefix_target, split_path
    from .task_status import read_regular
else:
    from windows_paths import component_key, prefix_target, split_path
    from task_status import read_regular


RECEIPT_MOUNT = "/mnt/cage-receipt"
MAX_BYTES = 4 * 1024 * 1024


def validate_path(value: str) -> None:
    drive, parts = split_path(value)
    if drive != "C" or len(parts) < 2 or component_key(parts[0]) != "CAGERECEIPTS":
        raise ValueError("receipt must be inside C:/CageReceipts/")


def validate_destination(destination: Path, bundle: Path) -> None:
    if destination.exists() or any(path.is_symlink() for path in (destination, *destination.parents)):
        raise ValueError("receipt output must be a new unlinked directory")
    if destination.is_relative_to(bundle.resolve()):
        raise ValueError("receipt output must be separate from the application bundle")


def prepare(prefix: Path, value: str) -> None:
    validate_path(value)
    target = prefix_target(prefix, value)
    if target.exists() and not target.is_file():
        raise ValueError("receipt path is not a regular file")
    target.unlink(missing_ok=True)
    target.parent.mkdir(parents=True, exist_ok=True)


def capture(prefix: Path, value: str, output: Path, expected: str, execution_id: str, exit_code: int) -> None:
    validate_path(value)
    record = {"path": value, "runId": execution_id, "processExitCode": exit_code, "valid": False}
    try:
        data = read_regular(prefix_target(prefix, value), MAX_BYTES)
        digest = hashlib.sha256(data).hexdigest()
        with (output / "data.bin").open("xb") as stream:
            stream.write(data)
        record.update(bytes=len(data), sha256=digest, valid=digest == expected)
    except (OSError, ValueError) as error:
        record["error"] = str(error)
    with (output / "receipt.json").open("x", encoding="utf-8") as stream:
        json.dump(record, stream, indent=2)


def verify(output: Path, value: str, expected: str, execution_id: str, task_code: int | None) -> dict:
    try:
        record = json.loads(read_regular(output / "receipt.json", 16 * 1024))
        data = read_regular(output / "data.bin", MAX_BYTES)
        digest = hashlib.sha256(data).hexdigest()
        valid = (isinstance(record, dict) and record.get("valid") is True and record.get("path") == value
                 and record.get("runId") == execution_id and record.get("sha256") == digest == expected
                 and type(record.get("bytes")) is int and record["bytes"] == len(data)
                 and type(record.get("processExitCode")) is int and record["processExitCode"] == task_code)
    except (OSError, ValueError):
        valid = False
    return {
        "path": value, "output": str(output), "sha256": expected,
        "independentlyVerified": valid,
    }


def application_streams(output: Path) -> dict[str, str]:
    streams = {}
    for name, key in (("stdout", "applicationStdout"), ("stderr", "applicationStderr")):
        try:
            streams[key] = read_regular(output / f"application.{name}", MAX_BYTES).decode("utf-8", errors="replace")
        except (OSError, ValueError):
            continue
    return streams


def _main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("prepare", "capture"))
    parser.add_argument("path")
    parser.add_argument("--sha256")
    parser.add_argument("--exit-code", type=int)
    args = parser.parse_args()
    prefix = Path(os.environ["WINEPREFIX"])
    if args.operation == "prepare":
        prepare(prefix, args.path)
    else:
        execution_id = os.environ["CAGE_EXECUTION_ID"]
        if not re.fullmatch(r"[0-9a-f]{64}", args.sha256 or "") or not re.fullmatch(r"[0-9a-f]{32}", execution_id):
            parser.error("invalid receipt identity")
        capture(prefix, args.path, Path(RECEIPT_MOUNT), args.sha256, execution_id, args.exit_code)


if __name__ == "__main__":
    _main()
