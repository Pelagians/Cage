"""Real subprocess and filesystem boundaries for disposable qualification."""
from contextlib import nullcontext
import errno
import fcntl
import hashlib
import json
import os
import tempfile
from pathlib import Path
import signal
import subprocess
import sys
from select import POLLHUP, poll, select
from unittest.mock import Mock, patch

import pytest

from artifact.storage import StorageError, build_lock
from scripts import qualification as proof
from tests.test_storage import register_export

SCRIPT = Path(proof.__file__)
pytestmark = pytest.mark.usefixtures('evidence')


@pytest.fixture
def stage(evidence):
    with proof.qualification(evidence) as work:
        folder = work / 'stage'
        folder.mkdir()
        yield folder


def claim(evidence):
    return json.loads((evidence / 'qualification.log').read_text().splitlines()[0])


def retire(evidence, work):
    assert work.is_dir()
    proof.recover(evidence)
    assert not work.parent.exists()


def test_success_releases_stages_preserving_inputs_and_results(tmp_path, evidence):
    shared = tmp_path / 'store'
    shared.mkdir()
    archive = shared / 'input'
    archive.write_bytes(b'original')
    with proof.qualification(evidence, 'result.json') as work:
        (work / 'store').symlink_to(shared, target_is_directory=True)
        (work / 'launch.lock').symlink_to(archive)
        stage = work / 'stage'
        stage.mkdir()
        (stage / 'runtime').hardlink_to(archive)
        (stage / '.git').symlink_to(shared)
        subprocess.run([sys.executable, SCRIPT.with_name('test-storage.py'), '--retire-stage', stage], check=True)
        assert not stage.exists()
        (evidence / 'result.json').write_text('{"status":"passed"}')
    assert archive.read_bytes() == b'original'
    assert not work.parent.exists()
    assert json.loads((evidence / 'result.json').read_text())['status'] == 'passed'
    assert '"residualBytes": 0' in (evidence / 'qualification.log').read_text()
    proof.recover(evidence)  # Already retired.


def test_borrowed_workspace_and_preexisting_evidence(tmp_path, evidence):
    existing = tmp_path / 'existing'
    existing.mkdir()
    marker = existing / 'user.ini'
    marker.write_text('user')
    with pytest.raises(FileExistsError), proof.qualification(evidence, workspace=existing):
        pytest.fail()
    with pytest.raises(ValueError), proof.qualification(existing, 'user.ini'):
        pytest.fail()
    with pytest.raises(ValueError), proof.qualification(tmp_path / 'bad', '../outside'):
        pytest.fail()
    assert marker.read_text() == 'user'


def test_prune_export_preserves_original_sidecar_and_releases_only_staging(evidence):
    with proof.qualification(evidence, 'cleanup.json', 'export.AppImage.json') as work:
        context, package, bundle = register_export(work)
        receipt = dict(sha256=hashlib.sha256(package.read_bytes()).hexdigest(), revision='original')
        original = json.dumps(receipt, indent=2).encode() + b'\n'
        (work / 'export.AppImage.json').write_bytes(original)
        subprocess.run([sys.executable, SCRIPT.with_name('test-storage.py'), context, evidence / 'cleanup.json'], check=True)
        assert not (context / 'AppDir').exists()
        assert (context / 'export-plan.json').is_file()
        assert package.read_bytes() == b'complete installable package' and bundle.is_dir()
    assert not work.exists()
    assert (evidence / 'export.AppImage.json').read_bytes() == original
    assert json.loads((evidence / 'cleanup.json').read_text())['artifact']['sha256'] == receipt['sha256']


def test_prune_refusal_in_subprocess_protects_changed_staging_from_outer_teardown(evidence):
    with pytest.raises(subprocess.CalledProcessError) as error, proof.qualification(evidence) as work:
        context, package, _ = register_export(work)
        unique = context / 'AppDir' / 'unknown'
        unique.write_bytes(b'changes')
        subprocess.run([sys.executable, SCRIPT.with_name('test-storage.py'), context], check=True, stderr=subprocess.PIPE)
    assert b'staging changed' in error.value.stderr
    assert unique.read_bytes() == b'changes' and package.is_file()
    unique.rename(evidence / 'saved')
    retire(evidence, work)


@pytest.mark.parametrize('nested', [False, True])
def test_producer_lock_blocks_stage_retirement_without_proc_visibility(stage, monkeypatch, nested):
    context = stage / 'build' if nested else stage
    context.mkdir(exist_ok=True)
    monkeypatch.setattr(proof, '_idle', lambda path: None)
    with build_lock(context), pytest.raises(StorageError, match='busy'):
        proof.retire_stage(stage)
    assert context.is_dir()
    proof.retire_stage(stage)
    assert not stage.exists()


def test_retained_consumer_preserves_producer_even_if_parent_handles_error(tmp_path):
    outer, inner = tmp_path / 'producer', tmp_path / 'consumer'
    with proof.qualification(outer) as producer:
        assert Path(tempfile.gettempdir()) == producer
        package = producer / 'rollback'
        package.write_bytes(b'rollback')
        with pytest.raises(proof.EvidenceError), proof.qualification(inner, 'missing') as consumer:
            assert Path(tempfile.gettempdir()) == consumer
            assert Path(os.environ['CAGE_REVISION_DIR']) == consumer / 'revisions'
            (consumer / 'package').symlink_to(package)
        assert Path(tempfile.gettempdir()) == producer
        assert Path(os.environ['CAGE_TEST_EVIDENCE']) == outer
    assert (consumer / 'package').read_bytes() == b'rollback'
    proof.recover(inner)
    proof.recover(outer)
    assert not consumer.exists() and not producer.exists()


@pytest.mark.parametrize('exception', [AssertionError('migration'), KeyboardInterrupt(), RuntimeError('installer')])
def test_interrupted_or_failed_proof_captures_trace_and_releases(evidence, exception):
    with pytest.raises(type(exception)), proof.qualification(evidence, 'result.json') as work:
        (work / 'partial.tar').write_bytes(b'partial')
        (evidence / 'failure.log').write_bytes(b'original trace')
        raise exception
    assert not work.exists()
    assert (evidence / 'failure.log').read_bytes() == b'original trace'
    assert type(exception).__name__ in (evidence / 'qualification.log').read_text()


@pytest.mark.parametrize('invalid', [None, '', '{', '{}', 'null', '{"status":"failed"}', '{"status":"running"}'])
def test_missing_or_invalid_required_evidence_retains_state(evidence, invalid):
    with pytest.raises((proof.EvidenceError, ValueError)), proof.qualification(evidence, 'result.json') as work:
        (work / 'unique').touch()
        if invalid is not None:
            (evidence / 'result.json').write_text(invalid)
    assert (work / 'unique').exists()
    (work / 'unique').rename(evidence / 'saved')
    retire(evidence, work)


def test_reserve_and_metadata_budgets_precede_allocation(tmp_path, monkeypatch):
    totals = dict(metadataHeadroom=16, globalReserveBytes=8, globalReserveUsed=0)
    monkeypatch.setattr(proof, '_btrfs', lambda path: totals)
    for reserve, metadata, used, reason in ((2**62, 0, 0, 'reserved'), (12, 17, 0, 'metadata pressure'),
                                             (12, 16, 1, 'globalReserveUsed')):
        monkeypatch.setenv('CAGE_TEST_RESERVE_BYTES', str(reserve))
        monkeypatch.setenv('CAGE_TEST_METADATA_BYTES', str(metadata))
        totals['globalReserveUsed'] = used
        with pytest.raises(OSError, match=reason), proof.qualification(tmp_path / reason):
            pytest.fail()
        assert not list(tmp_path.glob('.cage-proof-*'))
    totals['globalReserveUsed'] = 0
    with proof.qualification(tmp_path / 'ok', minimum_bytes=10):
        budget = claim(tmp_path / 'ok')
        assert budget['requiredBytes'] == 10 and budget['reservedBytes'] == 12
        assert budget['metadataHeadroom'] == budget['requiredMetadataBytes'] == 16


@pytest.mark.parametrize('case', [
    'active', 'spent', 'damaged', 'missing', 'both-missing', 'retired-active', 'malformed',
    'missing-editor', 'malformed-editor', 'stale-editor', 'wrong-parent', 'interrupted', 'missing-transaction',
])
def test_shared_generation_receipt_is_not_a_build_export(evidence, case):
    damaged = case not in ('active', 'spent')
    from runtime.desktop_launch import digest_json
    from runtime.shared_flatpak.retirement import record_runner_files, trial_receipt

    with pytest.raises((StorageError, FileNotFoundError, ValueError)) if damaged else nullcontext():
        with proof.qualification(evidence) as work:
            identity = dict(seedDigest=digest_json([]), runtimeDigest='runtime')
            recovered = None
            for digit in '12':
                name = 'generations/' + digit * 32
                prefix = work / name
                prefix.mkdir(parents=True)
                entry = dict(prefix=name, identity=identity)
                proof.save_receipt(prefix / '.cage-state.json', identity)
                record_runner_files(prefix, entry, [], recovered, [])
                marker = prefix / '.cage-storage.json'
                if case == 'both-missing' or (case == 'missing' and digit == '2'):
                    marker.unlink()
                if case == 'malformed':
                    marker.write_text('{')
                if (case, digit) in (('spent', '1'), ('retired-active', '2')):
                    record = json.loads(marker.read_text())
                    del record['files']
                    marker.write_text(json.dumps(record))
                if case == 'damaged':
                    entry['storageDigest'] = '0' * 64
                recovered = entry
            initial = dict(prefix='prefix', identity=identity)
            proof.save_receipt(work / 'state.json', dict(active=name, previous='prefix',
                                                         generations=[initial, dict(entry, action='update')]))
            tx = dict(active=name, status='committed')
            receipt = trial_receipt(entry, 'prefix')
            if case == 'interrupted':
                candidate = dict(prefix='generations/' + '3' * 32, identity=identity)
                trial = work / candidate['prefix']
                trial.mkdir()
                proof.save_receipt(trial / '.cage-state.json', identity)
                record_runner_files(trial, candidate, [], None, [])
                receipt = trial_receipt(candidate, name)
                tx = dict(status='trial', action='update', previous=name, candidate=candidate['prefix'])
            if case == 'stale-editor':
                receipt['candidate'] = 'prefix'
            if case == 'wrong-parent':
                receipt['previous'] = name
            if case != 'missing-transaction':
                proof.save_receipt(work / 'transaction.json', tx)
            editor = work / 'editor-trial.json'
            if case == 'malformed-editor':
                editor.write_text('{')
            elif case != 'missing-editor':
                proof.save_receipt(editor, receipt)
    if damaged:
        assert prefix.is_dir()
        retire(evidence, work)
    assert not work.exists()


def test_interruption_before_prune_keeps_unverified_export_for_review(evidence):
    with pytest.raises(KeyboardInterrupt) as interrupted, proof.qualification(evidence) as work:
        context, package, _ = register_export(work)
        raise KeyboardInterrupt()
    assert package.exists() and (context / 'AppDir').exists()
    assert 'unverified export' in interrupted.value.__notes__[0]
    retire(evidence, work)


def test_prune_cannot_put_only_proof_inside_work(evidence):
    with pytest.raises(ValueError, match='must survive'), proof.qualification(evidence) as work:
        context, _, _ = register_export(work)
        proof.prune_export(context, work / 'receipt.json')
    assert (context / 'AppDir').exists()
    proof.recover(evidence)


def test_no_space_before_and_during_work(tmp_path):
    with pytest.raises(OSError) as error, proof.qualification(tmp_path / 'low', minimum_bytes=2**62):
        pytest.fail()
    assert error.value.errno == errno.ENOSPC
    assert not list(tmp_path.glob('.cage-proof-*'))
    evidence = tmp_path / 'full'
    with pytest.raises(OSError), proof.qualification(evidence) as work:
        raise OSError(errno.ENOSPC, 'no metadata')
    retire(evidence, work)


@pytest.mark.parametrize('target,error', [
    ('shutil.rmtree', PermissionError('retirement failed')),
    ('_record', OSError(errno.ENOSPC, 'full')),
])
def test_teardown_error_preserves_primary_failure_and_permits_retry(evidence, monkeypatch, target, error):
    with monkeypatch.context() as fault:
        with pytest.raises(AssertionError, match='original') as caught, proof.qualification(evidence) as work:
            fault.setattr('scripts.qualification.' + target, Mock(side_effect=error))
            raise AssertionError('original')
    assert str(error) in str(caught.value.__notes__)
    if target == 'shutil.rmtree':
        assert str(error) in (evidence / 'qualification.log').read_text()
    retire(evidence, work)


def test_ownership_and_signal_safe_concurrent_recovery(tmp_path, monkeypatch):
    first, second = tmp_path / 'first', tmp_path / 'second'
    monkeypatch.setenv('CAGE_TEST_KEEP', '1')
    with proof.qualification(first) as one:
        with pytest.raises(BlockingIOError):
            proof.recover(first)
        with pytest.raises(FileExistsError), proof.qualification(first):
            pytest.fail()
        monkeypatch.delenv('CAGE_TEST_KEEP')
        with proof.qualification(second) as two:
            assert one != two
        assert not two.exists() and one.is_dir()
    assert one.is_dir()
    saved = one.rename(one.with_name('original'))
    for target in (tmp_path, tmp_path / 'missing'):
        one.symlink_to(target)
        with pytest.raises(StorageError, match='linked storage'):
            proof.recover(first)
        assert (one.parent / '.owner').is_file()
        one.unlink()
    one.mkdir()
    with pytest.raises(RuntimeError, match='changed'):
        proof.recover(first)
    one.rmdir()
    saved.rename(one)
    proof.recover(first)
    assert not one.exists()


@pytest.mark.parametrize('early_prune', [False, True])
def test_mounted_subtrees_and_locked_launch_refuse_retirement(evidence, early_prune, monkeypatch):
    read = Path.read_text
    with monkeypatch.context() as fault:
        with pytest.raises(RuntimeError, match='mounted'), proof.qualification(evidence) as work:
            target = work / 'nested mount'
            stage = target / 'borrowed'
            stage.mkdir(parents=True)
            name = str(target).replace(' ', r'\040')
            mount = f'41 32 0:1 / {name} rw - tmpfs none rw\n'
            fault.setattr(Path, 'read_text', lambda path, *a, **kw:
                          mount if path == Path('/proc/self/mountinfo') else read(path, *a, **kw))
            if early_prune:
                proof.prune_export(stage)
            with pytest.raises(RuntimeError, match='mounted'):
                proof.retire_stage(stage)
            assert stage.exists()
    with (target / 'launch.lock').open('w') as lock:
        with pytest.raises(RuntimeError, match='busy workspace'):
            proof.recover(evidence)
        fcntl.flock(lock, fcntl.LOCK_EX)
        with patch.object(proof, '_idle'), pytest.raises(BlockingIOError):
            proof.recover(evidence)
    retire(evidence, work)


def test_git_worktree_requires_git_removal(tmp_path, evidence):
    source = tmp_path / 'source'
    subprocess.run(['git', 'init', '-q', source], check=True)
    git = ['git', '-C', source, '-c', 'user.name=Fixture', '-c', 'user.email=test@example.org']
    subprocess.run([*git, 'commit', '--allow-empty', '-qm', 'empty'], check=True)
    with pytest.raises(RuntimeError, match='Git worktree'), proof.qualification(evidence) as work:
        tree = work / 'checkout'
        subprocess.run([*git, 'worktree', 'add', '--detach', tree], check=True)
    assert (tree / '.git').exists()
    subprocess.run([*git, 'worktree', 'remove', tree], check=True)
    proof.recover(evidence)
    assert (source / '.git').is_dir()


@pytest.mark.parametrize('sig', [signal.SIGTERM, signal.SIGKILL])
def test_signal_to_supervisor_and_abandoned_child(evidence, sig):
    # Readiness travels through the actual command log. The inherited stdin
    # pipe holds the orphan alive until recovery has proved the lock works.
    with subprocess.Popen([sys.executable, SCRIPT, '--evidence', evidence, '--',
                           'bash', '-c', 'echo ready; read -t 15 release'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        assert select([child.stdout], [], [], 8)[0] and child.stdout.readline() == b'ready\n'
        root = Path(claim(evidence)['root'])
        child.send_signal(sig)
        assert child.wait(timeout=15) == (143 if sig == signal.SIGTERM else -9)
        if sig == signal.SIGKILL:
            with pytest.raises(BlockingIOError):
                proof.recover(evidence)
            assert root.is_dir()
    if sig == signal.SIGKILL:
        with (evidence / 'command.log').open() as log:
            fcntl.flock(log, fcntl.LOCK_SH)  # wait for the worker to release its lease
        proof.recover(evidence)
    assert not root.exists()


def test_retirement_waits_for_inherited_command_log(evidence):
    # A short-lived grandchild still owns the output after its launcher exits.
    subprocess.run([sys.executable, SCRIPT, '--evidence', evidence, '--',
                    'bash', '-c', 'sleep 1 &'], check=True, timeout=15)
    assert not Path(claim(evidence)['root']).exists()


def test_replaced_owner_cannot_authorize_stage_removal(stage, evidence):
    owner = stage.parent.parent / '.owner'
    log = evidence / 'qualification.log'
    original = owner.read_bytes()
    owner.write_text(json.dumps(dict(claim(evidence), token='replacement')))
    with pytest.raises(RuntimeError, match='changed'):
        proof.retire_stage(stage)
    owner.write_bytes(original)
    saved = log.rename(log.with_suffix('.original'))
    log.write_bytes(saved.read_bytes())
    with pytest.raises(RuntimeError, match='changed'):
        proof.retire_stage(stage)
    assert stage.exists()
    saved.replace(log)


def test_cannot_retire_another_invocations_stage_or_bury_evidence(tmp_path, stage):
    with pytest.raises(ValueError), proof.qualification(stage / 'evidence'):
        pytest.fail()
    with proof.qualification(tmp_path / 'inner'), pytest.raises(ValueError):
        proof.retire_stage(stage)
    assert stage.is_dir()
    proof.retire_stage(stage)


def test_partial_initialization_and_linked_evidence(tmp_path, evidence):
    original = tmp_path / 'input'
    original.write_bytes(b'unique')
    with patch.object(proof, '_record', side_effect=OSError(errno.ENOSPC, 'owner write')):
        with pytest.raises(OSError), proof.qualification(tmp_path / 'init'):
            pytest.fail()
        assert not list(tmp_path.glob('.cage-proof-*'))
    with pytest.raises(StorageError), proof.qualification(evidence, 'receipt') as work:
        (evidence / 'receipt').symlink_to(original)
    retire(evidence, work)
    assert original.read_bytes() == b'unique'


def test_inner_evidence_blocks_removal_even_after_its_own_teardown(tmp_path, evidence):
    with pytest.raises(RuntimeError, match='nested evidence'), proof.qualification(evidence) as work:
        with proof.qualification(tmp_path / 'other'):
            with proof.qualification(work / 'misplaced'):
                pass
    misplaced = work / 'misplaced'
    assert (misplaced / 'qualification.log').is_file()
    misplaced.rename(tmp_path / 'saved')
    retire(evidence, work)


@pytest.mark.parametrize('lease', ['flock', 'posix', 'ofd'])
def test_shared_runtime_reference_lock_blocks_retirement(evidence, monkeypatch, locked, lease):
    monkeypatch.setenv('CAGE_TEST_KEEP', '1')
    with proof.qualification(evidence) as work:
        reference = work / '.ref'
        reference.touch()
        alias = work / 'consumer'
        alias.hardlink_to(reference)
    with locked(alias, shared=lease != 'flock', ofd=lease == 'ofd'):
        # Exercise the independent lock guard even with no /proc visibility.
        with patch.object(proof, '_idle'), pytest.raises(BlockingIOError):
            proof.recover(evidence)
        assert reference.exists()
    proof.recover(evidence)


def test_no_space_creating_work_does_not_leave_an_unmarked_root(tmp_path, evidence):
    root = tmp_path / 'private'
    mkdir = Path.mkdir

    def create(path, *args, **kwargs):
        if path == root / 'work':
            raise OSError(errno.ENOSPC, 'work directory')
        mkdir(path, *args, **kwargs)

    with patch.object(Path, 'mkdir', create), pytest.raises(OSError), proof.qualification(evidence, workspace=root):
        pytest.fail()
    assert not root.exists()


def test_explicit_failure_marker_keeps_partial_stage(evidence):
    with pytest.raises(AssertionError), proof.qualification(evidence) as work:
        stage = work / 'transaction'
        stage.mkdir()
        (work / '.retain').touch()
        proof.retire_stage(stage)
        raise AssertionError('needs investigation')
    assert stage.exists()
    retire(evidence, work)


def test_secondary_cleanup_failure_keeps_trace_and_state(evidence):
    with pytest.raises(AssertionError, match='original'), proof.qualification(evidence) as work:
        try:
            raise AssertionError('original')
        finally:
            with proof.cleanup('stop worker'):
                raise OSError('still running')
    assert 'Could not stop worker: still running' in (evidence / 'qualification.log').read_text()
    retire(evidence, work)


def test_stop_process_reaps_child_and_preserves_launcher_failure():
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
    with pytest.raises(AssertionError, match='original'):
        try:
            raise AssertionError('original')
        finally:
            proof.stop_process(child)
    assert child.poll() is not None
    proof.stop_process(child)


@pytest.mark.parametrize('change', [dict(status='incomplete'), dict(schemaVersion='unknown'),
                                    dict(context='/elsewhere'), dict(filesDigest='mixed'), dict(removed=[])])
def test_ambiguous_or_incomplete_marker_blocks_retirement(evidence, change):
    with pytest.raises(RuntimeError, match='retained'), proof.qualification(evidence) as work:
        context, _, _ = register_export(work)
        proof.prune_export(context)
        marker = context / '.cage-storage.json'
        marker.write_text(json.dumps(dict(json.loads(marker.read_text()), **change)))
    retire(evidence, work)


@pytest.mark.parametrize('status', [0, 23, None])
def test_worker_without_log_lease_can_still_read_workspace(evidence, status):
    # The launcher exits without waiting. Its worker inherits only the test's
    # stdin pipe, closes the command lease and opens the input only on demand.
    worker = """
import os, sys
from pathlib import Path
evidence = Path(os.environ['CAGE_TEST_EVIDENCE'])
source = Path(os.environ['CAGE_TEST_WORK']) / 'input'
sys.stdin.read(1)
(evidence / 'read').write_text(source.read_text() if source.exists() else 'missing')
"""
    launcher = """
import os, subprocess, sys
from pathlib import Path
(Path(os.environ['CAGE_TEST_WORK']) / 'input').write_text('original')
worker = subprocess.Popen([sys.executable, '-c', sys.argv[1]], stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, close_fds=True)
print(worker.pid)
sys.exit(int(sys.argv[2]))
"""
    with subprocess.Popen([sys.executable, SCRIPT, '--evidence', evidence, '--', sys.executable,
                           '-c', launcher, worker, str(status or 0)], stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE) as owner:
        assert select([owner.stdout], [], [], 8)[0]
        work = Path(claim(evidence)['root']) / 'work'
        with os.fdopen(os.pidfd_open(int(owner.stdout.readline())), 'rb') as child:
            try:
                assert work.exists()
                with pytest.raises(subprocess.TimeoutExpired):
                    owner.wait(timeout=1)
                if status is None:
                    owner.kill()
                    assert owner.wait(timeout=5) == -9
                    with pytest.raises(BlockingIOError):
                        proof.recover(evidence)
                assert work.is_dir()
            finally:
                owner.stdin.close()
                # POLLIN also fires for a zombie. The group can still be
                # present until the orphan's reaper collects it.
                reaped = poll()
                reaped.register(child, POLLHUP)
                assert reaped.poll(5000)
        assert (evidence / 'read').read_text() == 'original'
        if status is None:
            retire(evidence, work)
        else:
            assert owner.wait(timeout=12) == status
        assert not work.exists()


@pytest.mark.skipif(os.getuid() == 0, reason='root bypasses mode bits')
def test_read_only_reference_blocks_automatic_and_explicit_retirement(evidence, tmp_path):
    with pytest.raises(PermissionError, match='exclusive'), proof.qualification(evidence) as work:
        reference = work / '.ref'
        reference.touch()
        reference.chmod(0o444)  # Only this test fixture, independent of umask.
    with pytest.raises(PermissionError, match='exclusive'):
        proof.recover(evidence)
    assert reference.stat().st_mode & 0o777 == 0o444
    reference.rename(tmp_path / 'saved')
    retire(evidence, work)


@pytest.mark.parametrize('detached,failed', [(False, True), (True, True), (False, False)])
def test_final_observations_wait_for_last_writer(evidence, monkeypatch, detached, failed):
    # Release the writer only when the supervisor starts its drain. Exercise
    # the group alone, then a detached child with just the inherited log.
    worker = """
from pathlib import Path
import os, time
proof = Path(os.environ['CAGE_TEST_EVIDENCE'])
work = Path(os.environ['CAGE_TEST_WORK'])
for i in range(500):
    if (proof / 'release').exists():
        break
    time.sleep(.01)
(work / 'diagnostic').write_text('late failure')
(work / '.retain').touch()
(proof / 'result.json').write_text('{"status":"failed"}')
"""
    if not failed:
        worker = worker.replace('{"status":"failed"}', '{"status":"passed"}')
    launcher = """
import subprocess, sys
options = dict(start_new_session=True) if int(sys.argv[1]) else dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
subprocess.Popen([sys.executable, '-c', sys.argv[2]], **options)
"""
    with pytest.raises(proof.EvidenceError, match='incomplete proof') if failed else nullcontext():
        with proof.qualification(evidence, 'command-group.json', 'result.json') as work:
            proof.save_receipt(evidence / 'result.json', dict(status='passed'))
            proof._run([sys.executable, '-c', launcher, str(int(detached)), worker], evidence)
            sleep = proof.time.sleep

            def release(seconds):
                (evidence / 'release').touch()
                sleep(seconds)

            monkeypatch.setattr(proof.time, 'sleep', release)
    assert (work / 'diagnostic').read_text() == 'late failure'
    log = (evidence / 'qualification.log').read_text()
    assert ('"status": "complete"' in log) == (not failed)
    assert ('freeBeforeCleanup' in log) == (not failed)
    retire(evidence, work)


@pytest.mark.parametrize('stage', ['complete', 'partial', 'cleaned', 'malformed'])
def test_missing_export_authority_retains_locked_context(evidence, stage):
    with pytest.raises((RuntimeError, ValueError)), proof.qualification(evidence) as work:
        context, package, _ = register_export(work)
        if stage == 'partial':
            (context / 'AppDir/usr/share/program').unlink()
        if stage == 'cleaned':
            proof.prune_export(context)
        marker = context / proof.MARKER
        if stage == 'malformed':
            marker.write_text('{')
        else:
            marker.unlink()
    assert context.is_dir() and package.is_file()
    retire(evidence, work)


def test_cache_and_ordinary_input_names_are_not_export_claims(evidence):
    with proof.qualification(evidence) as work:
        with build_lock(work / 'cache'):
            (work / 'cache').mkdir()
        (work / 'app').mkdir()
        (work / 'Containerfile').touch()
        (work / 'state.json').write_text('unrelated fixture')
    assert not work.exists()


def test_killed_consumer_pins_producer_across_other_successes(tmp_path, evidence):
    child = tmp_path / 'killed'
    with proof.qualification(evidence) as producer:
        stage = producer / 'stage'
        stage.mkdir()
        package = stage / 'package'
        package.write_text('rollback')
        code = """
from scripts.qualification import qualification
from pathlib import Path
import os, signal, sys
with qualification(Path(sys.argv[1])) as work:
    (work / 'borrowed').symlink_to(sys.argv[2])
    os.kill(os.getpid(), signal.SIGKILL)
"""
        result = subprocess.run([sys.executable, '-c', code, child, package], timeout=10)
        assert result.returncode == -signal.SIGKILL
        with proof.qualification(tmp_path / 'success') as other:
            assert package.is_file()
        assert not other.exists()
        proof.retire_stage(stage)
    borrowed = Path(claim(child)['root']) / 'work/borrowed'
    assert borrowed.read_text() == 'rollback'
    with pytest.raises(RuntimeError, match='consumer'):
        proof.recover(evidence)
    proof.recover(child)
    retire(evidence, producer)


@pytest.mark.parametrize('name', ['.ref', 'launch.lock'])
def test_hardlinked_runtime_lock_retires_once_per_inode(evidence, name):
    with proof.qualification(evidence) as work:
        first = work / name
        first.touch()
        for folder in ('runtime', 'deployment'):
            (work / folder).mkdir()
            (work / folder / name).hardlink_to(first)
    assert not work.exists()


def test_mixed_aliases_hold_both_locks_through_removal(evidence, monkeypatch):
    remove = proof.shutil.rmtree

    def verify(*args, **kwargs):
        with pytest.raises(BlockingIOError):
            proof.recover(evidence)
        subprocess.run([sys.executable, '-c', """
import fcntl, sys
with open(sys.argv[1]) as lock:
    for acquire in (fcntl.flock, fcntl.lockf):
        try:
            acquire(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            continue
        raise AssertionError(acquire)
""", reference], check=True, timeout=5)
        remove(*args, **kwargs)

    with monkeypatch.context() as fault:
        with proof.qualification(evidence) as work:
            reference = work / '.ref'
            reference.touch()
            (work / 'launch.lock').hardlink_to(reference)
            fault.setattr(proof.shutil, 'rmtree', verify)


def test_interrupted_lock_acquisition_releases_all_aliases(evidence):
    with patch.object(fcntl, 'lockf', side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        with proof.qualification(evidence) as work:
            (work / '.ref').touch()
            (work / 'launch.lock').hardlink_to(work / '.ref')
    retire(evidence, work)


def test_generation_record_survives_loss_of_entire_prefix_tree(evidence):
    name = 'generations/' + 'a' * 32
    with pytest.raises(FileNotFoundError), proof.qualification(evidence) as work:
        from runtime.shared_flatpak.retirement import trial_receipt
        state = dict(active=name, previous='prefix', generations=[
            dict(prefix='prefix', identity={'runtimeDigest': 'same'}),
            dict(prefix=name, identity={'runtimeDigest': 'same'}, action='update', storageDigest='a' * 64)])
        proof.save_receipt(work / 'state.json', state)
        proof.save_receipt(work / 'transaction.json', dict(active=name, status='committed'))
        proof.save_receipt(work / 'editor-trial.json', trial_receipt(state['generations'][-1], 'prefix'))
    retire(evidence, work)


def test_initial_prefix_needs_no_editor_receipt(evidence):
    with proof.qualification(evidence) as work:
        (work / 'prefix').mkdir()
        proof.save_receipt(work / 'state.json', dict(active='prefix', previous=None,
                                                      generations=[dict(prefix='prefix', identity={})]))
    assert not work.exists()


@pytest.mark.parametrize('active', [True, False])
@pytest.mark.parametrize('missing', [True, False])
def test_stage_cannot_slice_an_export(evidence, active, missing):
    with proof.qualification(evidence) as work:
        context, _, _ = register_export(work)
        marker = context / proof.MARKER
        original = marker.read_bytes()
        if missing:
            marker.unlink()
        with build_lock(context) if active else nullcontext():
            result = subprocess.run([sys.executable, SCRIPT.with_name('test-storage.py'),
                                     '--retire-stage', context / 'AppDir'], capture_output=True, timeout=10)
            assert result.returncode and b'protected ancestor' in result.stderr
            with pytest.raises(StorageError, match='protected ancestor'):
                proof.retire_stage(context / 'AppDir/usr/share')
        assert (context / 'AppDir/usr/share/program').read_bytes() == b'old-build-content'
        if missing:
            marker.write_bytes(original)
        proof.prune_export(context)
        proof.retire_stage(context)
        assert not context.exists()


def test_receipt_alone_protects_staging_after_interruption(evidence):
    with pytest.raises(KeyboardInterrupt), proof.qualification(evidence) as work:
        context, _, _ = register_export(work)
        proof.lock_path(context).unlink()
        with pytest.raises(StorageError, match='protected ancestor'):
            proof.retire_stage(context / 'AppDir')
        raise KeyboardInterrupt()
    assert (context / 'AppDir/usr/share/program').is_file()
    retire(evidence, work)


BORROW = """
from scripts.qualification import qualification
from pathlib import Path
import sys
try:
    with qualification(Path(sys.argv[1])):
        artifact = Path(sys.argv[2])
        print(artifact.read_text(), flush=True)
        sys.stdin.readline()
        assert artifact.read_text() == 'rollback'
except BlockingIOError:
    print('busy')
"""


@pytest.mark.parametrize('final', [False, True])
def test_retirement_wins_before_consumer_registration(evidence, tmp_path, monkeypatch, final):
    remove = proof._remove
    calls = []

    def during_removal(*args, **kwargs):
        # Past the pin decision, but still able to read the artifact.
        assert artifact.is_file()
        child = subprocess.run([sys.executable, '-c', BORROW, tmp_path / 'child', artifact],
                               env=environment, input='', text=True, capture_output=True, timeout=10, check=True)
        calls.append(child.stdout.strip())
        remove(*args, **kwargs)

    with proof.qualification(evidence) as work:
        environment = os.environ.copy()
        stage = work / 'stage'
        stage.mkdir()
        artifact = stage / 'input'
        artifact.write_text('rollback')
        monkeypatch.setattr(proof, '_remove', during_removal)
        if not final:
            proof.retire_stage(stage)
            monkeypatch.setattr(proof, '_remove', remove)
    assert calls == ['busy']
    assert not work.exists()


def test_registered_reader_pins_stage_and_whole_producer(tmp_path, evidence):
    with proof.qualification(evidence) as work:
        stage = work / 'stage'
        stage.mkdir()
        artifact = stage / 'input'
        artifact.write_text('rollback')
        reader = subprocess.Popen([sys.executable, '-c', BORROW, tmp_path / 'reader', artifact],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert select([reader.stdout], [], [], 10)[0] and reader.stdout.readline() == 'rollback\n'
        proof.retire_stage(stage)
    with reader:
        with pytest.raises(RuntimeError, match='pending consumer'):
            proof.recover(evidence)
        reader.communicate('done\n', timeout=10)
        assert reader.returncode == 0
    retire(evidence, work)


def test_interrupted_nested_retirement_requires_leaf_first_review(tmp_path, evidence):
    child, leaf = tmp_path / 'child', tmp_path / 'leaf'
    with proof.qualification(evidence) as work, proof.qualification(child) as middle:
        with pytest.raises(KeyboardInterrupt), patch.object(proof, '_remove', side_effect=KeyboardInterrupt):
            with proof.qualification(leaf) as inner:
                (inner / 'input').symlink_to(middle)
    for parent in (evidence, child):
        with pytest.raises(RuntimeError, match='pending consumer'):
            proof.recover(parent)
    retire(leaf, inner)
    retire(child, middle)
    retire(evidence, work)
