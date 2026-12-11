"""Private native entries using Cage's storage lock, path and durability primitives."""

import json
import os
from pathlib import Path
import shutil
import stat
import time
from uuid import uuid4

from artifact.storage import build_lock, read_json, real_path
from foundations.cfw.cache import _sync_directory, asset
from foundations.cfw.identity import digest
from foundations.cfw.producer import recover
from foundations.desktop_mono import construct, native_construction, verify_seed_receipt
from runtime.desktop_launch import DesktopError, _flush_tree, digest_json, verify_inventory


EVIDENCE = ("proofs.json", "provision.log", "qualification.log", "provision-stages.tsv")


def private_directory(path):
    path = real_path(path)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise DesktopError(f"native foundation directory must be owned and mode 0700: {path}")
    return path


def read_entry(entry, definition):
    entry = private_directory(entry)
    record = read_json(asset(entry, "seal.json"))
    receipt = record["producer"]
    if (record["schemaVersion"] != "cage.desktop-mono-cache/v1" or record["construction"] != definition
            or entry.name != digest_json(definition) or set(record["evidence"]) != set(EVIDENCE)):
        raise DesktopError("native foundation seal does not match the requested construction")
    verify_seed_receipt(receipt, definition)
    for name, sha in record["evidence"].items():
        if digest(asset(entry / "evidence", name)) != sha:
            raise DesktopError(f"native foundation evidence changed: {name}")
    if read_json(asset(entry / "evidence", "proofs.json")) != {
        key: value for key, value in receipt["proofs"].items() if key != "wineIdentity"
    }:
        raise DesktopError("native foundation producer proof does not match its seal")
    verify_inventory(entry / "seed", receipt["inventory"])
    return receipt


def ensure(root, target, format, *, store, inputs, commits, timeout):
    root = real_path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    private_directory(root)
    definition = native_construction(target, format)
    key = digest_json(definition)
    entry, pending = root / key, root / f".pending-{key}"
    started = time.monotonic()
    if entry.exists() or entry.is_symlink():
        receipt = read_entry(entry, definition)
        return entry / "seed", receipt, {"status": "cache-hit", "verificationSeconds": time.monotonic() - started}
    with build_lock(entry, wait_seconds=timeout):
        waited = time.monotonic() - started
        if not entry.exists() and not entry.is_symlink():
            if pending.exists() or pending.is_symlink():
                private_directory(pending)
                previous = pending / "work/producer"
                if (previous / "producer-container").exists():
                    recover(previous)
                pending.rename(root / f".interrupted-{key}-{uuid4().hex}")
            pending.mkdir(mode=0o700)
            work = pending / "work"
            receipt = construct(work, store, inputs, offline=True, timeout=timeout,
                                target=target, format=format, commits=commits)
            sealed = pending / key
            sealed.mkdir(mode=0o700)
            evidence = sealed / "evidence"
            evidence.mkdir(mode=0o700)
            for name in EVIDENCE:
                shutil.copyfile(work / "producer" / name, evidence / name)
            (work / "producer/prefix").rename(sealed / "seed")
            (sealed / "seal.json").write_text(json.dumps({
                "schemaVersion": "cage.desktop-mono-cache/v1",
                "construction": definition,
                "producer": receipt,
                "evidence": {name: digest(asset(evidence, name)) for name in EVIDENCE},
            }, sort_keys=True))
            verification = time.monotonic()
            receipt = read_entry(sealed, definition)
            _flush_tree(sealed)
            sealed.rename(entry)
            _sync_directory(root)
            shutil.rmtree(pending)
            return entry / "seed", receipt, {"status": "constructed", "constructionSeconds": verification - started,
                                            "sealSeconds": time.monotonic() - verification, "cacheLockSeconds": waited}
        verification = time.monotonic()
        receipt = read_entry(entry, definition)
        return entry / "seed", receipt, {"status": "cache-hit", "cacheLockSeconds": waited,
                                        "verificationSeconds": time.monotonic() - verification}
