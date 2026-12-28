"""Passive observations of native Flatpaks and per-user Cage state.

A deployed plan identifies a format. It cannot authenticate a publisher or
establish what a running sandbox has mounted.
"""
import configparser
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from artifact import authority, storage
from artifact.revisions import revision_fields
from core.manifest.desktop import APP_ID
from runtime.capability_guard import parse_policy, policy_sections
from runtime.desktop_launch import DesktopError, _generation, plan_identity
from runtime.shared_flatpak import authorization, policy
from runtime.shared_flatpak.first_launch import SCHEMA, verified_revision

ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError, configparser.Error,
          DesktopError, storage.StorageError, subprocess.CalledProcessError)


def _refs(kind, user):
    # --system excludes named installations. An unrestricted list can create
    # the missing per-user repo, so redirect only that empty scope to scratch.
    if storage.real_path(user / "repo/config").is_file():
        rows = authority.native_refs(kind)
    else:
        with TemporaryDirectory() as empty:
            rows = authority.native_refs(kind, user_dir=empty)
    for row in rows:
        match = re.fullmatch(r"system \(([^()]+)\)", row["installation"])
        if match:
            if match[1] in ("system", "user", "default"):
                raise ValueError("ambiguous Flatpak installation name")
            row["installation"] = match[1]
    return sorted(rows, key=lambda r: (r["ref"], r["installation"]))


def _deployment(kind, row):
    scope = row["installation"]
    ref = kind + "/" + row["ref"]
    if not scope or not re.fullmatch(r"[\w.-]+/[\w-]+/[\w.-]+", row["ref"]):
        raise ValueError("incomplete native Flatpak identity")
    selector = "--" + scope if scope in ("user", "system") else "--installation=" + scope
    result = subprocess.run(["flatpak", "info", selector, "--show-commit", "--show-location", ref],
                            text=True, check=True, capture_output=True)
    commit, location = result.stdout.strip().split(maxsplit=1)
    location = storage.home_path(location)
    if (not policy.COMMIT.fullmatch(commit) or not location.is_absolute()
            or location.parts[-5:-1] != tuple(ref.split("/"))
            or location.name.split(".", 1)[0] != commit or ".." in location.parts):
        raise ValueError("unknown Flatpak deployment identity")
    return dict(row, ref=ref, commit=commit), storage.real_path(location)


def _permissions(parser):
    values = policy_sections(parser)
    values.pop("Environment", None)  # Overrides can include secrets.
    return values


def _overrides(app, user, system, cache):
    result = {}
    for scope, base in (("system", system), ("user", user)):
        for name in ("global", app):
            path = storage.real_path(base / "overrides" / name)
            if path not in cache:
                cache[path] = _permissions(parse_policy(storage.read_text(path))) if path.exists() else None
            if cache[path] is not None:
                result[scope + "/" + name] = cache[path]
    return result


def _application(row, user, overrides):
    native, location = _deployment("app", row)
    app, arch, branch = row["ref"].split("/")
    data = storage.real_path(location / "files/share/cage")
    parser = parse_policy(storage.read_text(location / "metadata"))
    shared = storage.real_path(data / "plan.json")
    eager = storage.real_path(data / app / "desktop.json")
    if parser.get("Application", "command", fallback=None) != "cage-desktop-launch":
        if shared.is_file() or eager.is_file():
            raise ValueError("missing Cage desktop command")
        return None
    application = parser["Application"]
    runtime = application["runtime"].removeprefix("runtime/")
    if application["name"] != app or not re.fullmatch(r"[\w.-]+/[\w-]+/[\w.-]+", runtime):
        raise ValueError("inconsistent Flatpak metadata")
    is_shared = shared.exists()
    if is_shared == eager.exists():
        raise ValueError("missing or ambiguous Cage deployment metadata")
    if is_shared:
        plan = storage.read_json(shared)
        if (plan["schemaVersion"] != SCHEMA or plan["runtime"] != runtime
                or not policy.COMMIT.fullmatch(plan["commit"])
                or not policy.COMMIT.fullmatch(plan["constructionDigest"])):
            raise ValueError("inconsistent shared construction plan")
        recipe = plan["recipe"]
        native.update(recipeName=recipe.get("name"), components={})
        if "appRevision" in plan or "inputsSha256" in plan:
            from core.manifest import Manifest
            manifest = Manifest.from_dict(recipe)
            native.update(verified_revision(plan, manifest))
    else:
        plan = storage.read_json(eager)
        recipe = storage.read_json(eager.with_name("manifest.cage.json"))
        if (plan["schemaVersion"] != "cage.desktop-export-plan/v0" or plan["format"] != "flatpak"
                or plan["desktop"]["id"] != app or plan["application"]["version"] != recipe["version"]):
            raise ValueError("inconsistent eager desktop plan")
    if (not all(isinstance(v, str) and v for v in (recipe["desktop"]["name"], recipe["version"]))
            or recipe["desktop"]["id"] != app or recipe.get("id", app) != app
            or recipe["schemaVersion"] not in ("cage.app/v0", "cage.app/v1")):
        raise ValueError("Cage recipe does not match installed ID")
    system = storage.home_path(os.environ.get("FLATPAK_SYSTEM_DIR", "/var/lib/flatpak"))
    if row["installation"] != "user":
        system = location.parents[4]
    if not is_shared and "appRevision" in plan:
        native.update(appRevision=plan["appRevision"], components=plan["components"],
                      recipeName=plan["application"]["name"], packageIdentity=plan_identity(plan))
    if "appRevision" in native:
        from core.component_updates import check_components
        native["componentUpdates"] = check_components(native["components"])
    return dict(native, applicationId=app, name=recipe["desktop"]["name"], version=recipe["version"],
                format="flatpak", architecture=arch, branch=branch,
                constructionProfile="shared" if is_shared else "eager",
                runtime=dict(requested=recipe["runtime"], targets=recipe.get("execution", {}).get("runtimeTargets"),
                             ref="runtime/" + runtime, constructionCommit=plan.get("commit"), deployments=[]),
                permissions=dict(declared=recipe.get("permissions"), package=_permissions(parser),
                                 overrides=_overrides(app, user, system, overrides), effective=None))


def _state(path, shared, states):
    if not storage.real_path(path).exists():
        return dict(status="uninitialized", path=str(path))
    receipts = {}
    info = storage.inspect_state(path, measure=states is not None, receipts=receipts)
    if states is not None:
        states[path] = info
    result = dict(path=str(path), status="uninitialized")
    if info.get("lock") == "busy":
        return dict(result, status="busy")
    if info.get("recovery"):
        result.update(status="recovery", recovery=info["recovery"])
    try:
        _observations(result, info, receipts, shared)
    except ERRORS as exc:
        result.update(status="inconsistent", error=str(exc))
    return result


def _observations(result, info, receipts, shared):
    if info.get("error"):
        raise ValueError(info["error"])
    record = info["state"]
    origin = receipts.get("origin.json")
    if "runtime-policy.json" in receipts:
        receipt = receipts["runtime-policy.json"]
        observed = policy.recorded_policy(receipt)
        policy.accept_runtime_policy(observed, None)
        result["localPolicy"] = dict(sequence=observed["sequence"], authority=receipt["authority"],
                                     revoked=observed["revoked"])
    elif origin is not None or shared and (record or info["retainedCandidates"]):
        raise ValueError("missing local runtime policy receipt")
    if not record:
        if origin is not None and not info.get("recovery"):
            raise ValueError("missing committed generation record")
        return
    active = _generation(record, record["active"])
    deployment = authorization.deployed(active)
    commit = None
    if shared or receipts:
        authorization.validate_origin(origin, record)
        authorization.deployment_path(record, origin=origin)
        result.update(revision_fields(active.get("application", {})))
        commit = (origin if active["prefix"] == "prefix" and deployment is active else deployment)["appCommit"]
        if not policy.COMMIT.fullmatch(commit):
            raise ValueError("invalid local application commit")
    result.update(status="recovery" if info.get("recovery") else "initialized",
                  activeGeneration=record["active"],
                  retainedGenerations=[g["prefix"] for g in record["generations"] if g != active],
                  constructionIdentity=active["identity"], deploymentIdentity=deployment["identity"],
                  appCommit=commit)


def _retained(root):
    for name in ("state.json", "origin.json", "runtime-policy.json"):
        path = storage.real_path(root / name)
        if path.is_file():
            record = storage.read_json(path)
            schema = record.get("schemaVersion")
            if (schema in ("cage.desktop-generations/v1", "cage.desktop-state/v0", "cage.desktop-state/v1",
                           "cage.desktop-state/v2") or record.get("policy", {}).get("schemaVersion") ==
                    "cage.flatpak-runtime-policy/v1" or "identity" in record and "constructionDigest" in record):
                return True
    return False


def discover(app_id=None, *, installation=None, arch=None, branch=None, states=None):
    apps, retained, issues = [], [], []
    result = dict(schemaVersion="cage.apps/v1", applications=apps, retained=retained, issues=issues, runtimeUsers={},
                  verification="metadata only; signatures, runtime authorization and effective permissions not checked")
    if app_id is not None and not APP_ID.fullmatch(app_id):
        issues.append("invalid Cage application ID")
        return result
    try:
        data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
        user = storage.real_path(storage.home_path(os.environ.get("FLATPAK_USER_DIR", data / "flatpak")))
        rows = _refs("app", user)
        base = storage.real_path(storage.home_path(Path.home()) / ".var/app")
        folders = []
        if base.is_dir() and not (installation or arch or branch):
            folders = [base / app_id] if app_id else sorted(base.iterdir())
    except ERRORS as exc:
        issues.append(f"Flatpak discovery unavailable: {exc}")
        return result
    ids, refs, overrides = set(), {}, {}
    for row in rows:
        app = row["ref"].split("/")[0]
        if not APP_ID.fullmatch(app) or app_id and app != app_id:
            continue
        ids.add(app)
        try:
            _, architecture, channel = row["ref"].split("/")
            if (installation and installation != row["installation"]
                    or arch and arch != architecture or branch and branch != channel):
                continue
            item = _application(row, user, overrides)
            if item:
                apps.append(item)
                refs.setdefault(item["runtime"]["ref"], []).append(item)
        except ERRORS as exc:
            message = "malformed Flatpak key file" if isinstance(exc, configparser.Error) else str(exc)
            issues.append(f"{row['installation']} {row['ref']}: {message}")
    result["runtimeUsers"] = {ref: sorted({item["applicationId"] for item in users})
                              for ref, users in refs.items()}
    if refs:
        try:
            runtimes = _refs("runtime", user)
        except ERRORS as exc:
            issues.append(f"runtime enumeration unavailable: {exc}")
            runtimes = []
        for row in runtimes:
            users = refs.get("runtime/" + row["ref"])
            if not users:
                continue
            try:
                runtime, _ = _deployment("runtime", row)
                for item in users:
                    item["runtime"]["deployments"].append(runtime)
            except ERRORS as exc:
                issues.append(f"{row['ref']}: {exc}")
    shared = {item["applicationId"] for item in apps if item["constructionProfile"] == "shared"}
    observed = {}
    for item in apps:
        app = item["applicationId"]
        if app not in observed:
            try:
                observed[app] = _state(base / app / "data" / app, app in shared, states)
            except ERRORS as exc:
                observed[app] = dict(status="inconsistent", error=str(exc))
            if "error" in observed[app]:
                issues.append(f"{observed[app].get('path', app)}: {observed[app]['error']}")
        item["state"] = observed[app]
    for folder in folders:
        app = folder.name
        if app in ids or not APP_ID.fullmatch(app):
            continue
        path = folder / "data" / app
        try:
            if _retained(path):
                state = _state(path, False, states)
                retained.append(dict(applicationId=app, state=state))
                if "error" in state:
                    issues.append(f"{state['path']}: {state['error']}")
        except ERRORS as exc:
            issues.append(f"{app}: {exc}")
    if app_id and len(apps) > 1:
        issues.append("ambiguous application ID; select --installation, --arch or --branch")
    if app_id and not (apps or retained or issues):
        issues.append("no matching Cage Flatpak or retained state")
    return result
