"""Inspect component versions without starting an application or updating it."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from artifact import storage
from artifact.revisions import app_id, read_build
from core.component_updates import check_components, resolved_components
from core.manifest import Manifest
from core.manifest.desktop import APP_ID
from core.sources import sha256_file
from runtime.desktop_launch import DesktopError, _generation, _read_generations


def _bundle(bundle):
    recipe, graph, _, fields = read_build(bundle)
    if not fields:
        manifest = Manifest.from_dict(recipe, stored=True)
        fields = dict(components=resolved_components(manifest, graph=graph))
    return dict(appId=app_id(recipe), name=recipe["name"], version=recipe["version"], **fields)


def _plan(plan):
    if "components" not in plan:
        raise ValueError("package predates component reporting, check its original build bundle")
    return dict(appId=plan["desktop"]["id"], **plan["application"],
                appRevision=plan["appRevision"], components=plan["components"])


def _package(package):
    receipt = storage.read_json(Path(str(package) + ".json"))
    plan = receipt["plan"]
    kind = plan["format"]
    if (kind not in ("flatpak", "appimage") or not package.is_file()
            or receipt["schemaVersion"] != f"cage.{kind}-export-result/v0"
            or sha256_file(package) != receipt["sha256"]):
        raise ValueError("package and Cage export receipt do not match")
    return _plan(plan)


def _flatpak(app):
    from artifact.installed import discover
    result = discover(app)
    rows = result["applications"]
    if len(rows) != 1:
        raise ValueError(f"expected one installed Flatpak for {app}, found {len(rows)}. "
                         + " ".join(result["issues"]))
    row = rows[0]
    if "components" not in row:
        raise ValueError("no component records for this deployment, check its original build bundle")
    state = row["state"]
    details = {}
    if row["constructionProfile"] == "shared":
        active = state.get("appCommit")
        matches = active == row["commit"] if active else None
        details.update(inputsSha256=row.get("inputsSha256"), committedRevision=state.get("appRevision"),
                       committedInputsSha256=state.get("inputsSha256"))
        if matches and (details["committedRevision"], details["committedInputsSha256"]) != (
                row.get("appRevision"), row.get("inputsSha256")):
            matches = None
    else:
        active = state.get("constructionIdentity")
        matches = active == row["packageIdentity"] if active else None
    return dict(appId=row["applicationId"], name=row["recipeName"], version=row["version"],
                appRevision=row.get("appRevision"), components=row["components"], source="deployed-flatpak",
                stateStatus=state["status"], matchesActiveState=matches, **details)


def _appimage(app):
    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    root = storage.real_path(storage.home_path(data) / "cage")
    folder = root / "appimages" / app
    receipt = storage.read_json(folder / "installation.json")
    state = storage.real_path(root / "appimage" / app)
    active = _read_generations(state) if state.exists() else None
    baseline = receipt.get("baseline")
    entry = baseline
    if active:
        identity = _generation(active, active["active"])["identity"]
        if not baseline or identity != baseline["identity"]:
            matches = [item for item in receipt["versions"] if item["identity"] == identity]
            if len(matches) != 1:
                raise ValueError("cannot identify active AppImage in installation receipt")
            entry = matches[0]
    if not entry or "componentPlan" not in entry:
        raise ValueError("AppImage predates component reporting, check its original build bundle")
    if entry is baseline:
        package, digest = folder / "application.AppImage", receipt["package"]
    else:
        digest = entry["sha256"]
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("invalid retained AppImage digest")
        package = folder / "versions" / (digest + ".AppImage")
        if package.relative_to(folder).as_posix() != entry["package"]:
            raise ValueError("invalid retained AppImage path")
    if not storage.real_path(package).is_file() or sha256_file(package) != digest:
        raise ValueError("installed AppImage changed")
    return _plan(entry["componentPlan"])


def _image(image, engine):
    from artifact.oci import ARTIFACT_IMAGE_SCHEMA_VERSION, inspect_oci_image
    if image.startswith("-"):
        raise ValueError("invalid image reference")
    result = inspect_oci_image(image, engine=engine)
    labels = result.get("labels", {})
    if labels.get("io.cage.schema") != ARTIFACT_IMAGE_SCHEMA_VERSION:
        raise ValueError("expected a local Cage application image")
    return dict(appId=labels["io.cage.app.id"], name=labels["io.cage.app.name"],
                version=labels["io.cage.app.version"], appRevision=int(labels["io.cage.app.revision"]),
                components=json.loads(labels["io.cage.components"]))


def check(source, *, kind=None, online=False, engine=None):
    try:
        if kind == "oci":
            info = _image(source, engine)
        elif kind in ("flatpak", "appimage"):
            if not APP_ID.fullmatch(source):
                raise ValueError("expected an installed application ID")
            info = (_flatpak if kind == "flatpak" else _appimage)(source)
            if info["appId"] != source:
                raise ValueError("installation does not match requested application")
        else:
            path = storage.real_path(storage.home_path(source))
            info = _bundle(path) if path.is_dir() else _package(path)
        revision = info.pop("appRevision", None)
        if revision is not None and (type(revision) is not int or revision < 1):
            raise ValueError("invalid app revision")
        return dict(**check_components(info.pop("components"), online=online), **info, revision=revision)
    except (AttributeError, OSError, KeyError, TypeError, ValueError) as exc:
        raise DesktopError(f"cannot check component metadata: {exc}") from exc
