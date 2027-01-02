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
    return ((path.parts[:2] == ('drive_c', 'windows') or path.parts[:3] == ('pfx', 'drive_c', 'windows'))
            and '..' not in path.parts
            and path.as_posix() == name and path.suffix.lower() in {'.dll', '.exe', '.sys'})


def record_runner_files(prefix, entry, inventory, recovered, documents):
    """Bind reproducible files before the editor opens."""
    if desktop.digest_json(inventory) != entry['identity']['seedDigest']:
        raise StorageError('wrong trial seed inventory')
    marker = real_path(prefix / MARKER)
    if marker.exists():
        raise StorageError('unexpected generation storage receipt')
    owner = prefix.stat()
    files = {}
    for item in inventory:
        name = item['path']
        if item['type'] != 'file' or not _runner_file(name):
            continue
        path = real_path(prefix / name)
        info = path.stat()
        if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == owner.st_dev and info.st_uid == os.getuid():
            files[name] = dict(stat=_token(info), sha256=item['sha256'])
    claim = dict(prefix=entry['prefix'], identity=entry['identity'], inode=owner.st_ino,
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
    owner = prefix.stat()
    if (desktop.digest_json(bound) != entry['storageDigest'] or receipt['prefix'] != name
            or receipt['identity'] != entry['identity'] or receipt['inode'] != owner.st_ino
            or owner.st_dev != root.stat().st_dev
            or read_json(prefix / '.cage-state.json') != entry['identity']):
        raise StorageError('invalid trial storage receipt')
    return receipt


def trial_receipt(entry, previous):
    return dict(candidate=entry["prefix"], identity=entry["identity"], previous=previous,
                runtimeMigration=entry.get("runtimeMigration"), storageDigest=entry["storageDigest"])


def verify_trial(root, entry, previous):
    """Recheck the live candidate before dispatch and promotion, including after the final flush."""
    if read_json(root / "transaction.json") != desktop.generation_transaction(entry, previous, "trial"):
        raise StorageError("changed trial transaction")
    if entry["action"] == "update":
        if read_json(root / "editor-trial.json") != trial_receipt(entry, previous):
            raise StorageError("changed recovery receipt")
        runner_claim(root, entry)


def recovery_state(root, record):
    """An unfinished transaction blocks reuse even before there is editor data."""
    path = real_path(root / "transaction.json")
    tx = read_json(path) if path.exists() else None
    prior = validate_trial(root, record, tx)
    # state.json wins a power cut after promotion but before the status write.
    pending = tx if tx and tx["status"] != "committed" and tx["candidate"] != record["active"] else None
    return pending, prior


def interrupted_trial(root, record):
    return recovery_state(root, record)[1]


def unlaunched(name):
    return re.fullmatch(r"generations/\.unlaunched-[0-9a-f]{32}", name) is not None


def retain_preparation(root, pending, prior):
    """Set aside an unlaunched copy before replacing its transaction. Never delete it."""
    if not pending or pending["status"] != "preparing":
        return
    name = pending["candidate"]
    if prior and name == prior["prefix"]:
        return  # Already published. Follow the ordinary editor recovery chain.
    path = real_path(root / name)
    if path.exists():
        from runtime.shared_flatpak import workspace
        if not path.is_dir():
            raise StorageError("invalid preparation directory")
        with directory_fd(path.parent) as fd:
            workspace.publish(fd, path.name, ".unlaunched-" + path.name)


def validate_trial(root, record, tx):
    path = real_path(root / "editor-trial.json")
    prior = read_json(path) if path.exists() else None
    active = record["active"]
    parent = desktop._generation(record, active)
    if tx is None:
        if prior is not None or record.get("previous"):
            raise StorageError("missing trial transaction")
        return None
    if tx["status"] == "committed":
        if tx != dict(active=active, status="committed"):
            raise StorageError("conflicting committed transaction")
    elif tx["candidate"] == active:
        # The authoritative pointer reached disk before the advisory status.
        if tx != desktop.generation_transaction(parent, record["previous"], "trial"):
            raise StorageError("conflicting promotion")
    elif (tx["status"] not in {"preparing", "trial"} or tx["previous"] != active
          or not re.fullmatch("generations/[0-9a-f]{32}", tx["candidate"])
          or tx["action"] not in {"update", "rollback"}
          or any(tx["candidate"] == e["prefix"] for e in record["generations"])):
        raise StorageError("conflicting trial transaction")
    elif tx["status"] == "trial" and tx["action"] == "update":
        if (not prior or tx["candidate"] != prior["candidate"]
                or tx.get("runtimeMigration") != prior["runtimeMigration"]):
            raise StorageError("missing interrupted trial")
    # Rollbacks have no editor receipt. The last committed update remains
    # the only valid completed trial, even across successive rollbacks.
    entries = record["generations"]
    latest = next((g for g in reversed(entries) if "storageDigest" in g), None)
    if prior is None:
        if latest:
            raise StorageError("missing editor receipt")
        return None
    name = prior.get("candidate")
    if not isinstance(name, str):
        raise StorageError("invalid editor receipt")
    if latest and name == latest["prefix"]:
        if prior != trial_receipt(latest, entries[entries.index(latest) - 1]["prefix"]):
            raise StorageError("unexpected committed trial")
        return None
    if any(entry["prefix"] == name for entry in entries):
        raise StorageError("stale editor receipt")
    if tx["status"] == "committed" or tx["action"] != "update" or tx["candidate"] == active:
        raise StorageError("unmatched editor receipt")
    source = dict(prefix=name, identity=prior["identity"], storageDigest=prior["storageDigest"])
    edge = auth.incoming(parent, source["identity"])
    if prior != trial_receipt(dict(source, runtimeMigration=edge), active):
        raise StorageError("wrong interrupted trial parent")
    runner_claim(root, source)
    return source


def retirement_claims(root, record):
    """Read only obsolete generations and recovered trials bound to committed state."""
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
    return eligible


def retire_runner_files(root, record, lock_fd):
    """Called by the verified, quiescent editor under launch.lock. Never scan for orphans."""
    root = real_path(root)
    if not os.path.samestat(os.fstat(lock_fd), real_path(root / 'launch.lock').stat()):
        raise StorageError('wrong lifecycle lock')
    fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    active = desktop._generation(record, record['active'])
    tx = read_json(root / 'transaction.json')
    if (record != desktop._read_generations(root)
            or any(real_path(root / p).exists() for p in ('work.json', 'origin.pending', 'prefix.partial'))
            or tx not in (dict(active=record['active'], status='committed'),
                          desktop.generation_transaction(active, record['previous'], 'trial'))):
        raise StorageError('incomplete or changed transaction')
    if validate_trial(root, record, tx) is not None:
        raise StorageError('recovery still pending')
    removed = 0
    for name, claim in retirement_claims(root, record).items():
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
                if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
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
