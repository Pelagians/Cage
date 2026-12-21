"""Shared Flatpak retention policy. File identity checks belong to artifact.storage."""
import fcntl
import os
from pathlib import Path
import re
import stat

from artifact.storage import MARKER, StorageError, _entry, _token, directory_fd, read_json, real_path
from runtime import desktop_launch as desktop
from runtime.shared_flatpak import authorization as auth


def _runner_file(name):
    path = Path(name)
    return (path.parts[:2] == ('drive_c', 'windows') and '..' not in path.parts
            and path.as_posix() == name and path.suffix.lower() in {'.dll', '.exe', '.sys'})


def record_runner_files(prefix, entry, inventory, recovered, documents):
    """Bind reproducible files before the editor opens."""
    if desktop.digest_json(inventory) != entry['identity']['seedDigest']:
        raise StorageError('wrong trial seed inventory')
    marker = real_path(prefix / MARKER)
    if marker.exists():
        raise StorageError('unexpected generation storage receipt')
    files = {}
    for item in inventory:
        name = item['path']
        if item['type'] != 'file' or not _runner_file(name):
            continue
        path = real_path(prefix / name)
        info = path.stat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == prefix.stat().st_dev:
            files[name] = dict(stat=_token(info), sha256=item['sha256'])
    claim = dict(prefix=entry['prefix'], identity=entry['identity'], inode=prefix.stat().st_ino,
                 recovered=recovered, documents=documents, filesDigest=desktop.digest_json(files))
    # Commit to the file list separately. Once its deletion authority is
    # spent, the recovery chain and the generation record need no rewrite.
    desktop._write_state_record(marker, dict(claim, files=files))
    entry['storageDigest'] = desktop.digest_json(claim)


def runner_claim(root, entry, *, allow_retired=False):
    name = entry['prefix']
    if not re.fullmatch('generations/[a-f0-9]{32}', name):
        raise StorageError('invalid trial path')
    prefix = real_path(root / name)
    receipt = read_json(prefix / MARKER)
    if not allow_retired and 'files' not in receipt:
        raise StorageError('retired generation is still required')
    bound = receipt
    if 'filesDigest' in receipt:
        bound = {k: v for k, v in receipt.items() if k != 'files'}
        if 'files' in receipt and desktop.digest_json(receipt['files']) != receipt['filesDigest']:
            raise StorageError('invalid runner file list')
    if (desktop.digest_json(bound) != entry['storageDigest'] or receipt['prefix'] != name
            or receipt['identity'] != entry['identity'] or receipt['inode'] != prefix.stat().st_ino
            or prefix.stat().st_dev != root.stat().st_dev
            or read_json(prefix / '.cage-state.json') != entry['identity']):
        raise StorageError('invalid trial storage receipt')
    return receipt


def retire_runner_files(root, record, lock_fd):
    """Called by the verified, quiescent editor under launch.lock. Never scan for orphans."""
    root = real_path(root)
    if not os.path.samestat(os.fstat(lock_fd), real_path(root / 'launch.lock').stat()):
        raise StorageError('wrong lifecycle lock')
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    if (record != desktop._read_generations(root)
            or any(real_path(root / p).exists() for p in ('work.json', 'origin.pending', 'prefix.partial'))
            or read_json(root / 'transaction.json') != dict(active=record['active'], status='committed')):
        raise StorageError('incomplete or changed transaction')
    active = desktop._generation(record, record['active'])
    trial = read_json(root / 'editor-trial.json')
    if trial != dict(candidate=record['active'], identity=active['identity'], previous=record['previous'],
                     runtimeMigration=active.get('runtimeMigration'), storageDigest=active['storageDigest']):
        raise StorageError('recovery still pending')
    # All logical parents can still be selected by consecutive rollback.
    protected = {g['prefix'] for g in auth.lineage(record)} | {record['previous'], 'prefix'}
    known = {g['prefix'] for g in record['generations']}
    eligible = {}
    for generation in record['generations']:
        if 'storageDigest' not in generation:
            continue
        obsolete = generation['prefix'] not in protected
        claim = runner_claim(root, generation, allow_retired=obsolete)
        if obsolete:
            eligible[generation['prefix']] = claim
        while claim['recovered']:
            source = claim['recovered']
            name = source['prefix']
            if name in known or name in eligible:
                raise StorageError('ambiguous recovery reference')
            claim = runner_claim(root, source, allow_retired=True)
            eligible[name] = claim
    removed = 0
    for name, claim in eligible.items():
        prefix = root / name
        if 'files' not in claim or os.path.lexists(prefix / '.cage-keep'):
            continue
        parents = set()
        for relative, expected in claim['files'].items():
            if not _runner_file(relative):
                raise StorageError('unexpected retirement path')
            path = prefix / relative
            parents.add(path.parent)
            with directory_fd(path.parent) as parent:
                try:
                    info = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    continue  # Resumable after an interrupted unlink.
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                        or _token(info) != expected['stat'] or _entry(parent, path.name) != expected):
                    continue
                os.unlink(path.name, dir_fd=parent)
                removed += 1
        # Old receipts commit to the entire list and must stay intact.
        # Never reconsider changed or linked leftovers for later deletion.
        if 'filesDigest' in claim:
            for directory in parents:
                with directory_fd(directory) as parent:
                    os.fsync(parent)
            marker = real_path(prefix / MARKER)
            if marker.stat().st_nlink != 1 or read_json(marker) != claim:
                raise StorageError('changed storage receipt')
            del claim['files']
            desktop._write_state_record(marker, claim)
    return removed
