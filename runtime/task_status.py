"""Per-execution task status for bounded container runs."""
import base64
import os
from pathlib import Path
import re
import shlex
import stat


STATUS_MOUNT = "/mnt/cage-task-status"


def read_regular(path: Path, limit: int) -> bytes:
    """Read bounded evidence without blocking on a FIFO or following a link."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("evidence is not a bounded regular file")
        data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("evidence exceeds its size limit")
        return data


def wrap_script(encoded: str, execution_id: str) -> str:
    script = base64.b64decode(encoded, validate=True).decode("utf-8")
    wrapper = "\n".join([
        "set -euo pipefail",
        f"export CAGE_EXECUTION_ID={shlex.quote(execution_id)}",
        f"rc=0; bash -c {shlex.quote(script)} || rc=$?",
        "umask 077",
        f'printf "%s %s\\n" "$CAGE_EXECUTION_ID" "$rc" > {STATUS_MOUNT}/.status',
        f"mv -T -- {STATUS_MOUNT}/.status {STATUS_MOUNT}/status",
        'exit "$rc"',
    ])
    return base64.b64encode(wrapper.encode()).decode("ascii")


def read_status(directory: Path, execution_id: str) -> int:
    record = read_regular(directory / "status", 37)
    match = re.fullmatch(rb"([0-9a-f]{32}) ([0-9]{1,3})\n", record)
    if not match or match[1].decode("ascii") != execution_id or int(match[2]) > 255:
        raise ValueError("invalid or stale task status")
    return int(match[2])
