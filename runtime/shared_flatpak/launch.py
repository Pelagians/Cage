"""Ordinary desktop entry for complete shared Wine runtimes."""
from contextlib import ExitStack
import configparser
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from artifact import storage
from runtime import desktop_launch as cage
from runtime.shared_flatpak import activation, authorization as auth, first_launch as construction
from runtime.shared_flatpak import policy, retirement, workspace


def launch_plan(recipe, plan, updates):
    target = dict(plan["target"], architecture="x86_64", windowsArchitecture="x86_64",
                  prefixArchitecture="win64")
    target["flatpakRef"] = target.pop("runtime")
    return dict(format="flatpak", layout={"runtime": "/usr/cage"}, environment={},
                payloadSha256=recipe["sources"][0]["sha256"],
                target=target, launch=recipe["launch"], constructionDigest=cage.digest_json(plan),
                state={"managerVersion": 1}, desktop=dict(id=recipe["desktop"]["id"], updates=updates),
                application=dict(name=recipe["name"], version=recipe["version"]))


def select_input(manifest):
    archive = Path(os.environ["XDG_DATA_HOME"]) / "payload.zip"
    if (not archive.is_symlink() and archive.is_file() and archive.stat().st_size <= construction.ZIP_LIMIT
            and construction.sha256_file(archive) == manifest.sources[0].sha256):
        return archive
    result = subprocess.run(["/usr/bin/zenity", "--file-selection", "--title=Choose the application ZIP"],
                            capture_output=True, text=True)
    if result.returncode:
        raise cage.DesktopError("No archive selected. Open the app again to retry.")
    return Path(result.stdout.removesuffix("\n"))


def retry():
    if subprocess.call(["zenity", "--question", "--title=the application", "--ok-label=Retry",
                        "--cancel-label=Later", "--text=Setup was interrupted. Retry safely?"]):
        raise cage.DesktopError("Setup paused. Open the application to retry.")


def editor_trial(root, launch, prefix, pending, inventory=None, folder=None, *, check=None):
    """Remember only trials ready for editing, even across repeated failed preparations."""
    path = cage._real_path(root, "editor-trial.json")
    current = cage._generation(pending, pending["active"])
    documents = workspace.DOCUMENTS

    recovered, files = None, []
    if path.exists():
        prior = storage.read_json(path)
        proof = prior.pop("storageDigest", None)
        name = prior["candidate"]
        committed = {g["prefix"] for g in pending["generations"] if g != current}
        if not re.fullmatch("generations/[0-9a-f]{32}", name) or name == pending["active"]:
            raise cage.DesktopError("Invalid interrupted editor trial")
        if name not in committed:
            old = cage._real_path(root, name)
            identity = json.loads(cage._real_path(old, ".cage-state.json").read_bytes())
            expected = cage.plan_identity(dict(launch, seedDigest=identity["seedDigest"]))
            if (identity != expected or prior != dict(candidate=name, identity=expected,
                    previous=pending["previous"], runtimeMigration=current.get("runtimeMigration"))):
                raise cage.DesktopError("Interrupted editor trial does not match this update. Files retained.")
            if proof is None and (old / storage.MARKER).exists():
                raise cage.DesktopError("Missing recovery ownership digest. Files retained.")
            if proof is not None:
                recovered = dict(prefix=name, identity=identity, storageDigest=proof)
                retirement.runner_claim(root, recovered)
            if "drive_c/users/*/Documents" not in launch["desktop"]["updates"]["documents"]:
                # No permission to import files. Leave the old trial intact.
                recovered = None
            elif folder is None:
                files = workspace.recover_documents(cage._real_path(old, documents),
                                                    cage._real_path(prefix, documents), check=check)
            elif not cage._migration_path(old, documents, True, folder).is_symlink():
                workspace.verify(root, prefix, folder)
                files = workspace.recover_documents(cage._real_path(old, documents), folder, importing=True, check=check)
    # The old receipt remains authoritative until all restored files are durable.
    next_trial = dict(candidate=pending["active"], identity=current["identity"],
                      previous=pending["previous"], runtimeMigration=current.get("runtimeMigration"))
    if inventory is not None:
        retirement.record_runner_files(prefix, current, inventory, recovered, files)
        next_trial["storageDigest"] = current["storageDigest"]
    construction._sync_directory(prefix.parent)
    if folder is not None:
        workspace.verify(root, prefix, folder)
    cage._write_state_record(path, next_trial)


def state_root(app_id):
    # On ostree desktops Flatpak creates /home -> var/home. Normalize only
    # this namespace alias, never resolve links inside the application tree.
    data = Path(os.environ["XDG_DATA_HOME"])
    home = Path("/home")
    if data.is_relative_to(home) and home.is_symlink() and home.readlink() in (Path("var/home"), Path("/var/home")):
        data = Path("/var/home") / data.relative_to(home)
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*){2,}", app_id):
        raise cage.DesktopError("invalid application identity")
    return storage.real_path(data / app_id)


def check_executable(root, source, manifest):
    prefix = cage._real_path(root, source["prefix"])
    if (cage._real_path(prefix, "dosdevices") / "c:").readlink() != Path("../drive_c"):
        raise cage.DesktopError("changed application drive")
    exe = cage.windows_path(prefix, manifest.launch.entrypoint)
    cage._real_path(prefix, exe.relative_to(prefix))
    if construction.sha256_file(exe) != manifest.modules[-1].file["sha256"]:
        raise cage.DesktopError("changed executable retained")
    return prefix


def _select(launch, routes, record, origin, tip, rollback, runtime_policy):
    """Try only complete signed paths. A required predecessor is never skipped."""
    if not record:
        if rollback or not any(not route["ancestors"] for route in routes):
            raise cage.DesktopError("no approved origin")
        return launch, None, "initialize"
    path = auth.lineage(record)
    if rollback:
        path = path[:-1]
    origin = origin.copy()
    first = origin.pop("appCommit")
    observed = [g["appCommit"] if g["prefix"] != "prefix" else first for g in path]
    missing = None
    denied = False
    for route in routes:
        ancestors = route["ancestors"]
        commits = route["appCommits"]
        if observed[:len(commits)] != commits[:len(observed)]:
            continue
        if rollback and observed != [*commits, tip]:
            continue
        try:
            if rollback:
                bound, source = auth.bind_chain(launch, ancestors, origin, record, "rollback")
                return bound, source, "rollback"
            steps = auth.recovery_path(launch, route, tip, origin, record)
            if len(steps) > 2:
                for step in steps[1:-1]:
                    policy.require_runtime(runtime_policy, step["runtime"], step["runtimeCommit"])
                missing = steps[1]["appCommit"][:12]
                continue
            action = "update" if len(steps) == 2 else "launch"
            bound, source = auth.bind_chain(launch, ancestors, origin, record, action)
            return bound, source, action
        except policy.Refusal:
            denied = True
        except cage.DesktopError:
            continue
    if denied:
        raise policy.Refusal("A required intermediate runtime is unavailable. An approved replacement is needed.")
    if missing:
        raise policy.Refusal(f"Install and run intermediate release {missing} first. Your files have been retained.")
    raise policy.Refusal("An approved recovery release is required. Your files have been retained.")


def _delivery(info):
    manifest, plan, script, compatible = construction.authenticate(info)
    raw = construction._signed_bytes(construction.DELIVERY.with_name("migration.json"))
    signed = json.loads(raw)
    updates = cage.validate_update_policy(signed["updates"])
    launch = launch_plan(manifest.to_dict(), plan, updates)
    expected = auth.desktop_routes(launch, signed["routes"], mandatory=signed.get("mandatoryIntermediate", False))
    if raw != construction.canonical(expected) or compatible and signed.get("mandatoryIntermediate"):
        raise cage.DesktopError("migration authorization mismatch")
    return manifest, plan, script, compatible, launch, signed["routes"]


def inside(files, *, rollback=False):
    info = Path("/.flatpak-info").read_text()
    mounted = policy.flatpak_instance(info)
    root = state_root(mounted["Application"]["name"])
    instance, decision, check = policy.authorize(root, mounted)
    manifest, plan, script, compatible, launch, routes = _delivery(info)
    tip = instance["app-commit"]
    release = cage.digest_json([tip, plan, decision]).encode()
    args = ["editor", *files]
    activation.request(args)
    if files and not manifest.file_associations:
        raise cage.DesktopError("no approved file handler")
    with ExitStack() as stack:
        try:
            fd = stack.enter_context(cage.lifecycle_lock(root))
        except cage.DesktopError as exc:
            if rollback or not isinstance(exc.__cause__, BlockingIOError):
                raise
            check(existing=True)
            return activation.forward(root / "activation.sock", release, args, check=check)

        check(existing=(root / "state.json").is_file())

        def confirm_retry():
            retry()
            check(existing=(root / "state.json").is_file())

        construction.recover_construction(root, launch, confirm_retry, app_commit=tip)
        record = cage._read_generations(root)
        receipt = cage._real_path(root, "origin.json")
        origin = storage.read_json(receipt) if record else None
        if not record and (receipt.exists() or (root / "prefix").exists() or (root / "generations").exists()):
            raise cage.DesktopError("incomplete application state retained")
        # A signed deployment pair may explicitly retain one existing origin
        # contract. Neither an identical Wine version nor an approval suffices.
        if compatible and record and len(record["generations"]) == 1 and not rollback:
            target = compatible["target"]
            if (origin["constructionDigest"] == cage.digest_json(compatible)
                    and decision["approved"].get(instance["runtime-commit"]) == target["runtime"]
                    and (decision["approved"] | decision["retired"]).get(target["commit"]) == target["runtime"]):
                launch = launch_plan(manifest.to_dict(), compatible, launch["desktop"]["updates"])
                routes = [auth.recovery_approval(launch, [], [])]
        if record and set(cage._generation(record, record["active"])) == {"prefix", "identity"}:
            # A power cut can precede the first launch. Authenticate the
            # original contract before adding the missing profile metadata.
            for route in routes:
                first = (route["ancestors"] or [launch])[0]
                try:
                    receipt_data = origin.copy()
                    original_commit = receipt_data.pop("appCommit")
                    if original_commit != (route["appCommits"] or [tip])[0]:
                        continue
                    _, initial = auth.bind_chain(first, [], receipt_data, record, "launch")
                except cage.DesktopError:
                    continue
                check(existing=True, operation=lambda: cage.prepare_generation(
                    None, None, root, initial["identity"], first, "launch"))
                record = cage._read_generations(root)
                break
            else:
                raise cage.DesktopError("unknown construction origin")
        bound, source, action = _select(launch, routes, record, origin, tip, rollback, decision)

        def authorize(operation=None):
            return check(existing=action == "launch", operation=operation)

        version = authorize(lambda: subprocess.check_output(
            ["/usr/cage/bin/wine", "--version"], env={"PATH": "/usr/bin"}, text=True, timeout=15)).strip()
        if version != plan["target"]["wineVersionOutput"]:
            raise cage.DesktopError("unexpected mounted Wine version")
        if action == "initialize":
            payload = select_input(manifest)
            check()
            construction.construct(payload, manifest, plan, script, root, dict(launch), fd,
                                   durable=True, check=check, app_commit=tip)
            record = cage._read_generations(root)
            origin = storage.read_json(receipt)
            bound, source, action = _select(launch, routes, record, origin, tip, False, decision)

        current = cage._generation(record, record["active"])
        if action != "update":
            check_executable(root, source, manifest)
        if set(current) == {"prefix", "identity"}:
            if action != "launch":
                raise cage.DesktopError("uncommitted first launch")
            authorize(lambda: cage.prepare_generation(None, None, root, current["identity"], bound, "launch"))
        cage.assert_quiescent(root, "/usr/cage/bin/wineserver", {"PATH": "/usr/bin"}, authorize=authorize)
        folder = None
        if "drive_c/users/*/Documents" in bound["desktop"]["updates"]["documents"]:
            folder = workspace.bind(root, current["prefix"], check=authorize)

        def validate_workspace(candidate):
            workspace.verify(root, candidate, folder)
            return folder

        expected_record = cage._read_generations(root)

        def verify(candidate, operation):
            if cage._read_generations(root) != expected_record:
                raise cage.DesktopError("committed state changed during trial")
            if folder:
                validate_workspace(candidate)
            if storage.read_json(candidate / ".cage-state.json") != cage.plan_identity(bound):
                raise cage.DesktopError("changed activation generation")
            check_executable(root, {"prefix": str(candidate.relative_to(root))}, manifest)
            return authorize(operation)

        seed = cage._real_path(root, source["prefix"])
        inventory = None
        if action == "update":
            payload = select_input(manifest)
            check()
            staging = stack.enter_context(ExitStack())
            seed, inventory = staging.enter_context(
                construction.prepared_seed(payload, manifest, plan, script, fd, owner=root, check=check))
            bound["seedDigest"] = cage.digest_json(inventory)

        elif action == "launch" and "storageDigest" in current:
            try:
                authorize(lambda: retirement.retire_runner_files(root, record, fd))
            except (storage.StorageError, cage.DesktopError, OSError, KeyError, ValueError, TypeError):
                print("Storage cleanup deferred.", file=sys.stderr)

        def before_trial(prefix, pending):
            check()
            cage._generation(pending, pending["active"])["appCommit"] = tip
            if action == "update":
                staging.close()
                editor_trial(root, bound, prefix, pending, inventory, folder, check=authorize)
            transaction = storage.read_json(root / "transaction.json")
            if transaction["candidate"] != pending["active"] or transaction["status"] != "preparing":
                raise cage.DesktopError("unexpected trial transaction")
            cage._write_state_record(root / "transaction.json", dict(transaction, status="trial"))

        authorize()
        return cage._launch_locked(
            construction.DELIVERY, [], bound, inventory, root, cage.plan_identity(bound), seed, action, fd,
            rollback_source=source["prefix"] if rollback else None, before_trial=before_trial, authorize=authorize,
            workspace=validate_workspace if folder else None,
            session=activation.session(root, release, args, folder, verify), before_commit=verify)


def main():
    try:
        args = sys.argv[1:]
        rollback = args == ["--cage-rollback"]
        return inside([] if rollback else args, rollback=rollback)
    except policy.Refusal as exc:
        message = str(exc)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError,
            RuntimeError, subprocess.SubprocessError, storage.StorageError, configparser.Error):
        message = "Unable to verify or open this application. Check Software Updates and access to your files."
    print(message, file=sys.stderr)
    if os.environ.get("DISPLAY") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        try:
            subprocess.run(["/usr/bin/zenity", "--error", "--no-markup", "--text=" + message],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
        except (OSError, subprocess.SubprocessError):
            pass
    return 1
