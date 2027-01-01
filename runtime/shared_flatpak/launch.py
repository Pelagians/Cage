"""Ordinary desktop entry for complete shared Wine runtimes."""
from contextlib import ExitStack
import configparser
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys

from artifact import storage
from core.manifest.desktop import APP_ID
from runtime import desktop_launch as cage
from runtime.shared_flatpak import activation, authorization as auth, first_launch as construction
from runtime.shared_flatpak import policy, proton, retirement, workspace


def select_input(manifest):
    if manifest.modules[0].type == "chocolatey" or manifest.sources[0].url:
        return None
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


def editor_trial(root, parent, prefix, pending, inventory, folder, *, check, prior):
    """Publish the next trial only after recovery. The old trial never supplies executable state."""
    current = cage._generation(pending, pending["active"])
    if retirement.interrupted_trial(root, parent) != prior:
        raise cage.DesktopError("interrupted trial changed during preparation")
    files = []
    if prior and folder is not None:
        old = cage._real_path(root, prior["prefix"])
        for name in cage._wine_accounts(old):
            local = cage._migration_path(old, f"drive_c/users/{name}/Documents", True, folder)
            if local.is_symlink() or not local.exists():
                continue
            workspace.verify(root, prefix, folder)
            for item in workspace.recover_documents(local, folder, check=check):
                files.append(dict(item, source=str(local.relative_to(old) / item["source"])))
    retirement.record_runner_files(prefix, current, inventory, prior, files)
    cage._sync_directory(prefix.parent)
    if folder is not None:
        workspace.verify(root, prefix, folder)

    def publish():
        if retirement.interrupted_trial(root, parent) != prior:
            raise cage.DesktopError("interrupted trial changed during recovery")
        cage._write_state_record(cage._real_path(root, "editor-trial.json"),
                                 retirement.trial_receipt(current, pending["previous"]))

    check(publish)


def state_root(app_id):
    data = storage.home_path(os.environ["XDG_DATA_HOME"])
    if not APP_ID.fullmatch(app_id):
        raise cage.DesktopError("invalid application identity")
    return storage.real_path(data / app_id)


def _select(launch, routes, record, origin, tip, rollback, runtime_policy, compatible=None, *, recover=False):
    """Match the exact observed deployments to one complete, verified signed path."""
    if not record:
        if rollback or not any(not route["ancestors"] for route in routes):
            raise cage.DesktopError("no approved origin")
        return launch, None, "initialize"
    path = auth.deployment_path(record, rollback, origin=origin)
    origin = origin.copy()
    first = origin.pop("appCommit")
    observed = [first if g["prefix"] == "prefix" and "deployment" not in g
                else auth.deployed(g)["appCommit"] for g in path]
    missing = None
    denied = False
    for route in routes:
        ancestors, commits = route["ancestors"], route["appCommits"]
        if not path or tip in commits or observed != [*commits, tip][:len(path)]:
            continue
        remaining = len(commits) + 1 - len(path)
        if rollback and remaining:
            continue
        try:
            if remaining > 1:
                auth.bind_chain(ancestors[len(path)-1], ancestors[:len(path)-1], origin, record, "launch", path=path)
                for step in ancestors[len(path):]:
                    target = step["target"]
                    policy.require_runtime(runtime_policy, target["flatpakRef"], target["commit"])
                missing = commits[len(path)][:12]
                continue
            action = "rollback" if rollback else "update" if remaining else "launch"
            bound, source = auth.bind_chain(launch, ancestors, origin, record, action, path=path)
            if remaining and not recover and compatible == auth.physical(ancestors[-1], source):
                try:
                    for previous in (ancestors[-1], compatible):
                        target = previous["target"]
                        policy.require_runtime(runtime_policy, target["flatpakRef"], target["commit"], existing=True)
                except policy.Refusal:
                    # The signed update still permits rebuilding from an approved clean seed.
                    return bound, source, action
                return dict(launch, seedDigest=source["identity"]["seedDigest"]), source, "reuse"
            if action != "update" and "deployment" in source:
                if compatible != auth.physical(launch, source):
                    raise cage.DesktopError("missing signed prefix reuse decision")
                target = compatible["target"]
                policy.require_runtime(runtime_policy, target["flatpakRef"], target["commit"], existing=True)
            return bound, source, action
        except policy.Refusal:
            denied = True
        except cage.DesktopError:
            continue
    if denied:
        raise policy.Refusal("A required intermediate runtime or prefix is unavailable. An approved replacement is needed.")
    if missing:
        raise policy.Refusal(f"Install and run intermediate release {missing} first. Your files have been retained.")
    raise policy.Refusal("An approved recovery release is required. Your files have been retained.")


def _delivery(info, *, approved=None):
    manifest, plan, script, compatible = construction.authenticate(info, approved=approved)
    raw = construction._signed_bytes(construction.DELIVERY.with_name("migration.json"))
    signed = json.loads(raw)
    updates = cage.validate_update_policy(signed["updates"])
    launch = construction.launch_plan(manifest.to_dict(), plan, updates)
    expected = auth.desktop_routes(launch, signed["routes"], mandatory=signed.get("mandatoryIntermediate", False))
    if raw != construction.canonical(expected) or compatible and signed.get("mandatoryIntermediate"):
        raise cage.DesktopError("migration authorization mismatch")
    return manifest, plan, script, compatible, launch, signed["routes"]


def inside(files, *, rollback=False, check_only=False, lock_fd=None):
    info = Path("/.flatpak-info").read_text()
    mounted = policy.flatpak_instance(info)
    root = state_root(mounted["Application"]["name"])
    instance, decision, check = policy.authorize(root, mounted)
    manifest, plan, script, compatible, launch, routes = _delivery(info, approved=decision["approved"])
    umu = plan["target"].get("launcher") == "umu"
    tools = policy.require_tools(decision, instance, plan["target"])
    tip = instance["app-commit"]
    # The owner must use the same approved tools, graphics extensions and GPU grant.
    devices = mounted.get("Context", "devices", fallback="").split(";")
    release = cage.digest_json([tip, plan, decision, "dri" in devices,
                                os.environ.get("CAGE_RENDERER", launch.get("renderer")),
                                *([tools] if umu else [])]).encode()
    args = ["editor", *files]
    activation.request(args)
    if files and not manifest.file_associations:
        raise cage.DesktopError("no approved file handler")
    with ExitStack() as stack:
        try:
            locked = check_only and lock_fd is not None
            if locked:
                # The installer holds this same open file description through
                # replacement. Verify the sandbox path and never unlock it here.
                if not os.path.samefile(lock_fd, cage._real_path(root, "launch.lock")):
                    raise cage.DesktopError("application lock does not match the sandbox")
                fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            else:
                fd = stack.enter_context(cage.lifecycle_lock(root))
        except cage.DesktopError as exc:
            if check_only or rollback or not isinstance(exc.__cause__, BlockingIOError):
                raise
            check(existing=True)
            return activation.forward(root / "activation.sock", release, args, check=check)

        pending = (root / "origin.pending").exists()
        if rollback and pending:
            raise cage.DesktopError("finish initial construction before rollback")
        existing = not pending and (root / "state.json").is_file()
        check(existing=existing)

        def confirm_retry():
            retry()
            check(existing=existing)

        if umu:
            check(existing=existing, operation=lambda: proton.verify_installed(
                construction.RUNTIME, proton.lock(manifest.runtime.provider)))
            # Flatpak may retire a mounted extension during an accepted activation.
            # Take its POSIX lock after inventory reads (closing another fd releases it).
            for directory in (proton.PV + "/bin", "share/cage/ge", "share/cage/depot"):
                marker = cage._real_path(construction.RUNTIME.parent, directory + "/.ref")
                deployment = stack.enter_context(marker.open("rb"))
                fcntl.lockf(deployment, fcntl.LOCK_SH | fcntl.LOCK_NB)
            proton.quiescent(root)
        if check_only:
            if any(os.path.lexists(root / name) for name in ("origin.pending", "work.json", "prefix.partial", "partial.json")):
                raise policy.Refusal("Setup was interrupted. Open the application to recover it.")
            initial = None
        else:
            initial = construction.recover_construction(root, launch, confirm_retry, app_commit=tip, routes=routes)
        record = cage._read_generations(root, proton=umu)
        receipt = cage._real_path(root, "origin.json")
        origin = storage.read_json(receipt) if record else None
        if record:
            auth.validate_origin(origin, record)
        if not record and not initial and (receipt.exists() or (root / "prefix").exists() or (root / "generations").exists()):
            raise cage.DesktopError("incomplete application state retained")
        if compatible:
            compatible = construction.launch_plan(manifest.to_dict(), compatible, launch["desktop"]["updates"])
        same_initial_payload = False
        if record and set(cage._generation(record, record["active"])) == {"prefix", "identity"}:
            # Authenticate the original contract, including for a successor's check.
            # Only a real launch may persist the completed generation.
            for route in routes:
                first = (route["ancestors"] or [launch])[0]
                try:
                    receipt_data = origin.copy()
                    original_commit = receipt_data.pop("appCommit")
                    if original_commit != (route["appCommits"] or [tip])[0]:
                        continue
                    _, original = auth.bind_chain(first, [], receipt_data, record, "launch")
                except cage.DesktopError:
                    continue
                if check_only:
                    # Mirror prepare_generation without rewriting the state file.
                    original.update(profile=first["desktop"]["updates"]["profile"], application=first["application"])
                    same_initial_payload = first["payloadSha256"] == launch["payloadSha256"]
                else:
                    check(existing=True, operation=lambda: cage.prepare_generation(
                        None, None, root, original["identity"], first, "launch"))
                    record = cage._read_generations(root, proton=umu)
                break
            else:
                raise cage.DesktopError("unknown construction origin")
        prior = None
        if record:
            try:
                prior = retirement.interrupted_trial(root, record)
            except (storage.StorageError, KeyError, TypeError, ValueError, OSError) as exc:
                raise policy.Refusal("Restore the interrupted update records or contact support. Files retained.") from exc
            if prior and check_only:
                raise policy.Refusal("An update was interrupted. Open the application to recover it.")
            if prior and rollback:
                raise policy.Refusal("Recover the interrupted update with an approved replacement first. Files retained.")
        bound, source, action = _select(launch, routes, record, origin, tip, rollback, decision,
                                         compatible, recover=prior is not None)

        def authorize(operation=None):
            return check(existing=action == "launch", operation=operation)

        if check_only:
            if not umu or not plan.get("downloads"):
                raise policy.Refusal("This deployment requires manual setup.")
            construction.check_mount(construction.EXTRA, plan["downloads"])
            for item in plan["downloads"]:
                construction.verify_file(construction.EXTRA / item["name"], item["sha256"])
            # bind_chain attaches the approved incoming rule only to a
            # runtime transition, which must preserve application bytes.
            if (action in ("launch", "reuse") or same_initial_payload
                    or action == "update" and bound["desktop"]["updates"].get("runtimeMigrations")):
                construction.check_executable(root, source["prefix"], manifest)
            if source:
                proton.check_setup(cage._real_path(root, source["prefix"]))
            authorize()
            print(json.dumps(dict(application=manifest.desktop["id"], action=action, policy=decision["sequence"],
                                  construction=plan["target"]["commit"], locked=locked,
                                  commits={k: instance.get(k, "") for k in
                                           ("app-commit", "runtime-commit", "app-extensions", "runtime-extensions")})))
            return 0
        if not umu:
            version = authorize(lambda: subprocess.check_output(
                ["/usr/cage/bin/wine", "--version"], env={"PATH": "/usr/bin"}, text=True, timeout=15)).strip()
            if version != plan["target"]["wineVersionOutput"]:
                raise cage.DesktopError("unexpected mounted Wine version")
        if action == "initialize" and not initial:
            payload = select_input(manifest)
            check()
            initial = construction.construct(payload, manifest, plan, script, root, launch, fd,
                                             check=check, app_commit=tip)
            if not initial:
                record = cage._read_generations(root, proton=umu)
                origin = storage.read_json(receipt)
                bound, source, action = _select(launch, routes, record, origin, tip, False, decision)

        if initial:
            current = source = dict(prefix="prefix", identity=initial["identity"])
            receipt, origin = root / "origin.pending", initial
        else:
            current = cage._generation(record, record["active"])
        if action != "update":
            construction.check_executable(root, source["prefix"], manifest)
        if not initial and set(current) == {"prefix", "identity"}:
            if action != "launch":
                raise cage.DesktopError("uncommitted first launch")
            authorize(lambda: cage.prepare_generation(None, None, root, current["identity"], bound, "launch"))
            record = cage._read_generations(root, proton=umu)
            current = cage._generation(record, record["active"])
        documents = "drive_c/users/*/Documents" in bound["desktop"]["updates"]["documents"]
        # Only preparation needs an early probe. _launch_locked always
        # checks again under current authorization immediately before use.
        if not umu and (documents or action == "update"):
            cage.assert_quiescent(root, "/usr/cage/bin/wineserver", {"PATH": "/usr/bin"}, authorize=authorize)
        folder = workspace.bind(root, current["prefix"], check=authorize) if documents else None

        def validate_workspace(candidate):
            workspace.verify(root, candidate, folder)
            return folder

        trial = None

        def verify_committed():
            if cage._read_generations(root, proton=umu) != record or storage.read_json(receipt) != origin:
                raise cage.DesktopError("committed state changed during trial")

        def verify(candidate, operation):
            verify_committed()
            if trial:
                retirement.verify_trial(root, trial, record["active"])
            if folder:
                validate_workspace(candidate)
            if storage.read_json(candidate / ".cage-state.json") != identity:
                raise cage.DesktopError("changed activation generation")
            construction.check_executable(root, candidate.relative_to(root), manifest)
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

        def retire():
            try:
                authorize(lambda: retirement.retire_runner_files(root, record, fd))
            except (storage.StorageError, cage.DesktopError, OSError, KeyError, ValueError, TypeError):
                activation.diagnostic("Storage cleanup deferred.")

        def before_trial(prefix, pending):
            nonlocal trial
            entry = cage._generation(pending, pending["active"])
            entry["appCommit"] = tip
            if rollback and "deployment" in source:
                entry["appCommit"] = source.get("appCommit", origin["appCommit"])
                auth.remember(pending, origin, source["deployment"])
            transaction = cage.generation_transaction(entry, pending["previous"], "preparing")

            def guarded(operation=None):
                if storage.read_json(root / "transaction.json") != transaction:
                    raise cage.DesktopError("unexpected trial transaction")
                return verify(prefix, operation)

            guarded()
            if action == "update":
                staging.close()
                editor_trial(root, record, prefix, pending, inventory, folder, check=guarded, prior=prior)
            guarded(lambda: cage._write_state_record(root / "transaction.json", dict(transaction, status="trial")))
            trial = entry

        # The chooser and seed construction can take arbitrarily long. Never
        # overwrite changed transaction evidence when preparing a new trial.
        if action in {"update", "rollback"}:
            verify_committed()
            if retirement.interrupted_trial(root, record) != prior:
                raise cage.DesktopError("interrupted trial changed during staging")
        authorize()
        identity = cage.plan_identity(bound) if action == "update" else source["identity"]
        result = cage._launch_locked(
            construction.DELIVERY, [], bound, inventory, root, identity, seed, action, fd,
            migration_from=current["deployment"]["identity"] if action == "update" and "deployment" in current else None,
            rollback_source=source["prefix"] if rollback else None, before_trial=before_trial, authorize=authorize,
            after_quiescent=retire if action == "launch" and record["previous"] and prior is None else None,
            workspace=validate_workspace if folder else None,
            session=activation.session(root, release, args, folder, verify), before_commit=verify)
        if initial and result == 0:
            cage._flush_tree(seed)

            def commit_initial():
                proof = construction._partial_proof(root, seed, identity)
                if not proof:
                    raise cage.DesktopError("missing trial receipt")
                cage._write_state_record(root / "origin.json", initial)
                cage._write_state_record(root / "state.json", identity)
                construction._finish_construction(root, initial, proof)

            verify(seed, commit_initial)
        if action == "reuse" and result == 0:
            cage._flush_tree(seed)

            def advance():
                auth.remember(record, origin, dict(appCommit=tip, identity=cage.plan_identity(bound),
                                                   builtCommit=compatible["target"]["commit"],
                                                   builtDigest=compatible["constructionDigest"]))
                cage._write_state_record(root / "state.json", record)

            verify(seed, advance)
        return result


def main(*, check_only=False):
    try:
        if check_only:
            return inside([], check_only=True, lock_fd=0 if sys.argv[1:] == ["--locked"] else None)
        args = sys.argv[1:]
        rollback = args == ["--cage-rollback"]
        return inside([] if rollback else args, rollback=rollback)
    except (policy.Refusal, cage.GraphicsError, activation.ActivationError) as exc:
        message = str(exc)
    except (ValueError, OSError, KeyError, TypeError, AttributeError, IndexError,
            RuntimeError, subprocess.SubprocessError, storage.StorageError, configparser.Error) as exc:
        message = "Unable to verify or open this application. Check Software Updates and access to your files."
        if check_only and isinstance(exc, cage.DesktopError):
            message = str(exc)
    activation.diagnostic(message)
    if not check_only:
        activation.dialog(message)
    return 1
