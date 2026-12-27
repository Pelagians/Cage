import subprocess
import sys
import time

import pytest

from builder.executor import _run_container_command


def test_engine_exit_is_independent_of_an_inherited_output_pipe():
    script = (
        "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)'])\n"
        "print('before launcher exit', flush=True)\n"
        "raise SystemExit(37)\n"
    )
    start = time.monotonic()
    result = _run_container_command([sys.executable, "-c", script], timeout=3)
    assert time.monotonic() - start < 3
    assert isinstance(result, subprocess.CompletedProcess)
    assert result.args == [sys.executable, "-c", script]
    assert result.returncode == 37
    assert "before launcher exit" in result.stdout
    assert "pipe remained open" in result.stdout


def test_running_engine_times_out_with_partial_evidence():
    script = "import time; print('initializing', flush=True); time.sleep(30)"
    with pytest.raises(subprocess.TimeoutExpired) as error:
        _run_container_command([sys.executable, "-c", script], timeout=1)
    assert "initializing" in error.value.stdout


def test_large_build_log_keeps_complete_output_and_a_bounded_tail(tmp_path, capsys):
    script = "print('first'); print('z' * (1024 * 1024)); print('last')"
    path = tmp_path / "build.log"
    with path.open("w") as log:
        result = _run_container_command([sys.executable, "-c", script], timeout=5, log=log)
    assert result.returncode == 0
    assert len(result.stdout) <= 64 * 1024
    assert result.stdout.endswith("last\n")
    content = path.read_text()
    assert content == "first\n" + "z" * (1024 * 1024) + "\nlast\n"
    assert capsys.readouterr().err == content
