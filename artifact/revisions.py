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


def identity(manifest):
    recipe = manifest.to_dict()
    return revision_key(recipe), inputs_digest(recipe, resolved_components(manifest))


def _counter(record):
    revision = record.get("appRevision")
    fingerprint = record.get("inputsSha256")
    if (type(revision) is not int or revision < 1 or not isinstance(fingerprint, str)
            or not re.fullmatch(r"[0-9a-f]{64}", fingerprint)):
        raise DesktopError("invalid revision counter")
    return revision


def revision_fields(record):
    """Historical shared packages have neither field. Never accept half a pair."""
    if "appRevision" not in record and "inputsSha256" not in record:
        return {}
    return dict(appRevision=_counter(record), inputsSha256=record["inputsSha256"])


def next_counter(last, fingerprint):
    revision = 1 if last is None else _counter(last) + (last["inputsSha256"] != fingerprint)
    return dict(appRevision=revision, inputsSha256=fingerprint)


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
    return inputs_digest(recipe, components)


def validate_revision(record, recipe, graph):
    revision = _counter(record)
    components = record["components"]
    if record["inputsSha256"] != _checked_inputs(recipe, components, graph):
        raise ValueError("revision does not match resolved recipe")
    return {"appRevision": revision, "components": components}


def planned_counter(manifest):
    """Check an explicitly supplied plan before either builder starts work."""
    if "CAGE_REVISION_PLAN" in os.environ:
        from artifact.revision_ledger import read_plan, validate_plan
        return validate_plan(read_plan(), *identity(manifest))


def build_receipt(plan, path):
    """A fresh, private Action directory distinguishes retries of the same plan."""
    return {"build": digest_json([plan, str(path)])}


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
        if manifest.runtime_target and (recipe != manifest.to_dict()
                or provenance.get("runtimeTarget") != manifest.runtime_target):
            raise ValueError("build does not match the declared recipe and selected runtime")

        def record(counter):
            _write_state_record(provenance_path, dict(provenance, appBuild=dict(counter, components=components)))

        if "CAGE_REVISION_PLAN" in os.environ:
            from artifact.revision_ledger import read_plan, validate_plan
            plan = read_plan()
            counter = validate_plan(plan, revision_key(recipe), fingerprint)
            record(counter)
            if os.environ.get("CAGE_REVISION_RECEIPT"):
                receipt = Path(os.environ["CAGE_REVISION_PLAN"] + ".built")
                if str(receipt) != os.environ["CAGE_REVISION_RECEIPT"]:
                    raise ValueError("unexpected revision receipt path")
                _write_state_record(receipt, build_receipt(plan, receipt))
        else:
            path = store_path(recipe)
            with build_lock(path, wait_seconds=30):
                last = read_json(path) if path.exists() or path.is_symlink() else None
                counter = next_counter(last, fingerprint)
                # Advance first. An interruption may leave a gap, but a later
                # different build cannot reuse a number that was already issued.
                _write_state_record(path, counter)
                record(counter)
        return {"appRevision": counter["appRevision"], "components": components}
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
