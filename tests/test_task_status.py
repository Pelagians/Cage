import base64
import os
from pathlib import Path
import re
import subprocess
from unittest.mock import patch

import pytest

from runtime.launcher import execute_run_plan
from runtime.task_status import STATUS_MOUNT, read_status


def plan(script="printf 'task output\\n'; exit 37"):
    encoded = base64.b64encode(script.encode()).decode()
    return {"runtime": {"image": "fixture"}, "container": {
        "engine": "docker",
        "argv": ["docker", "run", "-e", f"CAGE_LAUNCH_SCRIPT_B64={encoded}", "fixture"],
        "environment": {"CAGE_LAUNCH_SCRIPT_B64": encoded, "CAGE_EXIT_WHEN_DONE": "true"},
    }}


def test_container_zero_does_not_conceal_task_exit():
    executions = []
    run_native = subprocess.run

    def engine(argv, **kwargs):
        encoded = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("CAGE_LAUNCH_SCRIPT_B64="))
        directory = next(arg.rsplit(":", 1)[0] for arg in argv if arg.endswith(":" + STATUS_MOUNT))
        script = base64.b64decode(encoded).decode().replace(STATUS_MOUNT, directory)
        execution = run_native(["bash", "-c", script], capture_output=True, text=True, check=False)
        assert execution.returncode == 37
        executions.append(Path(directory, "status").read_text())
        return subprocess.CompletedProcess(argv, 0, execution.stdout, execution.stderr)

    launch_plan = plan()
    with patch("runtime.launcher.subprocess.run", side_effect=engine):
        first = execute_run_plan(launch_plan)
        second = execute_run_plan(launch_plan)
    assert first["containerExitCode"] == 0
    assert first["taskExitCode"] == first["exitCode"] == 37
    assert not first["success"]
    assert first["stdout"] == "task output\n"
    assert first["executionId"] != second["executionId"]
    assert executions == [f'{record["executionId"]} 37\n' for record in (first, second)]


def test_missing_status_fails_even_when_engine_passes():
    with patch("runtime.launcher.subprocess.run", return_value=subprocess.CompletedProcess([], 0, "", "")):
        result = execute_run_plan(plan())
    assert result["taskExitCode"] is None
    assert result["exitCode"] == 1
    assert not result["success"]


@pytest.mark.parametrize("data", [b"", b"wrong 0\n", b"a" * 32 + b" 256\n", b"a" * 32 + b" 0\nextra"])
def test_status_rejects_stale_and_malformed_evidence(tmp_path, data):
    (tmp_path / "status").write_bytes(data)
    with pytest.raises(ValueError):
        read_status(tmp_path, "b" * 32)


def test_status_rejects_symlinks_and_fifos(tmp_path):
    target = tmp_path / "status"
    target.symlink_to(tmp_path / "other")
    with pytest.raises(OSError):
        read_status(tmp_path, "a" * 32)
    target.unlink()
    os.mkfifo(target)
    with pytest.raises(ValueError):
        read_status(tmp_path, "a" * 32)


def test_timeout_cancels_owned_container():
    removed = []
    cid = "c" * 64

    def engine(argv, **kwargs):
        if argv[1] == "stop":
            assert argv[-1] == cid
            return subprocess.CompletedProcess(argv, 1)
        if argv[1] == "rm":
            removed.append(argv[-1])
            return subprocess.CompletedProcess(argv, 0)
        path = Path(argv[argv.index("--cidfile") + 1])
        path.write_text(cid)
        raise subprocess.TimeoutExpired(argv, 1, output=b"partial")

    with patch("runtime.launcher.subprocess.run", side_effect=engine):
        result = execute_run_plan(plan(), timeout=1)
    assert removed == [cid]
    assert not result["success"]
    assert result["stdout"] == "partial"
    assert result["cancellation"] == "forced-removal-completed"
    assert re.fullmatch(r"[0-9a-f]{32}", result["executionId"])


def test_timeout_retains_completed_task_status_when_the_session_does_not_stop():
    def engine(argv, **kwargs):
        encoded = next(arg.split("=", 1)[1] for arg in argv if arg.startswith("CAGE_LAUNCH_SCRIPT_B64="))
        execution_id = re.search(r"CAGE_EXECUTION_ID=([a-f0-9]{32})", base64.b64decode(encoded).decode())[1]
        directory = next(arg.rsplit(":", 1)[0] for arg in argv if arg.endswith(":" + STATUS_MOUNT))
        Path(directory, "status").write_text(f"{execution_id} 0\n")
        assert kwargs["timeout"] == 600
        raise subprocess.TimeoutExpired(argv, 600)

    with patch("runtime.launcher.subprocess.run", side_effect=engine):
        result = execute_run_plan(plan())
    assert not result["success"]
    assert result["taskExitCode"] == 0
    assert result["containerExitCode"] is None
