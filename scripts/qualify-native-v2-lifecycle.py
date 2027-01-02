#!/usr/bin/env python3
"""Exercise an exact signed native Mono pair on a disposable managed desktop."""

import argparse
import os
from pathlib import Path
import subprocess
import sys

from artifact import managed_launch, releases
from runtime.desktop_launch import _real_path, state_info, validate_runtime_update

sys.path.append(str(Path(__file__).resolve().parent))
from flatpak_consumer import install_pinned_platform, private_home
from qualification import qualification, save_receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--key", required=True, type=Path)
    parser.add_argument("--format", choices=("flatpak", "appimage"), required=True)
    parser.add_argument("--work", required=True, type=Path)
    parser.add_argument("--settings", required=True, help="Disposable existing settings file inside the prefix")
    parser.add_argument("--document", required=True, help="Disposable existing document inside the prefix")
    args = parser.parse_args()
    args.work.mkdir(mode=0o700)
    with qualification(args.work, "result.json") as work:
        exercise(args, work)


def exercise(args, work):
    producer = os.environ.get("FLATPAK_USER_DIR")
    private_home(work, runtime=False)
    cache = work / "cache"
    old, new = (releases.fetch_release(path, args.key, args.format, cache=cache)
                for path in (args.previous.resolve(), args.candidate.resolve()))
    validate_runtime_update(old["entry"]["plan"], new["entry"]["plan"])
    if args.format == "flatpak":
        install_pinned_platform(work, producer, old["entry"]["plan"]["target"])
    app = old["manifest"]["application"]["id"]
    root = managed_launch.state_root({}, old)
    if root.exists() or root.is_symlink():
        raise ValueError("use a new app ID and fresh disposable desktop state")

    def operation(verb, target, *extra):
        path = args.work / f"{verb}-{len(list(args.work.glob(verb + '-*.json')))}.json"
        with path.open("x") as out, path.with_suffix(".log").open("x") as err:
            subprocess.run([sys.executable, "-m", "cage", "release", verb, str(target),
                            "--key", str(args.key), "--format", args.format, "--cache-dir", str(cache), *extra],
                           stdin=subprocess.DEVNULL, stdout=out, stderr=err, check=True, timeout=600)

    def generation(release):
        identity = release["entry"]["identity"]
        state = state_info(root, identity)["state"]
        if state is None:
            raise ValueError("managed launcher did not commit application state")
        active = next(row for row in state["generations"] if row["prefix"] == state["active"])
        if active["identity"] != identity:
            raise ValueError("active generation has the wrong exact release identity")
        return root / state["active"]

    accept = old["entry"]["plan"]["capabilities"]["contractDigest"]
    operation("install", args.previous, "--accept-permissions", accept)
    operation("run", app)
    original = generation(old)
    hashes = {}
    for relative in (args.settings, args.document):
        path = _real_path(original, relative)
        if not path.is_file() or not path.is_relative_to(original) or not relative.startswith("drive_c/users/"):
            raise ValueError("probe paths must be existing data in the new disposable Wine user's profile")
        hashes[relative] = releases.hash_file(path)
    operation("run", app)
    if generation(old) != original:
        raise ValueError("restart replaced the original managed generation")
    operation("update", args.candidate, "--accept-permissions", accept)
    updated = generation(new)
    if updated == original or any(releases.hash_file(_real_path(updated, path)) != value for path, value in hashes.items()):
        raise ValueError("updated generation did not preserve the exact settings and document")
    operation("run", app)
    if generation(new) != updated:
        raise ValueError("updated relaunch did not reuse its committed generation")
    operation("rollback", app)
    if generation(old) != original:
        raise ValueError("rollback did not reselect the exact original generation")
    operation("run", app)
    if generation(old) != original or any(
            releases.hash_file(_real_path(original, path)) != value for path, value in hashes.items()):
        raise ValueError("rolled-back launch did not preserve the original data")
    save_receipt(args.work / "result.json", {
        "host": os.uname().release, "format": args.format, "application": app,
        "previousReleaseSha256": old["digest"], "updatedReleaseSha256": new["digest"],
        "previousPackageSha256": old["entry"]["package"]["sha256"],
        "updatedPackageSha256": new["entry"]["package"]["sha256"],
        "previousState": old["entry"]["identity"], "updatedState": new["entry"]["identity"],
        "settingsAndDocuments": hashes, "updatedLaunch": True, "exactRollback": True,
    })


if __name__ == "__main__":
    main()
