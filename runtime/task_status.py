"""Per-execution task status for bounded container runs."""
import base64
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess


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


def wrap_script(encoded: str, execution_id: str, *, status_path: str = STATUS_MOUNT + "/status") -> str:
    script = base64.b64decode(encoded, validate=True).decode("utf-8")
    partial = shlex.quote(status_path + ".partial")
    final = shlex.quote(status_path)
    wrapper = "\n".join([
        "set -euo pipefail",
        f"export CAGE_EXECUTION_ID={shlex.quote(execution_id)}",
        f"rc=0; bash -c {shlex.quote(script)} || rc=$?",
        "umask 022",
        f'(set -C; printf "%s %s\\n" "$CAGE_EXECUTION_ID" "$rc" > {partial})',
        f"mv -T -- {partial} {final}",
        'exit "$rc"',
    ])
    return base64.b64encode(wrapper.encode()).decode("ascii")


def read_status(directory: Path, execution_id: str, *, filename: str = "status") -> int:
    record = read_regular(directory / filename, 37)
    match = re.fullmatch(rb"([0-9a-f]{32}) ([0-9]{1,3})\n", record)
    if not match or match[1].decode("ascii") != execution_id or int(match[2]) > 255:
        raise ValueError("invalid or stale task status")
    return int(match[2])


def cancel_container(engine: str, cidfile: Path) -> str:
    """Stop the exact container created by this invocation, with bounded fallback."""
    try:
        container_id = read_regular(cidfile, 65).strip().decode("ascii")
    except (OSError, ValueError):
        return "no-container-id"
    if not re.fullmatch(r"[a-f0-9]{64}", container_id):
        return "invalid-container-id"
    try:
        graceful = subprocess.run([engine, "stop", "--time", "5", container_id],
                                  capture_output=True, timeout=10, check=False)
        if graceful.returncode == 0:
            return "stop-request-completed"
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        forced = subprocess.run([engine, "rm", "--force", container_id],
                                capture_output=True, timeout=15, check=False)
        if forced.returncode == 0:
            return "forced-removal-completed"
    except (OSError, subprocess.TimeoutExpired):
        pass
    return "termination-unconfirmed"
