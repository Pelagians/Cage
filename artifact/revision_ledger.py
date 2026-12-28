"""Plan and publish app revisions on a dedicated Git branch without a checkout."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess

from artifact.revisions import _counter, identity, next_counter, revision_fields
from runtime.desktop_launch import DesktopError


PLAN = "cage.revision-plan/v1"
LEDGER = "cage.revision-ledger/v1"
DEFAULT_BRANCH = "cage-revisions"


def _branch(name):
    if not isinstance(name, str) or not re.fullmatch(r"cage-revisions(?:-[A-Za-z0-9_-]+)?", name):
        raise DesktopError("expected a dedicated cage-revisions or cage-revisions-* branch")
    return "refs/heads/" + name


def _git(*args, data=None, missing=False):
    try:
        proc = subprocess.run(["git", *args], input=data, capture_output=True, text=True, timeout=90)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopError(f"git {args[0]} unavailable or timed out") from exc
    if missing and proc.returncode == 2:  # ls-remote --exit-code with no matching ref
        return None
    if proc.returncode:
        raise DesktopError(f"git {args[0]} failed ({proc.returncode}), check access or re-plan")
    return proc.stdout


def _encode(value):
    return json.dumps(value, sort_keys=True, indent=2) + "\n"


def _read(remote, branch, *, initialize):
    ref = _branch(branch)
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", remote):
        raise DesktopError("expected the name of a configured Git remote")
    url = _git("remote", "get-url", remote)
    if _git("remote", "get-url", "--push", "--all", remote) != url:
        raise DesktopError("the revision ledger requires a single matching fetch and push URL")
    row = _git("ls-remote", "--exit-code", "--refs", remote, ref, missing=True)
    if row is None:
        if initialize:
            if _git("for-each-ref", "--format=%(refname)", f"refs/remotes/{remote}/{branch}"):
                raise DesktopError("previously observed revision ledger is missing, restore it before publishing")
            return None, {}
        raise DesktopError("missing revision ledger, use --initialize only for a new publisher")
    commit, actual = row.strip().split()
    if actual != ref or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
        raise DesktopError("unexpected Git revision ledger ref")
    _git("fetch", "--no-tags", "--no-recurse-submodules", "--no-write-fetch-head", remote, commit)
    tree = _git("ls-tree", "--full-tree", commit)
    if not re.fullmatch(r"100644 blob [0-9a-f]+\tledger\.json\n", tree):
        raise DesktopError("expected a dedicated revision ledger tree")
    # Reject a well-formed replacement which lost or renumbered a record.
    parent = _git("show", "-s", "--format=%P", commit).strip()
    if " " in parent:
        raise DesktopError("expected linear revision ledger history")
    records = _records(commit)
    previous = _records(parent) if parent else {}
    if (previous.keys() - records.keys() or any(
            next_counter(previous.get(key), value["inputsSha256"]) != value for key, value in records.items())):
        raise DesktopError("missing or reset Git revision counter")
    return commit, records


def _records(commit):
    contents = _git("show", commit + ":ledger.json")
    try:
        ledger = json.loads(contents)
        records = ledger["records"]
        if (not isinstance(records, dict) or not records
                or contents != _encode(dict(schemaVersion=LEDGER, records=records))):
            raise ValueError()
        for key, counter in records.items():
            if (not re.fullmatch("[0-9a-f]{64}", key) or not isinstance(counter, dict)
                    or set(counter) != {"appRevision", "inputsSha256"}):
                raise ValueError()
            _counter(counter)
    except (ValueError, TypeError, KeyError, RecursionError) as exc:
        raise DesktopError("invalid Git revision ledger, refusing to reset counters") from exc
    return records


def read_plan():
    from artifact.storage import StorageError, read_json
    path = Path(os.environ["CAGE_REVISION_PLAN"])
    if not path.is_absolute():
        raise DesktopError("CAGE_REVISION_PLAN must be an absolute file path")
    try:
        return read_json(path)
    except (OSError, StorageError, TypeError, ValueError) as exc:
        raise DesktopError(f"invalid CAGE_REVISION_PLAN: {exc}") from exc


def validate_plan(plan, key, fingerprint):
    """Builders need only this small public record, never Git credentials."""
    if (not isinstance(plan, dict)
            or set(plan) != {"schemaVersion", "branch", "baseCommit", "key", "appRevision", "inputsSha256"}
            or plan["schemaVersion"] != PLAN or plan["key"] != key or plan["inputsSha256"] != fingerprint
            or (plan["baseCommit"] is not None and (not isinstance(plan["baseCommit"], str)
                or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", plan["baseCommit"])))):
        raise DesktopError("revision plan does not match the resolved recipe")
    _branch(plan["branch"])
    counter = revision_fields(plan)
    if plan["baseCommit"] is None and counter["appRevision"] != 1:
        raise DesktopError("a new revision ledger must start at revision 1")
    return counter


def plan(manifest, *, remote="origin", branch=DEFAULT_BRANCH, initialize=False):
    key, fingerprint = identity(manifest)
    base, records = _read(remote, branch, initialize=initialize)
    return dict(schemaVersion=PLAN, branch=branch, baseCommit=base, key=key,
                **next_counter(records.get(key), fingerprint))


def publish(manifest, proposal, *, remote="origin", branch=DEFAULT_BRANCH):
    """Publish after qualification. A stale or conflicting writer must re-plan."""
    key, fingerprint = identity(manifest)
    counter = validate_plan(proposal, key, fingerprint)
    if proposal["branch"] != branch:
        raise DesktopError("revision plan belongs to a different branch")
    base, records = _read(remote, branch, initialize=proposal["baseCommit"] is None)
    if records.get(key) == counter:
        return dict(counter, commit=base, changed=False)
    if base != proposal["baseCommit"] or next_counter(records.get(key), fingerprint) != counter:
        raise DesktopError("stale or invalid revision plan, re-plan before publishing")
    records[key] = counter
    blob = _git("hash-object", "-w", "--stdin", data=_encode(dict(schemaVersion=LEDGER, records=records))).strip()
    tree = _git("mktree", data=f"100644 blob {blob}\tledger.json\n").strip()
    commit = _git("-c", "user.name=Cage revision ledger", "-c", "user.email=ledger@cage.invalid",
                  "commit-tree", tree, *(["-p", base] if base else []),
                  "-m", f"Record app revision {counter['appRevision']} for {key}").strip()
    ref = _branch(branch)
    # Only a child of the observed tip (or the first root) is ever pushed.
    # Compare and swap even for branch creation or concurrent deletion.
    _git("push", "--no-follow-tags", "--recurse-submodules=no",
         f"--force-with-lease={ref}:{base or ''}", remote, f"{commit}:{ref}")
    return dict(counter, commit=commit, changed=True)
