"""Opt-in isolation for tests of the qualification runner itself."""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path / 'data'))
    monkeypatch.setenv('CAGE_TEST_SCRATCH', str(tmp_path))
    for name in ('CAGE_TEST_KEEP', 'CAGE_TEST_WORK', 'CAGE_TEST_EVIDENCE'):
        monkeypatch.delenv(name, raising=False)
    yield tmp_path / 'proof'
    assert not list(tmp_path.glob('.cage-proof-*')), 'unretired qualification workspace'


@pytest.fixture
def failed_proof(evidence):
    """Run a real CLI against private inputs and require a recorded, clean failure."""
    root = Path(__file__).resolve().parents[1]

    def run(script, *args, **env):
        result = subprocess.run([sys.executable, root / 'scripts' / script, *args],
                                env=dict(os.environ, PYTHONPATH=str(root), CAGE_TEST_EVIDENCE=str(evidence),
                                         PYTHONDONTWRITEBYTECODE='1', **env), capture_output=True, timeout=30)
        assert result.returncode and b'Traceback' in result.stderr, result
        assert '"residualBytes": 0' in (evidence / 'qualification.log').read_text()
        return result.stderr
    return run


@pytest.fixture
def locked():
    """Hold a real launch or runtime lease until the parent closes stdin."""
    code = """import fcntl, sys
with open(sys.argv[1], 'a+') as lock:
    if sys.argv[2] == 'shared':
        fcntl.lockf(lock, fcntl.LOCK_SH)
    else:
        fcntl.flock(lock, fcntl.LOCK_EX)
    print('locked', flush=True)
    sys.stdin.read()
"""

    @contextmanager
    def hold(path, *, shared=False, ofd=False):
        command = [sys.executable, '-c', code, path, 'shared' if shared else 'exclusive']
        if ofd:
            if '--fcntl' not in subprocess.check_output(['flock', '--help'], text=True):
                pytest.skip('util-linux flock lacks OFD support')
            command = ['flock', '--fcntl', '--shared', path, 'sh', '-c', 'echo locked; cat']
        with subprocess.Popen(command,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            assert process.stdout.readline() == b'locked\n'
            yield process

    return hold
