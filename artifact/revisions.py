"""Publisher-local app revisions. A revision describes a build, never an install command."""
from __future__ import annotations

import os
from pathlib import Path
import re

from core.component_updates import check_components, resolved_components
from runtime.desktop_launch import DesktopError, _write_state_record, digest_json


def app_id(recipe):
    return recipe.get("id") or recipe.get("desktop", {}).get("id") or recipe["name"]


def store_path(recipe):
    from artifact.storage import home_path

    data = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    root = Path(os.environ.get("CAGE_REVISION_DIR") or data / "cage/revisions")
    if not root.is_absolute():
        raise DesktopError("Cage revision directory must be absolute")
    key = digest_json([app_id(recipe), recipe["version"]])
    return home_path(root) / (key + ".json")


def _counter(record):
    revision = record["appRevision"]
    if (type(revision) is not int or revision < 1
            or not re.fullmatch(r"[0-9a-f]{64}", record["inputsSha256"])):
        raise ValueError("invalid revision counter")
    return revision


def _checked_inputs(recipe, components, graph):
    """Bind the recipe to the actual archives, including an implicit DXGI supplier."""
    check_components(components)
    archives = {}
    for node in graph["nodes"]:
        if node.get("moduleType") in ("dxvk", "vkd3d-proton"):
            for name, archive in node["metadata"]["archives"].items():
                pair = archive["version"], archive["sha256"]
                if archives.setdefault(name, pair) != pair:
                    raise ValueError("conflicting Direct3D archives")
    if archives != {name: (item["version"], item["sha256"]) for name, item in components.items()}:
        raise ValueError("revision does not match Direct3D build inputs")
    return digest_json({"recipe": recipe, "components": components})


def validate_revision(record, recipe, graph):
    revision = _counter(record)
    components = record["components"]
    if record["inputsSha256"] != _checked_inputs(recipe, components, graph):
        raise ValueError("revision does not match resolved recipe")
    return {"appRevision": revision, "components": components}


def record_build(bundle, manifest):
    """Call only after a real build succeeds. Reuse a number across matching targets."""
    from artifact.storage import StorageError, build_lock, read_json

    bundle = Path(bundle)
    provenance_path = bundle / "metadata/provenance.json"
    try:
        recipe = read_json(bundle / "manifest.cage.json")
        provenance = read_json(provenance_path)
        status = read_json(bundle / "metadata/status.json")
        if (status.get("state") not in ("build-passed", "runnable") or provenance.get("dryRun")
                or status.get("dryRun") or "appBuild" in provenance):
            raise ValueError("expected a new successful build")
        components = resolved_components(manifest)
        fingerprint = _checked_inputs(recipe, components, read_json(bundle / "metadata/graph.json"))
        path = store_path(recipe)
        with build_lock(path, wait_seconds=30):
            revision = 1
            if path.exists() or path.is_symlink():
                last = read_json(path)
                revision = _counter(last) + (last["inputsSha256"] != fingerprint)
            counter = {"appRevision": revision, "inputsSha256": fingerprint}
            record = {**counter, "components": components}
            # Advance the durable counter first. An interrupted write may leave a
            # gap, but a later different build cannot reuse an issued revision.
            _write_state_record(path, counter)
            _write_state_record(provenance_path, {**provenance, "appBuild": record})
        return {"appRevision": revision, "components": components}
    except (AttributeError, KeyError, OSError, StorageError, TypeError, ValueError) as exc:
        raise DesktopError(f"cannot record app revision: {exc}") from exc


def read_build(bundle):
    """Use the same metadata for inspection and revision verification."""
    from artifact.storage import read_json

    bundle = Path(bundle)
    try:
        provenance = read_json(bundle / "metadata/provenance.json")
        recipe = read_json(bundle / "manifest.cage.json")
        graph = read_json(bundle / "metadata/graph.json")
        fields = validate_revision(provenance["appBuild"], recipe, graph) if "appBuild" in provenance else {}
        return recipe, graph, provenance, fields
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise DesktopError(f"invalid app revision: {exc}") from exc


def build_fields(bundle):
    """Old exports remain byte-for-byte compatible when no revision was recorded."""
    return read_build(bundle)[-1]
