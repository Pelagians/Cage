"""Ordinary desktop entry for complete shared Wine runtimes."""
from contextlib import ExitStack
import configparser
import json
import os
from pathlib import Path
import subprocess
import sys

from artifact import storage
from core.manifest.desktop import APP_ID
from runtime import desktop_launch as cage
from runtime.shared_flatpak import activation, authorization as auth, first_launch as construction
from runtime.shared_flatpak import policy, retirement, workspace


def launch_plan(recipe, plan, updates):
    target = plan["target"].copy()
    # Preserve the construction digest of pre-v1 deployments.
    if "architecture" not in target:
        lock = construction.desktop_target(target["provider"])
        target.update({k: lock[k] for k in construction.TARGET_FIELDS - target.keys()})
    target["flatpakRef"] = target.pop("runtime")
    environment = {"WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=b;mshtml="} if "mono" in plan else {}
    graphics = {}
    if "renderer" in recipe.get("execution", {}):
        graphics = dict(permissions=["--device=dri"] if plan.get("gpu") else [],
                        renderer=recipe["execution"]["renderer"])
    return dict(**graphics, format="flatpak", layout={"runtime": "/usr/cage"}, environment=environment,
                payloadSha256=plan.get("payloadSha256") or recipe["sources"][0]["sha256"],
                target=target, launch=recipe["launch"], constructionDigest=cage.digest_json(plan),
                state={"managerVersion": 1}, desktop=dict(id=recipe["desktop"]["id"], updates=updates),
                application=dict(name=recipe["name"], version=recipe["version"]))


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
        if not cage._migration_path(old, workspace.DOCUMENTS, True, folder).is_symlink():
            workspace.verify(root, prefix, folder)
            files = workspace.recover_documents(cage._real_path(old, workspace.DOCUMENTS), folder, check=check)
    retirement.record_runner_files(prefix, current, inventory, prior, files)
    construction._sync_directory(prefix.parent)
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


def check_executable(root, source, manifest):
    prefix = cage._real_path(root, source["prefix"])
    if (cage._real_path(prefix, "dosdevices") / "c:").readlink() != Path("../drive_c"):
        raise cage.DesktopError("changed application drive")
    exe = cage.windows_path(prefix, manifest.launch.entrypoint)
    cage._real_path(prefix, exe.relative_to(prefix))
    if not exe.is_file() or construction.sha256_file(exe) != manifest.modules[-1].file["sha256"]:
        raise cage.DesktopError("changed executable retained")
    if manifest.execution:
        from compat.static_analysis import pe_file_machine
        if pe_file_machine(exe) != 0x8664:
            raise cage.DesktopError("unqualified Windows executable architecture")
    return prefix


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
    # Never forward a restricted launch to an owner using a different GPU grant.
    devices = mounted.get("Context", "devices", fallback="").split(";")
    release = cage.digest_json([tip, plan, decision, "dri" in devices,
                                os.environ.get("CAGE_RENDERER", launch.get("renderer"))]).encode()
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
        if compatible:
            compatible = launch_plan(manifest.to_dict(), compatible, launch["desktop"]["updates"])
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
        prior = None
        if record:
            try:
                prior = retirement.interrupted_trial(root, record)
            except (storage.StorageError, KeyError, TypeError, ValueError, OSError) as exc:
                raise policy.Refusal("Restore the interrupted update records or contact support. Files retained.") from exc
            if prior and rollback:
                raise policy.Refusal("Recover the interrupted update with an approved replacement first. Files retained.")
        bound, source, action = _select(launch, routes, record, origin, tip, rollback, decision,
                                         compatible, recover=prior is not None)

        def authorize(operation=None):
            return check(existing=action == "launch", operation=operation)

        version = authorize(lambda: subprocess.check_output(
            ["/usr/cage/bin/wine", "--version"], env={"PATH": "/usr/bin"}, text=True, timeout=15)).strip()
        if version != plan["target"]["wineVersionOutput"]:
            raise cage.DesktopError("unexpected mounted Wine version")
        if action == "initialize":
            payload = select_input(manifest)
            check()
            construction.construct(payload, manifest, plan, script, root, launch, fd,
                                   check=check, app_commit=tip)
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
            record = cage._read_generations(root)
            current = cage._generation(record, record["active"])
        cage.assert_quiescent(root, "/usr/cage/bin/wineserver", {"PATH": "/usr/bin"}, authorize=authorize)
        folder = None
        if "drive_c/users/*/Documents" in bound["desktop"]["updates"]["documents"]:
            folder = workspace.bind(root, current["prefix"], check=authorize)

        def validate_workspace(candidate):
            workspace.verify(root, candidate, folder)
            return folder

        trial = None

        def verify_committed():
            if cage._read_generations(root) != record or storage.read_json(receipt) != origin:
                raise cage.DesktopError("committed state changed during trial")

        def verify(candidate, operation):
            verify_committed()
            if trial:
                retirement.verify_trial(root, trial, record["active"])
            if folder:
                validate_workspace(candidate)
            if storage.read_json(candidate / ".cage-state.json") != identity:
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
            nonlocal trial
            entry = cage._generation(pending, pending["active"])
            entry["appCommit"] = tip
            if rollback and "deployment" in source:
                entry["appCommit"] = source.get("appCommit", origin["appCommit"])
                auth.remember(pending, origin, source["deployment"])
            transaction = retirement.transaction(entry, pending["previous"], "preparing")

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
            workspace=validate_workspace if folder else None,
            session=activation.session(root, release, args, folder, verify), before_commit=verify)
        if action == "reuse" and result == 0:
            cage._flush_tree(seed)

            def advance():
                auth.remember(record, origin, dict(appCommit=tip, identity=cage.plan_identity(bound),
                                                   builtCommit=compatible["target"]["commit"],
                                                   builtDigest=compatible["constructionDigest"]))
                cage._write_state_record(root / "state.json", record)

            verify(seed, advance)
        return result


def main():
    try:
        args = sys.argv[1:]
        rollback = args == ["--cage-rollback"]
        return inside([] if rollback else args, rollback=rollback)
    except (policy.Refusal, cage.GraphicsError) as exc:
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
