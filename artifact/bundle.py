"""Cage execution bundle writer."""
from __future__ import annotations
from datetime import datetime, timezone
import json, os, re
from pathlib import Path
import shutil
from artifact.graph import build_execution_graph
from builder.pipeline import build_plan
from core.manifest import Manifest
from runtime.providers import resolve_manifest_runtime

STATUS_SCHEMA_VERSION = "cage.bundle-status/v0"
STEP_EVIDENCE_SCHEMA_VERSION = "cage.step-evidence/v0"
STATUS_STATES = {
    "planned",
    "source-failed",
    "build-running",
    "build-failed",
    "build-passed",
    "verification-failed",
    "runnable",
    "run-passed",
}


def bundle_path_for(manifest: Manifest, output_dir: Path) -> Path:
    return output_dir.resolve() / _safe_name(f"{manifest.name}-{manifest.version}")


def create_bundle(manifest: Manifest, output_dir: Path, *,
                  dry_run: bool) -> Path:
    bundle, runtime = begin_bundle(manifest, output_dir, dry_run=dry_run)
    record_bundle_plan(bundle, manifest, runtime, build_plan(manifest), dry_run=dry_run)
    return bundle


def next_build_path(manifest: Manifest, output_dir: Path) -> Path:
    """Preserve prior builds. The directory suffix is independent of the revision."""
    from artifact.storage import StorageError, read_json
    from artifact.revisions import app_id

    original = bundle_path_for(manifest, output_dir)
    if original.is_symlink() or not original.is_dir():
        return original
    try:
        previous = read_json(original / "manifest.cage.json")
        status = read_json(original / "metadata/status.json")
        if (previous["name"] != manifest.name or previous["version"] != manifest.version
                or app_id(previous) != app_id(manifest.to_dict())
                or status["state"] not in ("build-passed", "runnable", "run-passed")):
            return original
    except (AttributeError, OSError, KeyError, StorageError, TypeError, ValueError):
        return original
    number = 2
    candidate = original.with_name(f"{original.name}-build{number}")
    while candidate.exists() or candidate.is_symlink():
        number += 1
        candidate = original.with_name(f"{original.name}-build{number}")
    return candidate


def begin_bundle(manifest: Manifest, output_dir: Path, *, dry_run: bool):
    """Reserve the bundle before target-specific preparation can fail."""
    if "CAGE_REVISION_PLAN" in os.environ:
        # Reject a wrong or missing plan before running any installer. The
        # completed bundle is checked again against its actual graph.
        from artifact.revision_ledger import identity, read_plan, validate_plan
        validate_plan(read_plan(), *identity(manifest))
    bundle_path = (bundle_path_for if dry_run else next_build_path)(manifest, output_dir)
    bundle_path.mkdir(parents=True, exist_ok=False)
    for rel in ("prefix/drive_c", "runtime", "launch", "metadata",
                "build", "logs", "linux-root"):
        (bundle_path / rel).mkdir(parents=True, exist_ok=False)
    # The exact safe extractor used by host staging is packaged into the
    # build bundle; containers need no Python installation of the Cage tree.
    from core import media, windows_paths, wine_prefix
    helpers = [media, windows_paths, wine_prefix]
    if any(m.type == "windows-service" for m in manifest.modules):
        from core import windows_receipt
        helpers.append(windows_receipt)
    if any(m.type == "extract" and m.members for m in manifest.modules):
        from core import bottles_cab
        helpers.append(bottles_cab)
        from importlib.resources import files
        license_text = files('core').joinpath('third_party/GPL-3.0.txt').read_text(encoding='utf-8')
        (bundle_path / "build/COPYING").write_text(license_text, encoding='utf-8')
    for helper in helpers:
        source = Path(helper.__file__)
        shutil.copyfile(source, bundle_path / "build" / source.name)

    runtime = resolve_manifest_runtime(manifest).to_dict()
    _write_json(bundle_path / "manifest.cage.json",
                manifest.to_dict())
    _write_json(bundle_path / "runtime/runtime.json", runtime)
    launch_payload = manifest.launch.to_dict() if manifest.launch else {"hasDefaultLaunch": False}
    if manifest.launch:
        launch_payload["hasDefaultLaunch"] = True
    _write_json(bundle_path / "launch/entrypoint.json",
                launch_payload)
    _write_status(bundle_path, state="planned" if dry_run else "build-running",
                  dry_run=dry_run, runnable=False, has_default_launch=manifest.launch is not None)
    return bundle_path, runtime


def record_bundle_plan(bundle_path, manifest, runtime, plan, *, dry_run):
    """Derive all operation evidence from the plan used by the renderer."""
    _write_json(bundle_path / "build/build-plan.json", {"phases": plan})
    graph = build_execution_graph(manifest, phase_plan=plan)
    _write_json(bundle_path / "metadata/graph.json", graph)
    _write_step_evidence(
        bundle_path,
        plan,
        attempted=False,
        success=False,
        exit_code=None,
        log_excerpt="dry-run bundle materialized; no build steps executed" if dry_run else "build scheduled; container execution not recorded yet",
    )

    # Provenance differs for dry-run vs. real builds.
    if dry_run:
        notes = [
            "Dry-run bundle records the artifact contract but does "
            "not execute Wine/winetricks installers yet.",
        ]
        (bundle_path / "prefix/drive_c/.keep").write_text(
            "drive_c root placeholder for dry-run bundle\n",
            encoding="utf-8")
        (bundle_path / "logs/build.log").write_text(
            "dry-run bundle materialized; no Wine commands executed\n",
            encoding="utf-8")
    else:
        notes = [
            "Real build — Wine container execution populates the "
            "prefix directory and logs.",
        ]
        (bundle_path / "logs/build.log").write_text(
            "[cage] Build starting — container execution in progress.\n",
            encoding="utf-8")

    provenance = {
        "schemaVersion": "cage.bundle/v0",
        "createdAt": datetime.now(timezone.utc).isoformat(),
        "dryRun": dry_run,
        "builder": "cage-scaffold",
        "manifest": {
            "name": manifest.name,
            "version": manifest.version,
        },
        "runtime": runtime,
        "build": manifest.build.to_dict(),
        "compatibility": manifest.compatibility,
        "declaredProvenance": manifest.provenance,
        "operations": [{"id": op["id"], "moduleIndex": op.get("moduleIndex"),
                        "moduleType": op.get("moduleType"), "kind": op["kind"],
                        "metadata": op.get("metadata", {}), "unsafe": op["unsafe"]}
                       for op in plan],
        "modules": graph["modules"],
        "notes": notes,
    }
    _write_json(bundle_path / "metadata/provenance.json", provenance)
    return provenance


def update_bundle_execution_metadata(
    bundle_path: Path,
    *,
    state: str,
    runnable: bool,
    dry_run: bool = False,
    materialized_prefix: bool | None = None,
    has_default_launch: bool | None = None,
    exit_code: int | None = None,
    error: str | None = None,
    log_excerpt: str | None = None,
) -> None:
    """Update status and coarse step evidence after container execution."""
    plan_path = bundle_path / "build" / "build-plan.json"
    phases = json.loads(plan_path.read_text(encoding="utf-8")).get("phases", [])
    current_status_path = bundle_path / "metadata" / "status.json"
    current_status = (
        json.loads(current_status_path.read_text(encoding="utf-8"))
        if current_status_path.exists()
        else {}
    )
    if materialized_prefix is None:
        materialized_prefix = bool(current_status.get("materializedPrefix", False))
    if has_default_launch is None:
        has_default_launch = bool(current_status.get("hasDefaultLaunch", False))
    success = state in {"build-passed", "runnable", "run-passed"}
    _write_status(
        bundle_path,
        state=state,
        dry_run=dry_run,
        runnable=runnable,
        materialized_prefix=materialized_prefix,
        has_default_launch=has_default_launch,
        exit_code=exit_code,
        error=error,
    )
    _write_step_evidence(
        bundle_path,
        phases,
        attempted=True,
        success=success,
        exit_code=exit_code,
        log_excerpt=log_excerpt,
    )


def _write_status(
    bundle_path: Path,
    *,
    state: str,
    dry_run: bool,
    runnable: bool,
    materialized_prefix: bool | None = None,
    has_default_launch: bool | None = None,
    exit_code: int | None = None,
    error: str | None = None,
) -> None:
    if state not in STATUS_STATES:
        raise ValueError(f"unsupported bundle status state: {state}")
    payload = {
        "schemaVersion": STATUS_SCHEMA_VERSION,
        "state": state,
        "dryRun": dry_run,
        "runnable": runnable,
        "materializedPrefix": materialized_prefix if materialized_prefix is not None else False,
        "hasDefaultLaunch": has_default_launch if has_default_launch is not None else False,
        "exitCode": exit_code,
        "error": error,
    }
    _write_json(bundle_path / "metadata" / "status.json", _drop_none(payload))


def _write_step_evidence(
    bundle_path: Path,
    phases: list[dict[str, object]],
    *,
    attempted: bool,
    success: bool,
    exit_code: int | None,
    log_excerpt: str | None,
) -> None:
    steps = []
    failed_receipt = bundle_path / "logs/failed-operation"
    failed_id = failed_receipt.read_text(encoding="utf-8").split(" ", 1)[0].strip() if failed_receipt.is_file() else None
    failed_seen = False
    for phase in phases:
        op_id = phase.get("id") or phase.get("phase")
        if failed_id:
            step_attempted = attempted and not failed_seen
            step_success = attempted and not failed_seen and op_id != failed_id
            if op_id == failed_id:
                failed_seen = True
        else:
            step_attempted, step_success = attempted, success if attempted else False
        windows_receipt = None
        if phase.get("moduleType") == "windows-service" and isinstance(op_id, str) and re.fullmatch(r"module-\d+-step-\d+", op_id):
            import hashlib
            from core.windows_receipt import read_completion, read_receipt
            path = bundle_path / "logs" / f"windows-service-{op_id}.txt"
            try:
                windows_receipt = read_receipt(path)
                detail = phase.get("metadata", {})
                if windows_receipt["restartRequested"] and detail.get("restart") == "wine-reboot":
                    try:
                        completed = read_completion(path.with_suffix(".restart.json"))
                        windows_receipt["restartCompleted"] = (
                            completed["receiptSha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
                            and completed["probeSha256"] == detail["restartProof"]["sha256"])
                    except (OSError, ValueError):
                        windows_receipt["restartCompleted"] = False
            except (OSError, ValueError):
                pass
        steps.append(_drop_none({
            "id": op_id,
            "phase": phase.get("phase"),
            "kind": phase.get("kind"),
            "description": phase.get("description"),
            "moduleIndex": phase.get("moduleIndex"),
            "moduleType": phase.get("moduleType"),
            "attempted": step_attempted,
            "success": step_success,
            "exitCode": exit_code if failed_id == op_id else None,
            "logPath": "logs/build.log",
            "windowsService": windows_receipt,
            "logExcerpt": log_excerpt,
        }))
    _write_json(
        bundle_path / "metadata" / "step-evidence.json",
        {
            "schemaVersion": STEP_EVIDENCE_SCHEMA_VERSION,
            "steps": steps,
        },
    )


def _drop_none(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if value is not None}


def _safe_name(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-_") or "bundle"


def _write_json(path: Path, payload: object) -> None:
    path.write_text(
        json.dumps(payload, indent=2, sort_keys=True) + "\n",
        encoding="utf-8")
