#!/usr/bin/env python3
"""Run one proof with durable evidence and a fresh, disposable workspace."""
import argparse
from contextlib import ExitStack, contextmanager, suppress
from functools import partial
import errno
import fcntl
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from unittest.mock import patch

# Prefer the installed package in wheel-only qualification.
if not sys.flags.isolated:
    sys.path.append(str(Path(__file__).resolve().parents[1]))
from artifact.managed_launch import _managed_sigterm
from artifact.oci import inspect_oci_image
from artifact.releases import oci_image_id
from artifact.storage import (DISPOSABLE, MARKER, SCHEMA, StorageError, _verify_artifact, build_lock, directory_fd,
                              home_path, lock_path, prune_context, read_json, read_text, real_path, snapshot, usage)
from runtime.desktop_launch import copy_file


class EvidenceError(RuntimeError):
    """The proof cannot be reconstructed safely from the saved evidence."""
    retain_work = True


def _identity(path):
    info = real_path(path).stat()
    return [info.st_dev, info.st_ino]


def _record(log, fields, *, indent=None):
    print(json.dumps(fields, sort_keys=True, indent=indent), file=log, flush=True)
    os.fsync(log.fileno())


def save_receipt(path, result):
    try:
        with real_path(path).open('x') as stream:
            _record(stream, result, indent=2)
        if read_json(path) != result:
            raise EvidenceError(f'saved receipt differs from observation: {path}')
    except Exception as exc:
        raise EvidenceError(f'could not save {path}: {exc}') from exc


def save_copy(source, target):
    try:
        path = real_path(target)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        copy_file(real_path(source), path)
        with path.open('rb') as saved:
            os.fsync(saved.fileno())
        return path
    except Exception as exc:
        raise EvidenceError(f'could not preserve {source}: {exc}') from exc


def _mounted(path):
    # st_dev misses bind mounts, including single files. Check before walking.
    for row in Path('/proc/self/mountinfo').read_text().splitlines():
        target = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), row.split()[4])
        if Path(target).is_relative_to(path):
            raise RuntimeError('mounted path retained: ' + target)


def process_files(*, paths=False):
    """Visible files of this user's processes, including detached workers."""
    for process in Path('/proc').glob('[0-9]*'):
        with suppress(FileNotFoundError, ProcessLookupError, PermissionError):
            if process.stat().st_uid == os.getuid():
                if paths:
                    yield process / 'cwd'
                    yield process / 'exe'
                yield from (process / 'fd').iterdir()


def _idle(path):
    for link in process_files(paths=True):
        with suppress(FileNotFoundError, ProcessLookupError, PermissionError):
            target = os.readlink(link)
            if target == str(path) or target.startswith(str(path) + '/'):
                raise RuntimeError(f'busy workspace retained: {link} references {target}')


def _runner_prefixes(state, dirs, files):
    """Shared Flatpak generations use the same marker name as build exports."""
    from runtime.shared_flatpak.retirement import interrupted_trial, retirement_claims

    # A state.json alone need not belong to Cage. Look for a storage
    # commitment even if the entire generations directory disappeared.
    trial = 'editor-trial.json' in files
    try:
        record = read_json(state / 'state.json')
    except (ValueError, StorageError):
        if trial or 'generations' in dirs or 'prefix' in dirs or 'launch.lock' in files:
            raise
        return set()
    if trial and interrupted_trial(state, record) is not None:
        raise RuntimeError(f'interrupted trial retained: {state}')
    if not any('storageDigest' in entry for entry in record.get('generations', ())):
        return set()
    # This verifies every generation receipt, including the protected ones,
    # and returns obsolete generations and recovered trials.
    recovered = retirement_claims(state, record)
    return {state / g['prefix'] for g in record['generations'] if 'storageDigest' in g} | {
        state / name for name in recovered}


def _cleaned_export(context, receipt):
    kind = receipt.get('kind')
    entries = receipt.get('entries')
    provenance = 'Containerfile' if kind == 'oci' else 'export-plan.json'
    return (receipt.get('schemaVersion') == SCHEMA and receipt.get('context') == str(context)
            and receipt.get('status') == 'cleaned' and kind in DISPOSABLE
            and isinstance(entries, dict) and provenance in entries and (context / provenance).is_file()
            and isinstance(receipt.get('artifact'), dict)
            and receipt['artifact'].get('kind') == ('oci' if kind == 'oci' else 'file')
            and not {'prefix', 'inode', 'recovered', 'files', 'filesDigest'}.intersection(receipt)
            and bool(receipt.get('removed')) and receipt['removed'] == sorted(DISPOSABLE[kind].intersection(entries))
            and snapshot(context) == {name: value for name, value in entries.items()
                                      if Path(name).parts[0] not in DISPOSABLE[kind]})


def _lock_runtime(path, fd, locks, flocked, references):
    name = path.name
    info = os.stat(name, dir_fd=fd, follow_symlinks=False)
    if stat.S_ISLNK(info.st_mode):
        return
    key = info.st_dev, info.st_ino
    if key in (references if name == '.ref' else flocked):
        return
    mode = os.O_RDWR if name == '.ref' else os.O_RDONLY
    try:
        handle = os.open(name, os.O_NOFOLLOW | mode | os.O_NONBLOCK, dir_fd=fd)
    except OSError as error:
        if name == '.ref' and error.errno in (errno.EACCES, errno.EPERM, errno.EROFS):
            raise PermissionError(f'cannot open {path} for exclusive locking, workspace retained') from error
        raise
    locks.callback(os.close, handle)
    if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, os.fstat(handle)):
        raise RuntimeError(f'changed or invalid runtime lock: {path}')
    if key not in flocked:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        flocked.add(key)
    if name == '.ref':
        references[key] = handle


def _remove(path, expected, *, reviewed=False):
    _mounted(path)
    _idle(path)
    with directory_fd(path.parent) as parent, directory_fd(path) as root, ExitStack() as locks:
        def fail(error):
            raise error

        # The producer's lock is adjacent to its context. Hold it through
        # removal, including when the stage itself is a context or cache.
        locked = set()
        if lock_path(path).exists():
            locked.add(path)
            locks.enter_context(build_lock(path, create=False))
        # Build locks also guard caches and indexes. Only a locked context
        # with export staging or provenance needs an export receipt.
        export_entries = {'export-plan.json', 'Containerfile', '.cage-oci-image-id'}.union(*DISPOSABLE.values())
        prefixes = set()
        flocked = set()
        references = {}
        for folder, dirs, files, fd in os.fwalk('.', dir_fd=root, onerror=fail):
            here = path / folder
            for name in files:
                if name.endswith('.cage-build.lock'):
                    context = here / name.removesuffix('.cage-build.lock')
                    locks.enter_context(build_lock(context, create=False))
                    locked.add(context)
            if not reviewed:
                # Walk top down. A committed claim requires its receipt even
                # when no marker survives anywhere in the generation tree.
                if 'state.json' in files or 'editor-trial.json' in files:
                    prefixes.update(_runner_prefixes(here, dirs, files))
                if here not in prefixes and (MARKER in files or MARKER in dirs):
                    if here not in locked or not _cleaned_export(here, read_json(here / MARKER)):
                        raise RuntimeError(f'unverified export or generation retained: {here}')
                elif here in locked and not export_entries.isdisjoint(files + dirs):
                    raise RuntimeError(f'missing export receipt retained: {here}')
            if 'qualification.log' in files:
                raise RuntimeError(f'nested evidence retained: {here}')
            if ('.owner' in files and 'work' in dirs) or ('worktrees' in dirs and 'objects' in dirs and 'HEAD' in files):
                raise RuntimeError(f'nested owner or Git worktree retained: {here}')
            # A git init fixture is disposable. Linked worktrees require Git.
            if '.git' in files and not (here / '.git').is_symlink():
                link = read_text(here / '.git').strip().removeprefix('gitdir: ')
                target = real_path(here / link)
                if not target.is_relative_to(path) or '.git/modules/' not in str(target):
                    raise RuntimeError(f'Git worktree retained: {here}')
            for name in ('launch.lock', '.ref'):
                if name in files:
                    _lock_runtime(here / name, fd, locks, flocked, references)
        info = os.fstat(root)
        if ([info.st_dev, info.st_ino] != expected
                or not os.path.samestat(info, os.stat(path.name, dir_fd=parent, follow_symlinks=False))):
            raise RuntimeError('workspace changed during teardown')
        _mounted(path)
        # POSIX locks exclude both POSIX and pressure-vessel OFD readers.
        # Closing *any* alias drops our process locks, so finish inspecting
        # metadata first and keep every handle through the last unlink.
        for handle in references.values():
            fcntl.lockf(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        shutil.rmtree(path.name, dir_fd=parent)


def _claim(root, locked=None):
    """Bind the root and its work directory to the original proof, even for early pruning."""
    _mounted(root)
    claim = read_json(root / '.owner')
    work = real_path(root / 'work')
    info = root.stat()
    if (claim['root'] != str(root) or claim['identity'] != [info.st_dev, info.st_ino]
            or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700
            or work.exists() and claim['work'] != _identity(work)):
        raise RuntimeError('qualification workspace changed')
    if claim['host'] != platform.node():
        raise RuntimeError('retire on the originating host')
    path = real_path(Path(claim['evidence']) / 'qualification.log')
    if not path.is_file() or _identity(path) != claim['logIdentity']:
        raise RuntimeError('missing or changed qualification log')
    with path.open() as log:
        if locked and (log.name != locked.name or not os.path.sameopenfile(log.fileno(), locked.fileno())):
            raise RuntimeError('mismatched evidence')
        if json.loads(log.readline()) != claim:
            raise RuntimeError('qualification ownership changed')
    return claim


def _work_path(path=None):
    work = real_path(os.environ['CAGE_TEST_WORK'])
    if work.name != 'work' or (path is not None and work not in path.parents):
        raise ValueError('expected a stage of this qualification')
    return work


def owned_work(path=None):
    work = _work_path(path)
    return work, _claim(work.parent)


@contextmanager
def _locked_owner(work, log=None, *, registering=False):
    # The log already has a lifetime lease. Serialize changes on the stable
    # root instead. A consumer racing deletion must fail before borrowing.
    with directory_fd(work.parent) as fd:
        mode = fcntl.LOCK_SH if registering else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        claim = _claim(work.parent, log)
        info = os.fstat(fd)
        if claim['identity'] != [info.st_dev, info.st_ino]:
            raise RuntimeError('qualification root changed')
        yield claim


def retain_work(failure=None):
    """Propagate an incomplete proof to the outer owner, including across exec."""
    if failure is not None:
        failure.retain_work = True
    if 'CAGE_TEST_WORK' in os.environ:
        try:
            work, _ = owned_work()
            with suppress(FileExistsError):
                (work / '.retain').touch(exist_ok=False)
        except Exception as error:
            message = f'Could not mark retained work: {error}'
            print(message, file=sys.stderr)
            if failure is not None:
                failure.add_note(message)


@contextmanager
def cleanup(action, *, log=None, unwinding=True):
    """In finally, attach teardown errors to the primary failure. Always retain incomplete work."""
    primary = sys.exception() if unwinding else None
    try:
        yield primary
    except BaseException as error:
        retain_work(primary if primary is not None else error)
        message = f'Could not {action}: {error}'
        if log is not None:
            print(message, file=sys.stderr)
            with suppress(OSError):
                _record(log, dict(cleanupError=message))
            with suppress(OSError):
                log.close()  # A failed flush can be retried on close.
        if primary is None:
            raise
        primary.add_note(message)


@cleanup('verify export cleanup', unwinding=False)
def prune_export(context, receipt=None, *, sidecar=False):
    """Exercise normal production staging cleanup while the verified output is live."""
    context = real_path(context)
    if 'CAGE_TEST_WORK' in os.environ:
        work, _ = owned_work(context)
        if receipt is not None and real_path(receipt).is_relative_to(work):
            raise ValueError('export receipt must survive qualification')
    else:
        _mounted(context)
    _idle(context)
    artifact = read_json(context / MARKER)['artifact']
    if sidecar:
        source = Path(str(real_path(artifact['path'])) + '.json')
        if read_json(source)['sha256'] != artifact['sha256']:
            raise EvidenceError('export receipt does not match package')
        saved = save_copy(source, receipt.parent / source.name)
        if saved.read_bytes() != source.read_bytes():
            raise EvidenceError('export receipt copy changed')
    # apply already performs the production eligibility check and locked recheck.
    report = prune_context(context, min_age_hours=0, apply=True)
    if (not report['removed'] or not report['provenanceRetained']
            or read_json(context / MARKER)['status'] != 'cleaned'
            or not any((context / name).is_file() for name in ('export-plan.json', 'Containerfile'))):
        raise EvidenceError(f'export cleanup refused or incomplete: {report}')
    _verify_artifact(artifact, context)
    identity = artifact if artifact['kind'] == 'oci' else dict(
        kind='file', name=Path(artifact['path']).name, sha256=artifact['sha256'])
    result = dict(status='passed', retainedArtifactVerified=True, artifact=identity, cleanup=report)
    if sidecar:
        result['sidecar'] = saved.name
    if receipt is not None:
        save_receipt(receipt, result)
    return result


def _keep(work, claim, error=None):
    if claim['keep'] or os.path.lexists(work / '.retain') or getattr(error, 'retain_work', False):
        return True
    if any(work.glob('.consumer-*')):
        return True
    return isinstance(error, OSError) and (
        error.errno in (errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EROFS)
        or error.filename and Path(error.filename).absolute().is_relative_to(claim['evidence']))


def retire_stage(path):
    """Release a completed, independently verified stage within the current work tree."""
    path = real_path(path)
    work = _work_path(path)
    with _locked_owner(work) as claim:
        if _keep(work, claim):
            return
        # _remove checks the stage itself and everything below it. Never cut
        # through a different owner's tree, even after its producer exits.
        for parent in path.parents:
            if (os.path.lexists(lock_path(parent)) or (parent / '.git').is_file()
                    or any(os.path.lexists(parent / name) for name in (MARKER, '.owner', 'qualification.log'))
                    or any((parent / name).is_file() and not (parent / name).is_symlink()
                           for name in ('launch.lock', '.ref'))):
                raise StorageError(f'protected ancestor retained: {parent}')
            if parent == work:
                break
        _remove(path, _identity(path))


def _wait_command(log, claim, *, wait):
    command = real_path(Path(log.name).with_name('command.log'))
    group = None
    if 'command-group.json' in claim['required']:
        record = read_json(command.with_name('command-group.json'))
        group = record['group']
        if type(group) is not int or group <= 1 or record['log'] != _identity(command):
            raise RuntimeError('invalid command group receipt')
    if command.exists():
        with command.open('rb') as worker:
            # Desktop helpers can briefly outlive dbus-run-session and
            # xvfb-run. Never retire while a descendant holds the lease.
            deadline = time.monotonic() + 10
            while True:
                try:
                    fcntl.flock(worker, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    if group is not None:
                        # Probe only. A recycled group number can delay cleanup
                        # but must never authorize signalling another command.
                        with suppress(ProcessLookupError):
                            os.killpg(group, 0)
                            raise BlockingIOError(errno.EBUSY, 'qualification process group still active')
                    os.fsync(worker.fileno())
                    break
                except BlockingIOError:
                    if not wait or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.1)


def _retire(log, claim, *, reviewed=False, failure=None):
    root = real_path(claim['root'])
    if reviewed and not root.exists():
        return
    work = root / 'work'
    with _locked_owner(work, log) as owner:
        if owner != claim:
            raise RuntimeError('ownership changed')
        if reviewed:
            _wait_command(log, claim, wait=False)
            # Killed consumers leave pins behind. Only reviewed recovery
            # may ignore one, and only after that child root is gone.
            for pending in work.glob('.consumer-*'):
                child = pending.readlink()
                try:
                    child.lstat()
                except FileNotFoundError:
                    continue
                raise RuntimeError(f'pending consumer retained: {child}')
        elif _keep(work, claim, failure):
            _record(log, dict(retained=str(work)))
            print(f'Retained qualification workspace {work}, see {log.name}', file=sys.stderr)
            return False
        if set(root.iterdir()) - {root / '.owner', work}:
            raise RuntimeError('unexpected sibling of work, inspect before retirement')
        if work.exists():
            _record(log, dict(retiring=usage(work)))
            _remove(work, claim['work'], reviewed=reviewed)
        (root / '.owner').unlink()
        root.rmdir()
        _record(log, dict(retired=True, residualBytes=0, freeAfter=shutil.disk_usage(root.parent).free))
        return True


def recover(evidence):
    """Explicitly retire one reviewed, stopped invocation. Never sweep a directory."""
    evidence = real_path(home_path(evidence))
    with real_path(evidence / 'qualification.log').open('r+') as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        claim = json.loads(log.readline())
        log.seek(0, os.SEEK_END)
        _retire(log, claim, reviewed=True)


def _validate(evidence, required):
    for name in required:
        path = real_path(evidence / name)
        if not path.is_file() or not path.stat().st_size:
            raise EvidenceError('missing or empty proof: ' + str(path))
        with path.open('rb') as stream:
            if path.suffix == '.json':
                result = json.load(stream)
                if path.name in ('result.json', 'functional-test.json', 'runtime-parity.json'):
                    if not result or not isinstance(result, dict) or result.get('status', 'passed') != 'passed':
                        raise EvidenceError('incomplete proof: ' + str(path))
            os.fsync(stream.fileno())


def _btrfs(path):
    """Optional counters for exactly this mount. The global reserve is not spare space."""
    if not Path('/sys/fs/btrfs').is_dir():
        return {}
    output = partial(subprocess.check_output, text=True, stderr=subprocess.DEVNULL,
                     timeout=5, env=dict(os.environ, LC_ALL='C'))
    try:
        fsid = output(['findmnt', '-rn', '-t', 'btrfs', '-o', 'UUID', '--target', path]).strip()
        allocation = Path('/sys/fs/btrfs') / str(uuid.UUID(fsid)) / 'allocation'
        metadata = allocation / 'metadata'
        pressure = sum(int((metadata / key).read_text()) for key in (
            'bytes_used', 'bytes_reserved', 'bytes_pinned', 'bytes_may_use', 'bytes_readonly'))
        remaining = int((metadata / 'total_bytes').read_text()) - pressure
        if (metadata / 'bytes_zone_unusable').exists():
            remaining -= int((metadata / 'bytes_zone_unusable').read_text())
        reserve = int((allocation / 'global_rsv_size').read_text())
        used = reserve - int((allocation / 'global_rsv_reserved').read_text())
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    result = dict(metadataHeadroom=remaining, globalReserveBytes=reserve, globalReserveUsed=used)
    with suppress(OSError, subprocess.SubprocessError):
        if match := re.search(r'Device unallocated:\s+(\d+)', output(['btrfs', 'filesystem', 'usage', '-b', path])):
            result['unallocatedBytes'] = int(match[1])
    return result


def check_space(path, minimum_bytes=0):
    """Budget this expansion, other planned writes and kernel reservations."""
    reserve = int(os.getenv('CAGE_TEST_RESERVE_BYTES', '0'))
    metadata = int(os.getenv('CAGE_TEST_METADATA_BYTES', '0'))
    if min(minimum_bytes, reserve, metadata) < 0:
        raise ValueError('storage budgets must be nonnegative')
    free = shutil.disk_usage(path).free
    if not free or free < minimum_bytes + reserve:
        raise OSError(errno.ENOSPC, f'{path}: {free} bytes free, need {minimum_bytes} plus {reserve} reserved')
    details = _btrfs(path)
    if details and (details['metadataHeadroom'] < max(1, metadata) or details['globalReserveUsed'] > 0):
        raise OSError(errno.ENOSPC, f'{path}: Btrfs metadata pressure, need {metadata} bytes, observed {details}')
    return dict(freeBefore=free, requiredBytes=minimum_bytes, reservedBytes=reserve,
                requiredMetadataBytes=metadata, **details)


def stop_process(process, *, group=False):
    """Reap one launcher or a command started in its own session."""
    send = partial(os.killpg, process.pid) if group else process.send_signal
    with cleanup(f'stop launcher {process.pid}'):
        if process.poll() is None:
            send(signal.SIGTERM)
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                send(signal.SIGKILL)
                process.wait(timeout=10)


@contextmanager
def qualification(evidence, *required, workspace=None, minimum_bytes=0):
    """Own only newly created scratch. Callers write logs and results directly to evidence."""
    if not __debug__:
        raise RuntimeError('qualification requires Python assertions')
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError('use separate processes for concurrent qualification')
    evidence = real_path(home_path(evidence))
    outer = os.getenv('CAGE_TEST_WORK')
    if outer and evidence.is_relative_to(real_path(outer)):
        raise ValueError('nested evidence would be discarded by parent')
    evidence.mkdir(parents=True, exist_ok=True)
    for name in required:
        path = real_path(evidence / name)
        if not path.is_relative_to(evidence) or path.exists():
            raise ValueError('expected a fresh evidence file: ' + str(path))
    root = real_path(home_path(workspace)) if workspace else None
    parent = root.parent if root else real_path(home_path(os.getenv('CAGE_TEST_SCRATCH', evidence.parent)))
    if parent.is_relative_to(evidence):
        raise ValueError('scratch must be outside evidence')
    parent.mkdir(parents=True, exist_ok=True)
    with (evidence / 'qualification.log').open('x') as log:
        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            budget = check_space(parent, minimum_bytes)
        except (OSError, ValueError) as error:
            _record(log, dict(preflightError=str(error)))
            raise
        free = budget['freeBefore']
        if root:
            root.mkdir(mode=0o700)
        else:
            root = Path(tempfile.mkdtemp(prefix='.cage-proof-', dir=parent))
        work = root / 'work'
        try:
            print(f'Qualification evidence {evidence}, scratch {work}, {free} bytes free', file=sys.stderr)
            work.mkdir(mode=0o700)
            claim = dict(root=str(root), identity=_identity(root), work=_identity(work),
                         evidence=str(evidence), logIdentity=_identity(Path(log.name)), token=uuid.uuid4().hex,
                         keep=os.getenv('CAGE_TEST_KEEP') == '1', **budget,
                         host=platform.node(), architecture=platform.machine(), kernel=platform.release(),
                         pageSize=os.sysconf('SC_PAGE_SIZE'), required=list(required))
            with (root / '.owner').open('x') as owner:
                _record(owner, claim)
            _record(log, claim)
        except BaseException:
            # No consumer has started. Remove only the empty directories we made.
            for remove in ((root / '.owner').unlink, work.rmdir, root.rmdir):
                with suppress(OSError):
                    remove()
            raise
        started = time.monotonic()
        completed = False
        stop = threading.Event()
        low = free

        def sample():
            nonlocal low
            while not stop.wait(0.25):
                with suppress(OSError):
                    low = min(low, shutil.disk_usage(root).free)

        observer = threading.Thread(target=sample)
        pending = None
        try:
            if outer:
                producer = _work_path()
                with _locked_owner(producer, registering=True):
                    pin = producer / ('.consumer-' + claim['token'])
                    pin.symlink_to(root)
                    pending = pin
            with _managed_sigterm(), patch.object(tempfile, 'tempdir', str(work)), patch.dict(
                    os.environ, CAGE_TEST_WORK=str(work), CAGE_TEST_EVIDENCE=str(evidence),
                    CAGE_TEST_SCRATCH=str(parent), CAGE_REVISION_DIR=str(work / 'revisions'), TMPDIR=str(work)):
                observer.start()
                yield work
            completed = True
        finally:
            with cleanup(f'finalize qualification {work}', log=log, unwinding=not completed) as failure:
                try:
                    with _managed_sigterm():
                        _wait_command(log, claim, wait=True)
                finally:
                    stop.set()
                    if observer.is_alive():
                        observer.join()
                _mounted(evidence)
                if failure is None:
                    _validate(evidence, required)
                else:
                    traceback.print_exception(failure, file=log)
                _record(log, dict(status='complete' if failure is None else 'failed'))
                current = shutil.disk_usage(root).free
                _record(log, dict(elapsedSeconds=round(time.monotonic() - started, 3), freeBeforeCleanup=current,
                                  peakFreeDrop=free - min(low, current), evidenceBytes=usage(evidence)))
                if _retire(log, claim, failure=failure) and pending is not None:
                    pending.unlink()


@contextmanager
def podman_image(tag, context):
    """Retire a unique proof export only if Podman still identifies our build."""
    def exists():
        status = subprocess.run(['podman', 'image', 'exists', tag], timeout=30).returncode
        if status not in (0, 1):
            raise RuntimeError('cannot inspect ' + tag)
        return status == 0

    if exists():
        raise RuntimeError('refusing to replace ' + tag)
    try:
        yield
    finally:
        with cleanup(f'retire {tag}'):
            if exists():
                expected = oci_image_id(read_text(context / '.cage-oci-image-id').strip())
                image = inspect_oci_image(tag, engine='podman', timeout=30)
                if not image['success'] or oci_image_id(image['imageId']) != expected:
                    raise RuntimeError('image changed: ' + tag)
                subprocess.run(['podman', 'image', 'rm', '--no-prune', tag], timeout=60, check=True)


def _run(command, evidence):
    with (evidence / 'command.log').open('xb') as output, (evidence / 'command.log').open('rb') as reader:
        # The child inherits this lock even if the parent is killed.
        fcntl.flock(output, fcntl.LOCK_EX | fcntl.LOCK_NB)
        process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT, start_new_session=True,
                                   pass_fds=(output.fileno(),))
        try:
            save_receipt(evidence / 'command-group.json', dict(group=process.pid, log=_identity(Path(output.name))))
            while process.returncode is None:
                with suppress(subprocess.TimeoutExpired):
                    process.wait(timeout=0.5)
                shutil.copyfileobj(reader, sys.stdout.buffer)
                sys.stdout.flush()
            if process.returncode:
                raise SystemExit(process.returncode if process.returncode > 0 else 128 - process.returncode)
        finally:
            stop_process(process, group=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--require', action='append', default=[], metavar='RELATIVE_FILE')
    parser.add_argument('--minimum-bytes', type=int, default=0)
    parser.add_argument('--private-home', action='store_true')
    parser.add_argument('--retire', type=Path, metavar='REVIEWED_EVIDENCE')
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if args.retire:
        if args.command or args.evidence:
            parser.error('retire one reviewed invocation separately')
        recover(args.retire)
        return
    if args.command[:1] != ['--'] or len(args.command) < 2:
        parser.error('expected -- COMMAND ...')
    evidence = args.evidence
    if not evidence:
        base = real_path(home_path(os.getenv('CAGE_TEST_EVIDENCE', 'dist')) / 'qualification')
        base.mkdir(parents=True, exist_ok=True)
        evidence = Path(tempfile.mkdtemp(dir=base))
    with qualification(evidence, 'command-group.json', *args.require, minimum_bytes=args.minimum_bytes) as work:
        if args.private_home:
            from flatpak_consumer import private_home
            private_home(work, runtime=False)
        _run(args.command[1:], Path(os.environ['CAGE_TEST_EVIDENCE']))


if __name__ == '__main__':
    main()
