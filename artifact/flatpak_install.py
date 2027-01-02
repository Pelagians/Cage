"""Explicit, user-scope shared Flatpak operations. No discovery-time execution."""
from collections import Counter
import configparser
from contextlib import ExitStack
from fnmatch import fnmatchcase
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile

from artifact import storage
from core.manifest.desktop import APP_ID
from runtime import desktop_launch as desktop
from runtime.capability_guard import parse_policy
from runtime.shared_flatpak import REF, policy, proton


class InstallError(RuntimeError):
    pass


def _runtime(app, arch):
    ref = app["Application"]["runtime"]
    commit = app.get("X-Cage", "runtime-commit", fallback="")
    if not policy.COMMIT.fullmatch(commit):
        raise InstallError("A Cage application update with installation checks is required.")
    match = REF.fullmatch(ref)
    if not match or match["architecture"] != arch:
        raise InstallError("Incompatible application runtime architecture.")
    if any(section.startswith("Extension ") for section in app):
        raise InstallError("Expected runtime-owned extensions for managed GE-Proton.")
    multiarch = "multiarch" in app.get("Context", "features", fallback="").split(";")
    if multiarch != (arch == "x86_64"):
        raise InstallError("Unexpected multiarch selection.")
    return "runtime/" + ref, commit


def _extensions(app, runtime, arch):
    """Plan immutable GE selectors. Only the sandbox authorizes mounted commits."""
    if runtime["Runtime"]["runtime"] != app["Application"]["runtime"]:
        raise InstallError("Different runtime ref.")
    gl = "org.freedesktop.Platform.GL"
    compat, gl32 = (name[:-1] for name in policy.I386)
    required = {*proton.PAYLOADS.values(), policy.TOOLS, policy.EXTENSION, gl}
    if arch == "x86_64":
        required.update((compat, gl32))
    groups = {k.removeprefix("Extension "): runtime[k] for k in runtime if k.startswith("Extension ")}
    if groups.keys() != required:
        raise InstallError("Missing or unexpected extension declaration.")

    refs = []
    for name, group in groups.items():
        branch = group.get("version", "")
        valid = branch == "1" if name in (policy.TOOLS, policy.EXTENSION) else policy.COMMIT.fullmatch(branch)
        if not valid or "versions" in group:
            raise InstallError(f"Unsupported dependency selector for {name}.")
        if name in (gl, gl32):
            name += ".default"
        refs.append(f"runtime/{name}/{arch}/{branch}")
    return refs


def _signed(store, name):
    remote = name and store.get_remote_by_name(name, None)
    if not remote or not remote.get_gpg_verify() or remote.get_disabled():
        raise InstallError(f"An enabled signature-verifying remote is required for {name}.")


def _installed(store):
    store.drop_caches()
    return {item.format_ref(): item for item in store.list_installed_refs(None)}


def _require(item, ref, origin=None, commit=None):
    if item is None:
        raise InstallError(f"Missing {ref}. Repair this installation.")
    if item.get_subpaths():
        raise InstallError(f"Partial deployment of {ref}. Restore the full ref.")
    if origin and item.get_origin() != origin:
        raise InstallError(f"Conflicting origin for {ref}.")
    if commit and item.get_commit() != commit:
        raise InstallError(f"Different deployment for {ref}. Restore the approved commit or update the app.")


def _masked(ref, patterns):
    # An explicit install overrides a mask. Match Flatpak's component globs
    # (omitted kind, architecture or branch are wildcards).
    fields = ref.split("/")
    for pattern in patterns:
        parts = pattern.split("/")
        if parts[0] not in ("app", "runtime"):
            parts.insert(0, "*")
        if all(fnmatchcase(field, part or "*") for field, part in zip(fields, parts)):
            return True
    return False


def _unchanged(store, expected):
    current = _installed(store)
    for origin in {origin for origin, _ in expected.values()}:
        _signed(store, origin)
    for ref, (origin, commit) in expected.items():
        if commit is None:
            if ref in current:
                raise InstallError(f"A competing installation selected {ref}.")
        else:
            _require(current.get(ref), ref, origin, commit)
    return current


def _transaction(F, store):
    tx = F.Transaction.new_for_installation(store, None)
    tx.set_disable_auto_pin(True)
    tx.set_disable_related(True)
    tx.set_disable_dependencies(True)
    return tx


def _deploy(F, store, requested, *, guard=None, pull_only=False, local_only=False, parent_for=None):
    """Operate only on explicit refs. A pull must leave the active selectors intact."""
    current = _installed(store)
    requested = requested.copy()
    tx = _transaction(F, store)
    tx.set_no_deploy(pull_only)
    tx.set_no_pull(local_only)
    changes = {}
    masks = None
    for origin in {origin for origin, _ in requested.values()}:
        _signed(store, origin)
    for ref, (origin, commit) in requested.items():
        item = current.get(ref)
        if item:
            _require(item, ref, origin)
            if not commit or item.get_commit() == commit:
                requested[ref] = (origin, item.get_commit())
                continue
            if not ref.startswith("app/"):
                raise InstallError(f"Refusing to replace the shared deployment of {ref}.")
        if masks is None:
            masks = subprocess.check_output(["flatpak", "mask", "--user"], text=True).split()
        if _masked(ref, masks):
            raise InstallError(f"Masked dependency or application {ref}. Check flatpak mask --user.")
        if item:
            # A previously staged candidate still needs full verification.
            if pull_only and item.get_latest_commit() == commit:
                continue
            tx.add_update(ref, None, None)
        else:
            tx.add_install(origin, ref, None)
        changes[ref] = (origin, commit)
    if not changes:
        return _unchanged(store, guard) if guard else current

    failures = []

    def ready(transaction):
        planned = {}
        for op in transaction.get_operations():
            ref = op.get_ref()
            if op.get_is_skipped() or op.get_subpaths() or ref not in changes:
                failures.append(f"Unexpected, partial or skipped operation for {ref}.")
                return False
            origin, commit = changes[ref]
            if op.get_remote() != origin or not op.get_commit() or (commit and commit != op.get_commit()):
                failures.append(f"Source or commit changed for {ref}.")
                return False
            if parent_for is not None:
                # Refuse an unsupported parent before selecting it. Recheck
                # the actual deployed metadata when planning the extensions.
                try:
                    metadata = op.get_metadata().to_data()[0]
                    _extensions(parent_for, parse_policy(metadata), F.get_default_arch())
                except Exception as exc:
                    failures.append(f"Unsupported runtime {ref}. {exc}")
                    return False
            planned[ref] = (origin, op.get_commit())
        if planned.keys() != changes.keys():
            failures.append("Incomplete Flatpak plan. Check masks and available branches.")
            return False
        try:
            before = {r: (origin, current[r].get_commit() if r in current else None)
                      for r, (origin, _) in changes.items()}
            _unchanged(store, {**before, **(guard or {})})
        except Exception as exc:
            failures.append(str(exc))
            return False
        requested.update(planned)
        return True

    def failed(transaction, op, error, details):
        failures.append(f"{op.get_ref()} failed. {error.message}")
        return False

    tx.connect("ready", ready)
    tx.connect("operation-error", failed)
    try:
        tx.run(None)
    except Exception as exc:
        if failures:
            raise InstallError(failures[0]) from exc
        raise
    if failures:
        raise InstallError(failures[0])
    if pull_only:
        return _unchanged(store, guard)
    return _unchanged(store, {**(guard or {}), **requested})


def _import_preview(F, directory, repo, origin, keys, ref, commit):
    """Import the staged app into a new Flatpak installation. Never edit the user repo."""
    try:
        import gi
        gi.require_version("OSTree", "1.0")
        from gi.repository import Gio, GLib, OSTree
    except (ImportError, ValueError) as exc:
        raise InstallError("Verifying a replacement requires the OSTree Python GI bindings.") from exc

    preview = F.Installation.new_for_path(Gio.File.new_for_path(str(directory)), True, None)
    remote = F.Remote.new(origin)
    remote.set_url(repo.as_uri())
    remote.set_gpg_verify(True)
    remote.set_gpg_key(GLib.Bytes.new(keys))
    preview.add_remote(remote, False, None)
    _signed(preview, origin)

    target = OSTree.Repo.new(Gio.File.new_for_path(str(directory / "repo")))
    target.open(None)
    flags = OSTree.RepoPullFlags.UNTRUSTED | OSTree.RepoPullFlags.BAREUSERONLY_FILES
    options = {
        "refs": GLib.Variant("as", [ref]),
        "override-commit-ids": GLib.Variant("as", [commit]),
        "flags": GLib.Variant("i", int(flags)),
        "gpg-verify": GLib.Variant("b", True),
    }
    target.pull_with_options(origin, GLib.Variant("a{sv}", options), None, None)
    return _deploy(F, preview, {ref: (origin, commit)}, local_only=True)[ref]


def _preview(F, store, item, parent, pin, dependencies, current, stack):
    """Mount only the proposed app privately. Use the real user runtime and state."""
    ref = item.format_ref()
    origin = current[ref].get_origin()
    commit = item.get_commit()
    if current[ref].get_latest_commit() != commit:
        raise InstallError("Staged application changed before verification.")
    _signed(store, origin)
    repo = Path(store.get_path().get_path()) / "repo"
    keyring = repo / (origin + ".trustedkeys.gpg")
    keys = keyring.read_bytes()
    if not keys:
        raise InstallError("Missing application signing keys for verification.")
    # Prefer the same filesystem so OSTree can link immutable file objects.
    with tempfile.TemporaryDirectory(prefix="cage-preview-", dir=repo.parent.parent) as work:
        directory = Path(work) / "installation"
        candidate = _import_preview(F, directory, repo, origin, keys, ref, commit)
        # Finish staging first. Keep one open description across both checks
        # and local deployment, so neither checker has to drop and retake it.
        app = item.get_name()
        root = storage.real_path(storage.home_path(Path.home()) / ".var/app" / app / "data" / app)
        lock = stack.enter_context(desktop.lifecycle_lock(root))
        if not stat.S_ISREG(os.fstat(lock).st_mode):
            raise InstallError("Expected a regular application lock.")
        _inspect(ref, parent, pin, dependencies, {**current, ref: candidate}, preview=str(directory), lock=lock)
        store.drop_caches()
        _signed(store, origin)

        def verify_keys():
            if keyring.read_bytes() != keys:
                raise InstallError("Application signing keys changed during verification.")

        verify_keys()
        # Check again after deployment and final inspection, before unlocking.
        stack.callback(verify_keys)
        return lock


def _inspect(ref, parent, pin, dependencies, current, *, preview=None, lock=None):
    app = current[ref]
    # Restrict app lookup to the private root. User overrides, extensions and
    # runtime lookup still use the caller's ordinary user installation.
    scope = ["--system", "--commit=" + app.get_commit()] if preview else ["--user"]
    env = dict(os.environ, FLATPAK_SYSTEM_DIR=preview) if preview else None
    args = ["flatpak", "run", *scope, "--command=/app/bin/cage-check", ref]
    if lock is not None:
        args.append("--locked")
    result = subprocess.run(args, stdin=lock, text=True, capture_output=True, timeout=300, env=env)
    if result.returncode:
        raise InstallError(result.stderr.strip() or "Sandbox verification failed.")
    try:
        receipt = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise InstallError("Invalid JSON from cage-check.") from exc
    commits = receipt.get("commits") if isinstance(receipt, dict) else None
    if (not isinstance(commits, dict)
            or set(commits) != {"app-commit", "runtime-commit", "app-extensions", "runtime-extensions"}
            or not all(isinstance(value, str) for value in commits.values())
            or receipt.get("action") not in ("initialize", "launch", "reuse", "update")
            or type(receipt.get("policy")) is not int or receipt["policy"] < 1):
        raise InstallError("Invalid cage-check receipt or commit inventory.")
    if receipt.get("locked") is not (lock is not None):
        raise InstallError("The candidate did not confirm the application lock.")
    if lock is not None:
        del receipt["locked"]
    if (receipt.get("construction") != pin or receipt.get("application") != app.get_name()
            or commits["app-commit"] != app.get_commit()
            or commits["runtime-commit"] != current[parent].get_commit()):
        raise InstallError("Deployment changed during verification.")
    # The sandbox has verified mount order. Match it back to user deployments
    # without losing distinct commits of the same extension ID.
    expected = Counter(current[r].get_name() + "=" + current[r].get_commit() for r in dependencies)
    mounted = commits["runtime-extensions"]
    if commits["app-extensions"] or Counter(mounted.removesuffix(";").split(";") if mounted else []) != expected:
        raise InstallError("Mounted extensions differ from the selected user deployments.")
    receipt["selected"] = {r: [current[r].get_origin(), current[r].get_commit()]
                           for r in [ref, parent, *dependencies]}
    return receipt


def manage(action, app_id, remote=None, runtime_remote=None):
    """Install/update or fill only missing dependencies of the installed application."""
    if ((action == "install" and not remote) or (action != "check" and not runtime_remote)
            or action not in ("install", "check", "repair") or not APP_ID.fullmatch(app_id)):
        raise InstallError("Expected a supported operation and an application ID.")
    try:
        import gi
        gi.require_version("Flatpak", "1.0")
        from gi.repository import Flatpak as F, GLib
    except (ImportError, ValueError) as exc:
        raise InstallError("These commands require the Flatpak Python GI bindings.") from exc

    try:
        arch = F.get_default_arch()
        store = F.Installation.new_user(None)
        ref = f"app/{app_id}/{arch}/stable"
        current = _installed(store)
        if action == "install":
            _signed(store, remote)
            item = store.fetch_remote_ref_sync(remote, F.RefKind.APP, app_id, arch, "stable", None)
            metadata = store.fetch_remote_metadata_sync(remote, item, None)
            if ref in current:
                _require(current[ref], ref, remote)
        else:
            item = current.get(ref)
            _require(item, ref)
            remote = item.get_origin()
            _signed(store, remote)
            metadata = item.load_metadata(None)
        app = parse_policy(metadata.get_data().decode())
        parent, pin = _runtime(app, arch)
        # Never move a shared selector. A fresh install can see a graphics refresh
        # newer than the construction pin. Only the signed in-sandbox plan and
        # Policy can approve the relationship for this specific application.
        previous = current.get(ref)
        if action != "check" and parent not in current:
            current = _deploy(F, store, {parent: (runtime_remote, None)}, parent_for=app)
        _require(current.get(parent), parent, runtime_remote)
        runtime_remote = current[parent].get_origin()
        _signed(store, runtime_remote)
        active = current[parent].get_commit()
        runtime = parse_policy(current[parent].load_metadata(None).get_data().decode())
        dependencies = _extensions(app, runtime, arch)
        if action != "check":
            current = _deploy(F, store, {r: (runtime_remote, None) for r in dependencies})
        _require(current.get(parent), parent, runtime_remote, active)
        for key in dependencies:
            _require(current.get(key), key, runtime_remote)
        with ExitStack() as stack:
            lock = None
            if action == "install" and (not previous or previous.get_commit() != item.get_commit()):
                guard = {r: (current[r].get_origin(), current[r].get_commit()) for r in [parent, *dependencies]}
                guard[ref] = (remote, previous.get_commit() if previous else None)
                request = {ref: (remote, item.get_commit())}
                # Never infer an update's approval from the running app or a parent pin.
                if previous:
                    current = _deploy(F, store, request, guard=guard, pull_only=True)
                    lock = _preview(F, store, item, parent, pin, dependencies, current, stack)
                current = _deploy(F, store, request, guard=guard, local_only=bool(previous))

            _require(current.get(ref), ref, remote, item.get_commit())
            receipt = _inspect(ref, parent, pin, dependencies, current, lock=lock)
            _unchanged(store, receipt["selected"])
            return receipt
    except (GLib.Error, OSError, subprocess.SubprocessError, configparser.Error, ValueError, KeyError,
            desktop.DesktopError, storage.StorageError) as exc:
        raise InstallError(f"Unable to verify {app_id}. {exc}") from exc
