#!/usr/bin/env python3
"""Exercise an exact local V2 export using the installed Cage managed adapter."""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from artifact import capability_runtime, managed_launch, releases
from runtime.desktop_launch import copy_file, digest_json, inventory_tree, plan_identity, state_info, verify_inventory

sys.path.append(str(Path(__file__).resolve().parent))
from flatpak_consumer import desktop_candidate, install_pinned_platform, private_home, private_profile
from qualification import EvidenceError, qualification, save_copy, save_receipt


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args):
    return subprocess.check_output(args, text=True, timeout=600).strip()


def admission():
    os_release = Path("/etc/os-release").read_text().replace('"', "").splitlines()
    require({"ID=ubuntu", "VERSION_ID=24.04"} <= set(os_release)
            and os.getuid() != 0 and os.uname().machine == "x86_64",
            "requires an authorized, non-root x86_64 Ubuntu 24.04 guest")
    require(Path("/sys/module/apparmor/parameters/enabled").read_text().strip() == "Y"
            and command("sysctl", "-n", "kernel.apparmor_restrict_unprivileged_userns") == "1",
            "requires active AppArmor and the global unprivileged-userns restriction")


def ci_admission(allow_private_ci, environment):
    if environment.get("GITHUB_ACTIONS") != "true":
        return
    require(allow_private_ci and environment.get("GITHUB_REF_PROTECTED") == "true"
            and environment.get("GITHUB_EVENT_NAME") == "workflow_dispatch",
            "exact private Mono inputs require an approved protected manual CI run")
    event = json.loads(Path(environment["GITHUB_EVENT_PATH"]).read_bytes())
    require(event.get("repository", {}).get("private") is True,
            "exact private Mono inputs require private CI logs and storage")


@contextmanager
def native_only(work=None):
    """Prove native execution does not need an engine, even on preloaded VMs."""
    original_path = os.environ.get("PATH", os.defpath)
    with tempfile.TemporaryDirectory(dir=work, prefix="cage-no-engine-") as directory:
        tools = Path(directory)
        attempts = tools / "invoked"
        for name in ("docker", "podman"):
            blocker = tools / name
            blocker.write_text('#!/bin/sh\ntouch "$(dirname "$0")/invoked"\nexit 126\n')
            blocker.chmod(0o700)
        os.environ["PATH"] = str(tools) + os.pathsep + original_path
        try:
            yield
        finally:
            os.environ["PATH"] = original_path
            if attempts.exists():
                message = "a container engine was invoked by the native consumer"
                if sys.exception() is None:
                    raise ValueError(message)
                sys.exception().add_note(message)


def verified_inputs(args):
    require(releases.hash_file(args.receipt) == args.receipt_sha256, "unexpected export receipt")
    receipt = json.loads(args.receipt.read_bytes())
    plan = receipt["plan"]
    require(receipt["sha256"] == args.sha256 == releases.hash_file(args.package)
            and receipt["bytes"] == args.package.stat().st_size, "unexpected archive")
    kind = plan["format"]
    require(kind in ("appimage", "flatpak"), "unsupported qualification format")
    require(plan["state"]["managerVersion"] == 2 and
            plan["foundation"]["construction"]["schemaVersion"] == "cage.desktop-mono-construction/v2",
            "requires a native Mono V2 archive")
    require(plan["launch"]["args"] == ["/d", "/c", r"C:\CageWorkloads\run.cmd"],
            "archive must contain the reviewed workload launcher")
    return desktop_candidate(args.package, receipt, plan["desktop"]["id"])


def verify_checkout(tree, plan):
    require(json.loads((tree / "desktop.json").read_bytes()) == plan, "wrong embedded export plan")
    require(digest_json(json.loads((tree / "manifest.cage.json").read_bytes())) == plan["sourceManifestDigest"],
            "wrong embedded recipe")
    inventory = json.loads((tree / "seed-inventory.json").read_bytes())
    require(digest_json(inventory) == plan["seedDigest"], "wrong seed inventory")
    verify_inventory(tree / "seed", inventory)


def workload_receipts(prefix):
    drive = prefix / "drive_c"
    root = drive / "CageArchiveReceipts"
    archive = root / "archive.7z"
    command("7zz", "t", str(archive))
    expected = b"Cage Wine Mono, Chocolatey and 7-Zip\nIndependent receipt payload: 26.6.0\n"
    actual = subprocess.check_output(["7zz", "x", "-so", str(archive), "input.txt"], timeout=30)
    require(actual == expected, "unexpected independently extracted 7-Zip content")
    paths = [archive]
    for name, content in (
        ("CageJqReceipts/jq.json", b'{"words":"Mono Chocolatey","sum":13}\n'),
        ("CageEditorReceipts/proof.txt", b"Cage Notepad++ 8.8.7 document\r\n"),
    ):
        path = drive / name
        require(path.read_bytes() == content, f"unexpected workload receipt: {name}")
        paths.append(path)
    return {str(path.relative_to(drive)): releases.hash_file(path) for path in paths}


def exercise_instance(release, work, evidence, selector, accepted, mode):
    sandbox = work / selector
    sandbox.mkdir(mode=0o700)
    private_profile(sandbox)
    entry = release["entry"]
    plan = entry["plan"]
    root = managed_launch.state_root({}, release)
    identity = plan_identity(plan)
    require(not root.exists(), "expected fresh writable state")
    policy = capability_runtime.prepare(release, sandbox / "ledger", accepted=accepted)
    require(policy["capabilities"]["networkScope"] == "private" and
            not capability_runtime.grants(policy["capabilities"], "filesystem"),
            "unexpected network or host filesystem grants")
    observations = []
    for attempt in range(2 if selector == "first-instance" else 1):
        if attempt:
            # The fixture edits this document afresh on every invocation.
            # Check the previously saved bytes before giving it control again.
            saved = work / observations[0]["prefix"] / "drive_c/CageEditor/document.txt"
            require(releases.hash_file(saved) == observations[0]["receipts"]["CageEditorReceipts/proof.txt"],
                    "previously saved document did not persist to restart")
        managed_launch.launch({}, release, work / "adapter", sandbox / "ledger", accepted=accepted,
                              appimage_mode=mode)
        info = state_info(root, identity)["state"]
        require(info is not None, "state was not materialized")
        active = next(row for row in info["generations"] if row["prefix"] == info["active"])
        require(active["identity"] == identity, "launch did not use the exact state identity")
        prefix = root / info["active"]
        receipts = workload_receipts(prefix)
        for filename, digest in receipts.items():
            retained = evidence / selector / str(attempt) / filename
            save_copy(prefix / "drive_c" / filename, retained)
            if releases.hash_file(retained) != digest:
                raise EvidenceError("saved workload receipt changed")
        generation = str(prefix.relative_to(work))
        marker = prefix / "drive_c" / "cage-qualification-marker.txt"
        if attempt:
            require(marker.read_text() == selector and observations[0]["prefix"] == generation,
                    "restart did not reuse the same writable generation")
            require(receipts == observations[0]["receipts"], "restart workload receipts changed")
        else:
            require(not marker.exists(), "fresh state contains another instance's data")
            marker.write_text(selector)
            if selector == "first-instance":
                for filename in receipts:
                    (prefix / "drive_c" / filename).unlink()
        observations.append({"prefix": generation, "receipts": receipts, "receiptsRoot": f"{selector}/{attempt}"})
    return {"observations": observations, "policy": policy}


def qualify(args, release, work):
    entry = release["entry"]
    plan = entry["plan"]
    app = plan["desktop"]["id"]
    kind = plan["format"]
    require(args.appimage_mode == "extract" or kind == "appimage", "FUSE requires an AppImage input")
    accepted = plan["capabilities"]["contractDigest"]
    if kind == "flatpak":
        install_pinned_platform(work, args.flatpak_store, plan["target"])
        require(not command("flatpak", "list", "--user", "--app", "--columns=application"),
                "private Flatpak installation unexpectedly contains an app")
        command("flatpak", "install", "--user", "--noninteractive", "--assumeyes", "--no-deps",
                "--no-related", "--bundle", str(args.package))
        require(command("flatpak", "info", "--user", "--show-commit", app) == entry["flatpakCommit"],
                "wrong installed Flatpak commit")
        checkout = Path(command("flatpak", "info", "--user", "--show-location", app)) / "files"
        tree = checkout / "share/cage" / app
    else:
        checkout = managed_launch.import_appimage(release, work / "adapter")
        tree = checkout / "usr/share/cage" / app
    verify_checkout(tree, plan)
    # Flatpak runtime aliases can point to /app, which is inside Flatpak's
    # sandbox but outside this host checkout. For the mutation comparison,
    # record link targets without resolving them against the host. The
    # installed commit and seed above still undergo their exact checks.
    before = digest_json(inventory_tree(checkout, state_snapshot=kind == "flatpak"))
    results = [exercise_instance(release, work, args.work, name, accepted, args.appimage_mode)
               for name in ("first-instance", "isolated-instance")]
    require(before == digest_json(inventory_tree(checkout, state_snapshot=kind == "flatpak")),
            "installed payload changed")
    verify_checkout(tree, plan)
    require(releases.hash_file(args.package) == args.sha256, "archive changed")
    tamper_refused = None
    if kind == "appimage":
        folder = work / "tamper"
        folder.mkdir(mode=0o700)
        damaged = copy_file(args.package, folder / args.package.name)
        damaged.chmod(0o600)
        with damaged.open("r+b") as handle:
            handle.write(b"\0")
        try:
            tampered = {**release, "directory": str(folder)}
            if args.appimage_mode == "fuse":
                with managed_launch.mount_appimage(tampered):
                    pass
            else:
                managed_launch.import_appimage(tampered, work / "adapter")
        except releases.ReleaseError as exc:
            require(str(exc) == "AppImage package changed", "unexpected tamper refusal")
            tamper_refused = str(exc)
        else:
            raise ValueError("managed import accepted changed archive bytes")
    return {"archiveSha256": args.sha256, "receiptSha256": args.receipt_sha256, "format": kind,
            "appImageMode": args.appimage_mode if kind == "appimage" else None,
            "flatpakCommit": entry.get("flatpakCommit"), "platformCommit": plan["target"].get("platformCommit"),
            "foundation": plan["foundation"]["construction"]["constructionSha256"],
            "stateIdentity": plan_identity(plan), "instances": results, "tamperRefused": tamper_refused,
            "scope": "managed local exact archive; no signed lifecycle or Wayland observer proof"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=lambda name: Path(name).resolve(strict=True))
    parser.add_argument("receipt", type=lambda name: Path(name).resolve(strict=True))
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--receipt-sha256", required=True)
    parser.add_argument("--work", type=Path, help="Fresh private evidence directory")
    parser.add_argument("--flatpak-store", type=lambda name: Path(name).resolve(strict=True))
    parser.add_argument("--appimage-mode", choices=("extract", "fuse"), default="extract")
    parser.add_argument("--allow-private-ci", action="store_true",
                        help="Admit only a separately authorized private, protected manual Actions run")
    parser.add_argument("--compact-receipt", type=Path,
                        help="Write identities and result counts only, for approved private retention")
    parser.add_argument("--check-inputs", action="store_true", help="Only validate archive/receipt identity; no host or execution credit")
    args = parser.parse_args()
    if not args.check_inputs and args.work is None:
        parser.error("--work is required when running the workload")
    try:
        ci_admission(args.allow_private_ci, os.environ)
        release = verified_inputs(args)
        if args.check_inputs:
            print(json.dumps({"archiveSha256": release["digest"], "scope": "inputs only"}))
            return
        admission()
        args.work.mkdir(mode=0o700)
        with qualification(args.work, "result.json") as work:
            private_home(work, runtime=False)
            with native_only(work):
                result = qualify(args, release, work)
            save_receipt(args.work / "result.json", result)
            if args.compact_receipt:
                compact = {key: result[key] for key in ("archiveSha256", "receiptSha256", "format",
                                                        "appImageMode", "foundation", "stateIdentity")}
                compact.update(status="passed", engineInvoked=False, instances=len(result["instances"]),
                               launches=sum(len(row["observations"]) for row in result["instances"]))
                save_receipt(args.compact_receipt, compact)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Managed Mono qualification: {exc}")


if __name__ == "__main__":
    main()
