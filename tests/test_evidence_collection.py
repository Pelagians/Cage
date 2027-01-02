"""CI diagnostics retain proof records without following Wine drives/user data."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from scripts import proof_diagnostics as proof
from scripts.qualification import qualification, recover

ROOT = Path(__file__).resolve().parents[1]
COLLECTOR = ROOT / 'scripts/collect-proof-evidence.py'


def collect(source, destination, *args):
    return subprocess.run([sys.executable, COLLECTOR, '--source', source, '--destination', destination, *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=30)


def test_collector_cli_retains_records_without_user_state_or_drive_links(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    outside = tmp_path / 'outside'; outside.mkdir()
    (outside / 'private.json').write_text('private')
    expected = {'result.json', 'run.log', 'failure.png', 'publisher-public.pem', 'trusted-cache/releases/one/release.json.sig'}
    expected.update('update/' + label + '-config.xml' for label in ('baseline', 'updated', 'rollback', 'persisted'))
    (source / 'private-config.xml').write_text('private')
    (source / 'baseline-config.xml').symlink_to(outside / 'private.json')
    for name in expected:
        path = source / name; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(name)
    for name in ('state', 'data', 'documents', 'package-cache', 'native-symbols'):
        path = source / name; path.mkdir(); (path / 'private.json').write_text('private')
    (source / 'state/persisted-config.xml').write_text('private')
    (source / 'z:').symlink_to(outside, target_is_directory=True)
    (source / 'linked.json').symlink_to(outside / 'private.json')
    (source / 'publisher-private.pem').write_text('private')
    scratch = source / ".cage-proof-test"
    (scratch / "work").mkdir(parents=True)
    (scratch / ".owner").touch()
    (scratch / "work/private.json").write_text("do not collect")
    destination = tmp_path / 'collected'
    collect(source, destination).check_returncode()
    (scratch / '.owner').unlink()
    assert {p.relative_to(destination).as_posix() for p in destination.rglob('*') if p.is_file()} == expected
    assert all((destination / name).read_text() == name for name in expected)
    assert (outside / 'private.json').read_text() == 'private'
    assert (source / 'z:').is_symlink() and (source / 'state/private.json').read_text() == 'private'


@pytest.mark.parametrize('linked', [False, True])
def test_collector_refuses_recursive_destination_or_linked_root(tmp_path, linked):
    source = tmp_path / 'source'; source.mkdir()
    if linked:
        alias = tmp_path / 'alias'; alias.symlink_to(source); source = alias
    result = collect(source, source / 'output')
    assert result.returncode != 0
    assert not (source / 'output').exists()


@pytest.fixture
def containers(tmp_path, monkeypatch):
    state = tmp_path / 'state'
    identities = {'owned': ('trial', state), 'other': ('trial', tmp_path / 'unrelated'), 'other-name': ('other', state)}
    calls = []

    def command(args, **kwargs):
        calls.append(args)
        if args[1] == 'ps':
            return '\n'.join(identities) if 'name=trial' in args else 'owned\nother\n'
        if args[1] == 'inspect':
            name, path = identities[args[2]]
            return json.dumps([dict(Id='full-' + args[2], Name=name,
                                    Mounts=[dict(Source=str(path), Destination='/var/lib/cage/state')])])
        assert args == ['podman', 'top', 'owned', 'hpid']
        return 'HPID\n99999998\n'

    monkeypatch.setattr(subprocess, 'check_output', command)
    return calls


def test_failed_gui_removes_only_exact_container_and_mount(tmp_path, containers):
    with patch.object(subprocess, 'run', side_effect=[FileNotFoundError(), None]) as run:
        with pytest.raises(RuntimeError, match='failed launch'), proof.gui_session(
                tmp_path, tmp_path / 'state/app', container_name='trial'):
            raise RuntimeError('failed launch')
    assert [call.args[0] for call in run.call_args_list[1:]] == [['podman', 'rm', '--ignore', '--force', 'full-owned']]


def test_shutdown_diagnostics_only_includes_container_with_exact_proof_mount(tmp_path, containers):
    destination = tmp_path / 'failed-shutdown'
    with patch.dict(os.environ, GITHUB_ACTIONS='false'):
        proof.shutdown_diagnostics(SimpleNamespace(pid=99999999), destination, 'notepad++.exe', container_state=tmp_path / 'state')
    records = json.loads(destination.with_suffix('.json').read_text())
    assert {record['pid'] for record in records} == {99999998, 99999999}
    matches = json.loads((tmp_path / 'failed-shutdown-containers.json').read_text())
    assert [item['id'] for item in matches] == ['owned']
    assert ['podman', 'top', 'other', 'hpid'] not in containers
    assert containers[0] == ['podman', 'ps', '--all', '--filter', 'volume=/var/lib/cage/state', '--format', '{{.ID}}']


def debugger_trial(tmp_path, name, maps='', parent=99999999):
    read = Path.read_text
    proc = {'comm': name + '\n', 'status': f'PPid:\t{parent}\n', 'maps': maps}

    def read_proc(path, *args, **kwargs):
        if path.parent == Path('/proc/99999998') and path.name in proc:
            return proc[path.name]
        return read(path, *args, **kwargs)

    with patch.object(Path, 'read_text', read_proc), patch.object(subprocess, 'run') as debugger, \
         patch.object(proof.shutil, 'which', side_effect=lambda tool: '/usr/bin/gdb' if tool == 'gdb' else None), \
         patch.dict(os.environ, GITHUB_ACTIONS='true'):
        proof.shutdown_diagnostics(SimpleNamespace(pid=99999999), tmp_path / 'shutdown', 'app.exe',
                                   container_state=tmp_path / 'state')
    return debugger


@pytest.mark.parametrize('parent', [99999999, 1])
def test_debugger_only_attaches_to_the_failed_ci_launchers_direct_podman_child(tmp_path, parent, containers):
    debugger = debugger_trial(tmp_path, 'podman', parent=parent)
    if parent == 99999999:
        debugger.assert_called_once()
        args = debugger.call_args.args[0]
        assert args[args.index('-p') + 1] == '99999998'
        assert 'thread apply all bt' in args and 'detach' in args
    else:debugger.assert_not_called()


@pytest.mark.parametrize('name,maps,expected', [
    ('app.exe', '/usr/lib64/wine/aarch64-unix/ntdll.so', True),
    ('app.exe', '/usr/lib64/wine/x86_64-unix/ntdll.so', False),
    ('podman', '/usr/lib64/wine/aarch64-unix/ntdll.so', False),
])
def test_saved_arm_context_only_captured_for_owned_wine_application(tmp_path, name, maps, expected, containers):
    debugger = debugger_trial(tmp_path, name, maps)
    debugger.assert_called_once()
    args = debugger.call_args.args[0]
    assert args[args.index('-p') + 1] == '99999998' and args[-1] == 'detach'
    assert any('$cage_frame' in arg for arg in args) is expected
    if expected:
        assert 'x/102gx $cage_frame' in args  # Exactly the pinned 0x330-byte frame.
        assert 'x/512gx *(unsigned long long*)($cage_frame+0xf8)' in args
        assert 'x/128gx *(unsigned long long*)($cage_frame+0xe8)' in args
        assert 'x/8hx *(unsigned long long*)($cage_frame+0xa8)' in args
        assert debugger.call_args.kwargs['timeout'] == 30


@pytest.mark.parametrize('ci', ['true', 'false'])
def test_failure_kernel_records_are_bounded_and_ci_only(tmp_path, ci):
    destination = tmp_path / 'failure'
    with patch.object(proof.subprocess, 'run', return_value=SimpleNamespace(stdout='x' * (300 * 1024), stderr='warning')) as command, \
         patch.object(proof.shutil, 'which', return_value=None), patch.dict(os.environ, {'GITHUB_ACTIONS': ci}):
        proof.shutdown_diagnostics(SimpleNamespace(pid=99999999), destination, 'app.exe', kernel=True)
    kernel = tmp_path / 'failure-kernel.log'
    if ci == 'true':
        command.assert_called_once_with(['sudo', '-n', 'dmesg', '--color=never', '--ctime'],
                                        capture_output=True, text=True, timeout=10, check=False)
        assert len(kernel.read_text()) == 256 * 1024 and kernel.read_text().endswith('warning')
        assert set(json.loads((tmp_path / 'failure-memory.json').read_text())) == {'memory.events', 'memory.current', 'memory.peak'}
    else:
        command.assert_not_called()
        assert not kernel.exists() and not (tmp_path / 'failure-memory.json').exists()


def test_shutdown_trace_is_ci_only_and_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv('CAGE_TEST_TRACE_SHUTDOWN', raising=False)
    with patch.object(proof.subprocess, 'Popen') as launch:
        with proof.shutdown_trace(tmp_path / 'trace', 'app.exe', None):pass
        launch.assert_not_called()
        monkeypatch.setenv('CAGE_TEST_TRACE_SHUTDOWN', '1')
        monkeypatch.setenv('GITHUB_ACTIONS', 'false')
        with pytest.raises(RuntimeError, match='requires CI'):
            with proof.shutdown_trace(tmp_path / 'trace', 'app.exe', tmp_path):pass
        launch.assert_not_called()


def test_shutdown_trace_attaches_only_owned_wine_and_detaches_on_failure(tmp_path, monkeypatch):
    monkeypatch.setenv('CAGE_TEST_TRACE_SHUTDOWN', '1'); monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    names = {101: 'Probe.exe', 102: 'wineserver64', 103: 'podman', 104: 'python3'}
    real_read = Path.read_text
    def read(path, *args, **kwargs):
        if path.parent.parent == Path('/proc'):
            pid = int(path.parent.name)
            if path.name == 'comm':return names[pid] + '\n'
            if path.name == 'status':return f'TracerPid:\t999\nNSpid:\t{pid}\t{pid - 90}\n'
            if path.name == 'maps':return 'private-runtime-mapping\n'
            if path.name == 'stat':return str(pid) + ' (name) ' + ' '.join(['0'] * 19 + ['12345'])
        return real_read(path, *args, **kwargs)
    with patch.object(proof, 'proof_container_processes', return_value=([{'id': 'owned'}], list(names))), \
         patch.object(Path, 'read_text', read), patch.object(proof.shutil, 'which', return_value='/usr/bin/strace'), \
         patch.object(proof.subprocess, 'Popen') as launch, patch.object(proof.subprocess, 'run') as detach:
        observer = launch.return_value; observer.pid = 999; observer.poll.return_value = None
        detach.return_value.returncode = 0
        with pytest.raises(subprocess.TimeoutExpired):
            with proof.shutdown_trace(tmp_path / 'trace', 'Probe.exe', tmp_path):
                raise subprocess.TimeoutExpired('application', 120)
        args = launch.call_args.args[0]
        assert args[-4:] == ['-p', '101', '-p', '102']
        assert '-i' in args and '-T' in args and 'trace=%process,%signal,%desc,%memory,futex' in args
        assert launch.call_args.kwargs['start_new_session'] is True
        detach.assert_called_once_with(['sudo', '-n', 'kill', '-INT', '--', '-999'], capture_output=True, timeout=10)
        observer.wait.assert_called_once_with(timeout=10)
        with patch.object(proof.os, 'uname', return_value=type('Uname', (), {'machine': 'aarch64'})()), \
             patch.object(Path, 'exists', return_value=True):
            with pytest.raises(subprocess.TimeoutExpired):
                with proof.shutdown_trace(tmp_path / 'capture', 'Probe.exe', tmp_path, capture_kill=True):
                    raise subprocess.TimeoutExpired('application', 120)
        capture_args = launch.call_args.args[0]
        assert capture_args[:4] == ['sudo', '-n', 'env', 'GITHUB_ACTIONS=true']
        assert 'capture-owned-shutdown.py' in capture_args[5]
        capture_record = json.loads((tmp_path / 'capture.json').read_text())
        assert capture_record['diagnosticOnly'] is True and capture_record['observerChangesTiming'] is True
        record = json.loads((tmp_path / 'trace.json').read_text())
        assert record['container'] == 'owned' and record['targets'] == [101, 102]
        assert record['processes'] == [
            {'hostPid': pid, 'comm': name.casefold(), 'namespacePids': [pid, pid - 90],
             **({'maps': 'private-runtime-mapping\n', 'startTime': '12345'} if pid in (101, 102) else {})}
            for pid, name in names.items()]


def test_shutdown_trace_refuses_ambiguous_container_ownership(tmp_path, monkeypatch):
    monkeypatch.setenv('CAGE_TEST_TRACE_SHUTDOWN', '1'); monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    with patch.object(proof, 'proof_container_processes', return_value=([{'id': 'one'}, {'id': 'two'}], [])), \
         patch.object(proof.shutil, 'which', return_value='/usr/bin/strace'), patch.object(proof.subprocess, 'Popen') as launch:
        with pytest.raises(RuntimeError, match='cannot identify'):
            with proof.shutdown_trace(tmp_path / 'trace', 'app.exe', tmp_path):pass
        launch.assert_not_called()


def test_idle_failure_finds_detached_proof_lock_holder_and_preserves_failure(tmp_path, monkeypatch, locked):
    monkeypatch.setenv('GITHUB_ACTIONS', 'false')
    state = tmp_path / 'proof'; state.mkdir()
    unrelated = tmp_path / 'other-proof'; unrelated.mkdir()
    with locked(state / 'launch.lock') as owner, locked(unrelated / 'launch.lock'):
        def timeout(condition, description, *, seconds):
            assert seconds == 60 and condition() is False
            raise AssertionError('timed out: ' + description)
        destination = tmp_path / '6-relaunch-idle'
        with patch.object(proof, 'wait_for', side_effect=timeout):
            # The menu launcher is already gone; its private lease is the
            # ownership boundary for discovering the surviving Wine process.
            with pytest.raises(AssertionError, match='Wine stopped and state committed'):
                proof.wait_for_idle(SimpleNamespace(pid=99999999, poll=lambda: 0), state, destination, 'app.exe')
        record = json.loads((tmp_path / '6-relaunch-idle-lock.json').read_text())
        assert record['processes'] == [owner.pid]
        records = json.loads(destination.with_suffix('.json').read_text())
        assert {r['pid'] for r in records} == {owner.pid}
        error = json.loads((tmp_path / '6-relaunch-idle-error.json').read_text())
        assert 'already running' in error['lastLockError']


@pytest.mark.parametrize('linked_state', [False, True])
def test_proof_lock_discovery_refuses_linked_state_or_lock(tmp_path, linked_state):
    state = tmp_path / 'proof'; state.mkdir(); (state / 'launch.lock').write_text('')
    if linked_state:
        alias = tmp_path / 'alias'; alias.symlink_to(state); state = alias
    else:
        (state / 'launch.lock').unlink(); (state / 'launch.lock').symlink_to(tmp_path / 'outside')
    with pytest.raises(RuntimeError, match='must not be linked'):
        proof.proof_lock_processes(state)


def test_idle_diagnostic_error_does_not_replace_original_failure(tmp_path):
    with patch.object(proof, 'wait_for', side_effect=AssertionError('original idle timeout')), \
         patch.object(proof, 'shutdown_diagnostics', side_effect=OSError('collector unavailable')):
        with pytest.raises(AssertionError, match='original idle timeout'):
            proof.wait_for_idle(SimpleNamespace(pid=99999999), tmp_path, tmp_path / 'idle', 'app.exe')
    assert (tmp_path / 'idle-diagnostic-error.log').read_text() == 'collector unavailable'


def test_owned_native_capture_rejects_recycled_pid_and_qualifying_record(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location('owned_capture', ROOT / 'scripts/capture-owned-shutdown.py')
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    monkeypatch.setenv('GITHUB_ACTIONS', 'true')
    pid = os.getpid(); root = Path('/proc') / str(pid); name = (root / 'comm').read_text().strip().casefold()
    record = {'diagnosticOnly': True, 'observerChangesTiming': True, 'ownerUid': os.getuid(),
              'processes': [{'hostPid': pid, 'comm': name, 'startTime': 'wrong-birth'}]}
    path = tmp_path / 'observer.json'; path.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match='identity changed'):
        module.capture(path, name, tmp_path / 'capture')
    record['diagnosticOnly'] = False; path.write_text(json.dumps(record))
    with pytest.raises(RuntimeError, match='non-qualifying'):
        module.capture(path, name, tmp_path / 'capture')
    monkeypatch.setenv('GITHUB_ACTIONS', 'false')
    with pytest.raises(RuntimeError, match='requires CI'):
        module.capture(path, name, tmp_path / 'capture')
    assert not (tmp_path / 'capture.json').exists()


def test_collector_only_retains_bounded_declared_native_profiles(tmp_path):
    source = tmp_path / 'source'; source.mkdir()
    for name in ('owned-profile', 'ordinary-profile', 'undeclared-profile', 'wrong-magic-profile'):
        (source / (name + '.perf')).write_bytes(b'PERFILE2' if name != 'wrong-magic-profile' else b'private')
    metadata = {'schemaVersion': 'cage.shutdown-profile/v1', 'diagnosticOnly': True}
    for name in ('owned-profile', 'ordinary-profile', 'wrong-magic-profile'):
        (source / (name + '.json')).write_text(json.dumps(metadata | {'diagnosticOnly': name != 'ordinary-profile'}))
    destination = tmp_path / 'collected'
    collect(source, destination).check_returncode()
    assert [p.name for p in destination.glob('*.perf')] == ['owned-profile.perf']


def test_failed_desktop_proof_keeps_child_stderr_and_cannot_truncate_previous_log(tmp_path, evidence, failed_proof):
    # Fail before any deployment or X11 access.
    tool = tmp_path / 'flatpak'
    tool.write_text('#!/bin/sh\n[ "$1" = ps ] && exit 0\necho "child stderr" >&2\nexit 23\n')
    tool.chmod(0o700)
    for error in (b'child stderr', b'expected a fresh evidence file'):
        assert error in failed_proof('test-flatpak.py', 'unused.flatpak', PATH=str(tmp_path))
        assert (evidence / 'gui-test.log').read_bytes() == b'child stderr\n'


@pytest.mark.parametrize('dry', [True, False])
def test_bundle_build_collects_even_after_failed_source_preflight(evidence, dry):
    destination = evidence / 'package'
    with qualification(evidence, 'package/metadata/status.json') as work:
        result = collect(work / 'bundles/notepadplusplus-portable-8.8.8', destination,
                         '--build', ROOT / 'recipes/notepadplusplus-portable.cage.yaml', '--target', 'container',
                         '--engine', 'podman', '--workspace', work, *(['--dry-run'] if dry else []))
        assert result.returncode == (0 if dry else 1), result.stderr
    assert not work.exists()
    status = json.loads((destination / 'metadata/status.json').read_bytes())
    assert status['dryRun'] == dry
    if not dry:
        assert status['state'] == 'source-failed' and (destination / 'metadata/source-integrity.json').exists()
    assert (destination / 'logs/build.log').stat().st_size


def test_missing_step_log_blocks_retirement_even_if_metadata_was_copied(evidence):
    with qualification(evidence) as work:
        source = work / 'bundle'
        (source / 'metadata').mkdir(parents=True)
        steps = source / 'metadata/step-evidence.json'
        steps.write_text('{"steps":[{"logPath":"logs/missing.log"}]}')
        result = collect(source, evidence, '--bundle')
        assert result.returncode and 'missing saved step log' in result.stderr
    assert steps.read_bytes() == (evidence / 'metadata/step-evidence.json').read_bytes()
    recover(evidence)


def test_bundle_collector_keeps_receipts_and_raw_logs_without_a_runtime(tmp_path):
    bundle = tmp_path / 'bundle'
    output = tmp_path / 'evidence'
    records = {
        'metadata/step-evidence.json': b'{"steps":[{"logPath":"logs/build.log"}]}',
        'metadata/dependencies/pin.json': b'{"version":1}',
        'logs/build.log': b'compiler output\n',
        'logs/failed-operation': b'module-1-step-2 42\n',
        'logs/build-task-123.status': b'42',
        'manifest.cage.json': b'{"name":"probe"}',
        'runtime/runtime.json': b'{"version":"pinned"}',
        'logs/windows-service.txt': b'\xff\xfe',
    }
    for name, data in records.items():
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    for name in ('prefix/secret.json', 'build/runtime.json', 'metadata/key.pem', 'runtime.tgz',
                 'logs/private.pem', 'logs/unused.tar', 'logs/unused.tgz', 'runtime/wine/payload.json'):
        path = bundle / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'private')
    (bundle / 'logs/private.log').symlink_to(bundle / 'prefix/secret.json')
    (bundle / 'metadata/private').symlink_to(bundle / 'prefix')
    os.mkfifo(bundle / 'logs/pipe')
    collect(bundle, output, '--bundle').check_returncode()
    assert collect(bundle, output, '--bundle').returncode
    bundle.rename(tmp_path / 'retired')
    assert {str(p.relative_to(output)): p.read_bytes() for p in output.rglob('*') if p.is_file()} == records
    review = tmp_path / 'review'
    collect(output, review).check_returncode()
    assert {str(p.relative_to(review)): p.read_bytes() for p in review.rglob('*') if p.is_file()} == records
    step = json.loads((review / 'metadata/step-evidence.json').read_bytes())['steps'][0]
    assert (output / step['logPath']).read_bytes() == records['logs/build.log']


@pytest.mark.parametrize('link', ['input', 'directory', 'file'])
def test_collector_refuses_linked_paths_and_does_not_replace_user_files(tmp_path, link):
    source, output = tmp_path / 'source', tmp_path / 'output'
    (source / 'metadata').mkdir(parents=True)
    (source / 'metadata/status.json').write_text('{}')
    output.mkdir()
    other = tmp_path / 'other'
    other.mkdir()
    original = other / 'status.json'
    original.write_text('user data')
    if link == 'input':
        (source / 'logs').symlink_to(other)
    elif link == 'directory':
        (output / 'metadata').symlink_to(other)
    else:
        (output / 'metadata').mkdir()
        (output / 'metadata/status.json').symlink_to(original)
    result = collect(source, output, '--bundle')
    assert result.returncode and original.read_text() == 'user data'


def test_collector_failure_preserves_original_error_and_requests_retention(evidence):
    with qualification(evidence) as work:
        source = work / 'bundle'
        source.mkdir()
        (source / 'unique').write_text('diagnostic')
        result = collect(source, evidence / 'receipts', '--bundle')
        assert result.returncode and 'FileNotFoundError' in result.stderr and 'metadata' in result.stderr
    assert (source / 'unique').read_text() == 'diagnostic'
    recover(evidence)
    assert not work.exists()


@pytest.mark.skipif(os.getuid() == 0, reason='root bypasses ordinary directory permissions')
def test_collector_reports_unreadable_source(tmp_path):
    source = tmp_path / 'source'
    source.mkdir(mode=0)
    try:
        result = collect(source, tmp_path / 'copy')
        assert result.returncode and 'PermissionError' in result.stderr
    finally:
        source.chmod(0o700)


@pytest.mark.parametrize('case', ['success', 'exit', 'timeout', 'interrupt', 'missing-log', 'malformed', 'oversize'])
def test_ordinary_mono_build_diagnostics(evidence, case):
    import runpy
    build = runpy.run_path(str(ROOT / 'scripts/qualify-ordinary-mono.py'))['build']
    failure = {'timeout': subprocess.TimeoutExpired, 'interrupt': KeyboardInterrupt}.get(
        case, subprocess.CalledProcessError)
    with qualification(evidence) as work:
        bundle = work / 'lifecycle/fixture-1'
        (bundle / 'logs').mkdir(parents=True)
        (bundle / 'metadata').mkdir()
        status = bundle / 'metadata/status.json'
        status.write_text('{' if case == 'malformed' else '{"state":"build-failed"}')
        (bundle / 'metadata/step-evidence.json').write_text('{"steps":[{"logPath":"logs/step.log"}]}')
        if case != 'missing-log':
            (bundle / 'logs/step.log').write_bytes(b'compiler failure')
        if case == 'oversize':
            with (bundle / 'logs/large.log').open('wb') as large:
                large.truncate(17 * 1024**2)
        if case == 'success':
            build([sys.executable, '-c', 'import json,sys;print(json.dumps(dict(bundle=sys.argv[1])))', bundle],
                  bundle, evidence, 'lifecycle')
            assert not (evidence / 'lifecycle-failure').exists()
        else:
            code = "import sys; print('x'*300000+'last event', flush=True); print('stderr',file=sys.stderr)"
            if case == 'timeout':
                code += "; import time; time.sleep(60)"
            elif case == 'interrupt':
                code += f"; import os,signal; assert os.getppid() == {os.getpid()}; os.kill({os.getpid()}, signal.SIGINT)"
            else:
                code += "; sys.exit(7)"
            with pytest.raises(failure) as caught:
                build([sys.executable, '-c', code], bundle, evidence, 'lifecycle', timeout=3)
            saved = evidence / 'lifecycle-failure'
            receipt = json.loads((saved / 'failure.json').read_bytes())
            assert receipt['stdoutTail'].endswith('last event\n') and len(receipt['stdoutTail']) == 256 * 1024
            assert receipt['error'] == failure.__name__
            assert b'stderr' in (evidence / 'lifecycle-build.log').read_bytes()
            if case in ('exit', 'timeout', 'interrupt'):
                assert (saved / 'metadata/status.json').read_bytes() == status.read_bytes()
                assert (saved / 'logs/step.log').read_bytes() == b'compiler failure'
            else:
                assert caught.value.returncode == 7 and caught.value.__notes__
    if case in ('missing-log', 'malformed', 'oversize'):
        assert status.is_file()
        recover(evidence)
    assert not work.exists()
