"""GitHub runner adapter for the same revision ledger used by the Cage CLI."""
import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

# Both runner entry points and the generated CLI run under python3 -I.
# Resolve Cage and its qualified catalog from the Action, never the caller.
ACTION = Path(__file__).resolve()
sys.path.insert(0, str(ACTION.parents[3]))
if sys.version_info < (3, 11):
    sys.exit("Cage requires Python 3.11 or newer")

from artifact import revision_ledger as ledger
from artifact.revisions import build_receipt
from core.manifest import load_manifest
from runtime.desktop_launch import DesktopError


def emit(file, line):
    if "\r" in line or "\n" in line:
        raise ValueError("invalid multiline runner command")
    with open(os.environ["GITHUB_" + file], "a") as stream:
        print(line, file=stream)


def can_publish():
    return os.environ["GITHUB_EVENT_NAME"] in ("push", "workflow_dispatch", "schedule", "release")


def publish(manifest, plan, remote, branch):
    if not can_publish():
        raise ValueError("publish only on trusted push, workflow_dispatch, schedule or release events")
    result = ledger.publish(manifest, plan, remote=remote, branch=branch)
    print(json.dumps(result, sort_keys=True))
    return result


def prepare_build(plan, receipt):
    directory = Path(tempfile.mkdtemp(prefix="cage-", dir=os.environ["RUNNER_TEMP"])).resolve()
    path = directory / "plan.json"
    path.write_text(json.dumps(plan))
    command = shlex.join([sys.executable, "-I", str(ACTION), "cli"])
    cli = directory / "cage"
    cli.write_text(f'#!/bin/sh\nexec {command} "$@"\n')
    cli.chmod(0o700)
    emit("PATH", str(directory))
    emit("ENV", f"CAGE_REVISION_PLAN={path}")
    built = str(path) + ".built" if receipt else ""
    emit("ENV", f"CAGE_REVISION_RECEIPT={built}")
    return built


def main():
    env = os.environ
    workspace = Path(env["GITHUB_WORKSPACE"]).resolve()
    checkout = (workspace / env.get("INPUT_WORKING-DIRECTORY", ".")).resolve()
    if not checkout.is_relative_to(workspace):
        raise ValueError("working-directory must be inside GITHUB_WORKSPACE")
    os.chdir(checkout)
    recipe = Path(env["INPUT_RECIPE"]).absolute()
    manifest = load_manifest(recipe)
    mode = env.get("INPUT_MODE", "auto")
    branch = env.get("INPUT_BRANCH", ledger.DEFAULT_BRANCH)
    remote = env.get("INPUT_REMOTE", "origin")
    raw = env.get("INPUT_PLAN", "")
    initialize = env.get("INPUT_INITIALIZE", "false").lower()
    if initialize not in ("true", "false"):
        raise ValueError("initialize must be true or false")
    if mode in ("plan", "auto"):
        if raw:
            raise ValueError("plan input requires apply or publish mode")
        plan = ledger.plan(manifest, remote=remote, branch=branch, initialize=initialize == "true")
    elif mode in ("apply", "publish"):
        if not raw:
            raise ValueError(f"{mode} requires the original plan")
        plan = json.loads(raw)
        if mode == "apply":
            ledger.validate_plan(plan, *ledger.identity(manifest))
            if plan["branch"] != branch:
                raise ValueError("revision plan belongs to a different branch")
        else:
            result = publish(manifest, plan, remote, branch)
            emit("OUTPUT", "commit=" + result["commit"])
            emit("OUTPUT", "changed=" + json.dumps(result["changed"]))
    else:
        raise ValueError("expected auto, plan, apply or publish mode")
    encoded = json.dumps(plan, sort_keys=True, separators=(",", ":"))
    if mode != "publish":
        print(encoded)
    emit("OUTPUT", "plan=" + encoded)
    emit("OUTPUT", f"revision={plan['appRevision']}")
    emit("OUTPUT", "inputs-sha256=" + plan["inputsSha256"])
    if mode in ("auto", "apply"):
        receipt = prepare_build(plan, mode == "auto" and can_publish())
        if receipt:
            pending = dict(checkout=str(checkout), recipe=str(recipe), receipt=receipt,
                           plan=plan, remote=remote, branch=branch)
            emit("STATE", "pending=" + json.dumps(pending))
        elif mode == "auto":
            print("Read-only event. Skipping Git publication.")


def post():
    pending = json.loads(os.environ["STATE_pending"])
    os.chdir(pending["checkout"])
    plan = pending["plan"]
    path = Path(pending["receipt"])
    if (path.is_symlink() or not path.is_file()
            or json.loads(path.read_text()) != build_receipt(plan, path)):
        raise ValueError("no successful Cage build matching this plan, refusing to publish")
    publish(load_manifest(Path(pending["recipe"])), plan, pending["remote"], pending["branch"])


if __name__ == "__main__":
    if sys.argv[1] == "cli":
        from cage.cli import main as cli
        sys.exit(cli(sys.argv[2:]))
    try:
        {"main": main, "post": post}[sys.argv[1]]()
    except (OSError, ValueError, KeyError, TypeError, DesktopError) as exc:
        sys.exit(f"Cage revisions: {exc}")
