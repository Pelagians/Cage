#!/usr/bin/env python3
"""Retain a damaged worker cache entry before requalifying its exact key."""
import argparse
import json
import os
from pathlib import Path
from uuid import uuid4

from artifact.storage import build_lock, real_path
from foundations.cfw import cache
from foundations.mono.producer import plan
from foundations.runner_contracts import promoted_definitions
from foundations.cfw.identity import definitions


def prepare(index, root, key):
    approved = [plan(row) for row in definitions() + promoted_definitions()]
    requested, = index["foundations"]
    if not cache.SHA256.fullmatch(key) or requested["constructionSha256"] != key or requested not in approved:
        raise ValueError("cache recovery requires an installed exact Mono construction definition")
    construction = {name: value for name, value in requested.items()
                    if name not in {"constructionSha256", "requiredProofs", "dependencies"}}
    root = cache.root_path(root)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    entry = real_path(root / key)
    with build_lock(entry):
        if not entry.exists():
            return {"status": "missing", "constructionSha256": key}
        # A valid entry is immutable. Keep undiagnosable OS errors and unsafe
        # paths blocked; only an owned directory with invalid proof is retained.
        if not entry.is_dir() or entry.stat().st_uid != os.getuid():
            raise ValueError("unexpected cache entry type or ownership; retained in place")
        try:
            cache.read_verified(entry, construction=construction)
        except (FileNotFoundError, ValueError, TypeError, KeyError) as exc:
            retained = root / f".damaged-{key}-{uuid4().hex}"
            entry.rename(retained)
            cache._sync_directory(root)
            return {"status": "retained-damaged", "constructionSha256": key,
                    "retained": str(retained), "reason": str(exc)}
        return {"status": "verified", "constructionSha256": key}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("construction_index", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("construction_sha256")
    args = parser.parse_args()
    print(json.dumps(prepare(json.loads(args.construction_index.read_bytes()), args.cache,
                             args.construction_sha256), sort_keys=True))
