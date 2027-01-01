import importlib.util
import json
from pathlib import Path
import subprocess

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / 'scripts/qualify-managed-mono.py'
SPEC = importlib.util.spec_from_file_location('qualify_managed_mono', SCRIPT)
HARNESS = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(HARNESS)


def test_private_inputs_refuse_public_ci_and_pull_requests(tmp_path):
    event = tmp_path / 'event.json'
    env = {'GITHUB_ACTIONS': 'true', 'GITHUB_REF_PROTECTED': 'true',
           'GITHUB_EVENT_NAME': 'workflow_dispatch', 'GITHUB_EVENT_PATH': str(event)}
    event.write_text(json.dumps({'repository': {'private': False}}))
    with pytest.raises(ValueError, match='private CI logs'):
        HARNESS.ci_admission(True, env)
    event.write_text(json.dumps({'repository': {'private': True}}))
    with pytest.raises(ValueError, match='protected manual'):
        HARNESS.ci_admission(True, {**env, 'GITHUB_EVENT_NAME': 'pull_request_target'})
    with pytest.raises(ValueError, match='protected manual'):
        HARNESS.ci_admission(False, env)
    HARNESS.ci_admission(True, env)


def test_preinstalled_engine_cannot_be_used_by_native_trial():
    with pytest.raises(ValueError, match='container engine was invoked'):
        with HARNESS.native_only():
            assert subprocess.run(['podman', '--version'], check=False).returncode == 126


def test_engine_attempt_does_not_mask_failed_workload(tmp_path):
    with pytest.raises(AssertionError, match='workload') as failure:
        with HARNESS.native_only(tmp_path):
            assert subprocess.run(['docker', '--version'], check=False).returncode == 126
            raise AssertionError('workload')
    assert 'engine was invoked' in failure.value.__notes__[0]
    assert not list(tmp_path.iterdir())


def test_signed_trial_retires_partial_cache_on_failed_verification(tmp_path, evidence, failed_proof):
    original = tmp_path / 'release.json'
    original.write_text('incomplete release')
    failed_proof('qualify-native-v2-lifecycle.py', original, original, '--format', 'appimage',
                 '--key', tmp_path / 'missing.pem', '--work', evidence, '--settings', 'unused', '--document', 'unused')
    assert original.read_text() == 'incomplete release'
    assert 'fetch_release' in (evidence / 'qualification.log').read_text()
    assert not (evidence / 'cache').exists()
