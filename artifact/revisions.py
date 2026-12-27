"""App revisions for local builds and Git-backed publishers. A revision describes a build, never an install command."""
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
    return home_path(root) / (revision_key(recipe) + ".json")


def revision_key(recipe):
    return digest_json([app_id(recipe), recipe["version"]])


def inputs_digest(recipe, components):
    # No build timestamps, prefix churn, local paths to artifacts, or export format.
    # Include the implicit DXGI supplier, which is absent from a VKD3D-only recipe.
    return digest_json({"recipe": recipe, "components": components})


def _counter(record):
    revision = record["appRevision"]
    if (type(revision) is not int or revision < 1
            or not re.fullmatch(r"[0-9a-f]{64}", record["inputsSha256"])):
        raise ValueError("invalid revision counter")
    return revision


def next_counter(last, fingerprint):
    revision = 1 if last is None else _counter(last) + (last["inputsSha256"] != fingerprint)
    return dict(appRevision=revision, inputsSha256=fingerprint)


def validate_revision(record, recipe, graph):
    """Bind reporting metadata to the exact inputs and archive hashes used at build."""
    revision = _counter(record)
    components = record["components"]
    check_components(components)
    if record["inputsSha256"] != inputs_digest(recipe, components):
        raise ValueError("revision does not match resolved recipe")
    archives = {}
    for node in graph["nodes"]:
        if node.get("moduleType") in ("dxvk", "vkd3d-proton"):
            for name, archive in node["metadata"]["archives"].items():
                pair = archive["version"], archive["sha256"]
                if archives.setdefault(name, pair) != pair:
                    raise ValueError("conflicting Direct3D archives")
    if archives != {name: (item["version"], item["sha256"]) for name, item in components.items()}:
        raise ValueError("revision does not match Direct3D build inputs")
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
        fingerprint = inputs_digest(recipe, components)
        graph = read_json(bundle / "metadata/graph.json")
        if "CAGE_REVISION_PLAN" in os.environ:
            from artifact.revision_ledger import planned_counter
            record = dict(**planned_counter(revision_key(recipe), fingerprint), components=components)
            fields = validate_revision(record, recipe, graph)
        else:
            path = store_path(recipe)
            with build_lock(path, wait_seconds=30):
                last = read_json(path) if path.exists() or path.is_symlink() else None
                counter = next_counter(last, fingerprint)
                record = dict(**counter, components=components)
                fields = validate_revision(record, recipe, graph)
                # Advance first. An interrupted build may leave a gap, but
                # a later different build cannot reuse an issued revision.
                _write_state_record(path, counter)
        _write_state_record(provenance_path, {**provenance, "appBuild": record})
        # The Action's success hook must distinguish a completed build from a
        # skipped step or dry run. Only write beside the validated plan.
        if "CAGE_REVISION_PLAN" in os.environ and os.environ.get("CAGE_REVISION_RECEIPT"):
            receipt = Path(os.environ["CAGE_REVISION_PLAN"] + ".built")
            if str(receipt) != os.environ["CAGE_REVISION_RECEIPT"]:
                raise ValueError("unexpected revision receipt path")
            _write_state_record(receipt, dict(key=revision_key(recipe), appRevision=record["appRevision"],
                                              inputsSha256=fingerprint))
        return fields
    except (AttributeError, KeyError, OSError, StorageError, TypeError, ValueError) as exc:
        raise DesktopError(f"cannot record app revision: {exc}") from exc


def build_fields(bundle):
    """Old exports remain byte-for-byte compatible when no revision was recorded."""
    from artifact.storage import read_json

    bundle = Path(bundle)
    try:
        provenance = read_json(bundle / "metadata/provenance.json")
        if "appBuild" not in provenance:
            return {}
        return validate_revision(provenance["appBuild"], read_json(bundle / "manifest.cage.json"),
                                 read_json(bundle / "metadata/graph.json"))
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as exc:
        raise DesktopError(f"invalid app revision: {exc}") from exc
