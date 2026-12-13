"""Claim and retire disposable CI state after passing lifecycle proofs."""
from pathlib import Path
import hashlib
import json
import os
import shutil


def claim_proof_state(state):
    """Reserve a fresh state directory before a disposable proof can use it."""
    if os.environ.get('CAGE_TEST_DISCARD_PREFIXES') != '1':
        return None
    state.mkdir(parents=True, mode=0o700)
    info = state.stat()
    return info.st_dev, info.st_ino


def retire_proof_windows(state, claim, evidence):
    """Retire only Windows runtime trees in a stopped, passing CI proof."""
    if claim is None:
        return
    from artifact.storage import StorageError, real_path
    from runtime.desktop_launch import DesktopError, _read_generations, lifecycle_lock

    receipt = evidence / 'result.json'
    with (evidence / 'proof-cleanup.log').open('x') as log:
        def record(**values):
            print(json.dumps(values, sort_keys=True), file=log, flush=True)

        try:
            real_path(state)
            if not state.is_dir():
                raise ValueError('claimed state is missing')
            with lifecycle_lock(state):
                info = state.stat()
                if (info.st_dev, info.st_ino) != claim:
                    raise ValueError('claimed state was replaced')
                saved = receipt.read_bytes()
                result = json.loads(saved)
                generations = _read_generations(state)
                if result.get('status') != 'passed' or not generations or result.get('generations') != generations:
                    raise ValueError('saved passing proof does not match stopped state')
                windows_paths = [real_path(state / entry['prefix'] / 'drive_c/windows')
                                 for entry in generations['generations']]
                if not all(path.is_dir() for path in windows_paths):
                    raise ValueError('a recorded generation has no Windows tree')
                record(status='started', resultSha256=hashlib.sha256(saved).hexdigest(),
                       notice='Disposable test state; removing runtime files makes generations non-runnable')
                for windows in windows_paths:
                    shutil.rmtree(windows)
                    record(removed=str(windows.relative_to(state)))
                record(status='complete', documentsAndStateRecordsRetained=True)
        except (OSError, ValueError, DesktopError, StorageError) as exc:
            record(status='stopped', reason=str(exc))
