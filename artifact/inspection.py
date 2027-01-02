"""Inspect and verify Cage execution bundles.

Validate bundle and graph identity without starting Wine or a container engine.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import stat
from typing import Any, cast

import xml.etree.ElementTree as ET
from artifact.graph import DESKTOP_SCHEMA_VERSION

from core.chocolatey.assets.runtime_artifact import profile_identity
from core.windows_paths import audit_drive, prefix_target
from core.wine_prefix import WINE_PREFIX_PROVIDERS, registry_architecture

GRAPH_SCHEMA_VERSION = "cage.execution-graph/v0"
MANIFEST_SCHEMA_VERSIONS = {"cage.app/v0", "cage.app/v1"}
INSPECTION_SCHEMA_VERSION = "cage.bundle-inspection/v0"
VERIFICATION_SCHEMA_VERSION = "cage.bundle-verification/v0"
STATUS_SCHEMA_VERSION = "cage.bundle-status/v0"
STEP_EVIDENCE_SCHEMA_VERSION = "cage.step-evidence/v0"
PREFIX_MATERIALIZATION_SCHEMA_VERSION = "cage.prefix-materialization/v0"


def _valid_foundation_inventory(inventory):
    fields = {
        "directory": {"path", "mode", "type"},
        "file": {"path", "mode", "type", "bytes", "sha256"},
        "symlink": {"path", "mode", "type", "target"},
    }
    members = {}
    for row in inventory:
        kind = row["type"]
        if set(row) != fields.get(kind):
            return False
        path = PurePosixPath(row["path"])
        mode = row["mode"]
        if (path.is_absolute() or not path.parts or ".." in path.parts or path.as_posix() != row["path"]
                or "\0" in row["path"] or path in members or type(mode) is not int or not 0 <= mode <= 0o1777):
            return False
        if kind == "file":
            if (type(row["bytes"]) is not int or row["bytes"] < 0
                    or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
                return False
        elif kind == "symlink":
            target = PurePosixPath(row["target"])
            resolved = PurePosixPath(posixpath.normpath(path.parent / target))
            if target.is_absolute() or not row["target"] or "\0" in row["target"] or not resolved.parts or ".." in resolved.parts:
                return False
            if path == PurePosixPath("dosdevices/c:") and row["target"] != "../drive_c":
                return False
        members[path] = kind
    if any(path.parent.parts and members.get(path.parent) != "directory" for path in members):
        return False
    return all(members.get(PurePosixPath(name)) == kind for name, kind in (
        ("drive_c", "directory"), ("dosdevices", "directory"), ("dosdevices/c:", "symlink"),
        ("system.reg", "file"), ("user.reg", "file"),
    ))


def _native_mono_receipt(bundle):
    from artifact.desktop import stored_desktop_target
    from builder.desktop_mono import validate_requests
    from core.manifest import Manifest
    from foundations.desktop_mono import verify_construction, verify_seed_receipt
    try:
        path = bundle / "metadata/desktop-build.json"
        feed = bundle / "metadata/chocolatey-verified-inputs.json"
        seed = bundle / "metadata/native-mono-seed.json"
        packages = bundle / "metadata/chocolatey-package-evidence.json"
        if not all(_is_contained_regular_file(item, bundle / "metadata") for item in (path, feed, seed, packages)):
            return None
        receipt = json.loads(path.read_bytes())
        foundation = receipt["runtimeEvidence"]["foundation"]
        manifest = _load_json(bundle, "manifest.cage.json")
        if "compatibility" in manifest:
            manifest["compatibility"].pop("schemaVersion", None)
        recipe = Manifest.from_dict(manifest, stored=True)
        target = stored_desktop_target(recipe, receipt["target"], mono=True)
        construction = foundation["construction"]
        definition = verify_construction(construction, target, construction["format"])
        if (receipt["target"] != target or receipt["runtimeEvidence"]["commits"] != definition["targetCommits"]
                or receipt["runtimeEvidence"]["wineVersion"] != target["wineVersionOutput"]):
            return None
        for file, field in ((feed, "feedSha256"), (seed, "producerReceiptSha256"),
                            (packages, "packageEvidenceSha256"), (bundle / "build/run.sh", None)):
            expected = foundation[field] if field else receipt["buildScriptSha256"]
            if not _is_contained_regular_file(file, bundle) or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
                return None
        seed_receipt = json.loads(seed.read_bytes())
        verify_seed_receipt(seed_receipt, definition)
        source, requests = validate_requests(recipe)
        feed_record = json.loads(feed.read_bytes())
        if (seed_receipt["seedDigest"] != foundation["seedDigest"]
                or not _valid_foundation_inventory(seed_receipt["inventory"])
                or feed_record["schemaVersion"] != "cage.chocolatey-verified-inputs/v1"
                or feed_record["source"] != source
                or set(feed_record["packages"]) != {name for name, _, _ in requests}):
            return None
        for name, version, checksum in requests:
            package = feed_record["packages"][name]
            if (package["authority"] != "recipe-pinned-sha512"
                    or package["filename"] != f"{name.casefold()}.{version}.nupkg"
                    or package["receipt"] != {"version": version, "packageHashAlgorithm": "SHA512", "packageHash": checksum}):
                return None
        return foundation
    except (OSError, TypeError, KeyError, ValueError, AttributeError):
        return None
SUPPORTED_NETWORK_MODES = {"none", "bridge", "host"}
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

REQUIRED_FILES = [
    "manifest.cage.json",
    "prefix/drive_c",
    "runtime/runtime.json",
    "launch/entrypoint.json",
    "metadata/provenance.json",
    "metadata/graph.json",
    "metadata/status.json",
    "metadata/step-evidence.json",
    "build/build-plan.json",
    "logs/build.log",
]

JSON_FILES = [
    "manifest.cage.json",
    "runtime/runtime.json",
    "launch/entrypoint.json",
    "metadata/provenance.json",
    "metadata/graph.json",
    "metadata/status.json",
    "metadata/step-evidence.json",
    "build/build-plan.json",
]


def inspect_bundle(bundle_path: Path | str) -> dict[str, Any]:
    """Return a structured summary for a valid-enough Cage bundle."""
    from artifact.revisions import read_build

    bundle = Path(bundle_path)
    manifest, graph, provenance, fields = read_build(bundle)
    runtime = _load_json(bundle, "runtime/runtime.json")
    launch = _load_json(bundle, "launch/entrypoint.json")
    status = _load_json(bundle, "metadata/status.json")
    step_evidence = _load_json(bundle, "metadata/step-evidence.json")
    build_plan = _load_json(bundle, "build/build-plan.json")

    application = graph.get("application") or {
        "name": manifest.get("name"),
        "version": manifest.get("version"),
    }

    return {
        **fields,
        "schemaVersion": INSPECTION_SCHEMA_VERSION,
        "bundle": str(bundle),
        "application": application,
        "artifact": graph.get("artifact", {"kind": "cage.bundle", "path": "."}),
        "runtime": {
            "manifest": runtime,
            "builder": graph.get("builderRuntime", {}),
            "runner": graph.get("runnerRuntime", {}),
            **({"executionTarget": graph["executionTarget"], "recipeRuntime": graph.get("recipeRuntime", {})}
               if graph.get("executionTarget") else {}),
        },
        "graphics": graph.get("graphics", {}),
        "launch": launch,
        "compatibility": graph.get("compatibility", {}),
        "graph": {
            "path": "metadata/graph.json",
            "schemaVersion": graph.get("schemaVersion"),
            "nodes": len(graph.get("nodes", [])),
            "edges": len(graph.get("edges", [])),
        },
        "build": {
            "planPath": "build/build-plan.json",
            "phaseCount": len(build_plan.get("phases", [])),
            "status": status,
            "stepEvidencePath": "metadata/step-evidence.json",
            "stepEvidenceCount": len(step_evidence.get("steps", [])),
        },
        "runnable": bool(status.get("runnable")),
        "provenance": {
            "path": "metadata/provenance.json",
            "schemaVersion": provenance.get("schemaVersion"),
            "dryRun": provenance.get("dryRun"),
            "createdAt": provenance.get("createdAt"),
        },
        "files": {rel: _file_summary(bundle / rel) for rel in REQUIRED_FILES},
    }


def _prefix_path_for_windows_path(prefix: Path, value: str) -> Path | None:
    try:
        return prefix_target(prefix, value)
    except (OSError, ValueError):
        return None


def _has_symlink_ancestor(path: Path) -> bool:
    current = path.absolute()
    while True:
        if current.is_symlink():
            return True
        parent = current.parent
        if parent == current:
            return False
        current = parent


def _is_contained_regular_file(path: Path | None, root: Path) -> bool:
    if path is None or _has_symlink_ancestor(root) or _has_symlink_ancestor(path):
        return False
    absolute_path = Path(os.path.abspath(path))
    absolute_root = Path(os.path.abspath(root))
    if not absolute_path.is_relative_to(absolute_root) or not absolute_path.is_file():
        return False
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def verify_prefix_materialization(
    bundle_path: Path | str,
    *,
    manifest: dict[str, Any] | None = None,
    runtime_target: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Verify the canonical prefix and application-specific readiness gates."""
    bundle = Path(bundle_path)
    prefix = bundle / "prefix"
    manifest_payload = manifest if manifest is not None else _load_json(bundle, "manifest.cage.json")
    metadata_path = bundle / "metadata" / "prefix-materialization.json"
    metadata: dict[str, Any] = {}
    metadata_error: str | None = None
    if metadata_path.exists():
        try:
            metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            metadata_error = str(exc)

    files = ([path.lstat() for path in prefix.rglob("*") if not path.is_symlink() and path.is_file()]
             if not _has_symlink_ancestor(prefix) else [])
    actual_file_count = len(files)
    actual_byte_size = sum(file.st_size for file in files if stat.S_ISREG(file.st_mode))
    placeholder = prefix / "drive_c" / ".keep"
    recorded_count = metadata.get("fileCount")
    recorded_size = metadata.get("byteSize")
    materialization_ok = (
        metadata_error is None
        and metadata.get("schemaVersion") == PREFIX_MATERIALIZATION_SCHEMA_VERSION
        and metadata.get("completed") is True
        and type(recorded_count) is int
        and recorded_count > 1
        and recorded_count == actual_file_count
        and type(recorded_size) is int
        and recorded_size > 0
        and actual_byte_size > 0
        and not placeholder.exists()
        and (prefix / "drive_c").is_dir()
    )
    checks: list[dict[str, Any]] = [{
        "id": "prefix-materialization",
        "ok": materialization_ok,
        "message": "canonical prefix was materialized after build verification" if materialization_ok else "canonical prefix lacks trustworthy materialization evidence",
        "details": {
            "metadataPath": "metadata/prefix-materialization.json",
            "metadataError": metadata_error,
            "recordedFileCount": recorded_count,
            "actualFileCount": actual_file_count,
            "recordedByteSize": recorded_size,
            "actualFileByteSize": actual_byte_size,
            "placeholderPresent": placeholder.exists(),
        },
    }]
    if materialization_ok:
        if (manifest_payload.get("runtime") or {}).get("provider") in WINE_PREFIX_PROVIDERS:
            expected_arch = (runtime_target["prefixArchitecture"] if runtime_target else
                             (manifest_payload.get("compatibility") or {}).get("arch"))
            architecture = None
            registry_error = None
            try:
                architecture = registry_architecture(prefix, expected_arch)
            except ValueError as exc:
                registry_error = str(exc)
            checks.append({
                "id": "wine-prefix-registry",
                "ok": registry_error is None,
                "message": registry_error or "materialized Wine registry matches expected prefix architecture",
                "details": {"architecture": architecture, "expectedArchitecture": expected_arch},
            })
        try:
            collisions = audit_drive(prefix / "drive_c").collisions
            collision_error = ""
        except (OSError, ValueError) as exc:
            collisions = []
            collision_error = str(exc)
        checks.append({
            "id": "windows-path-collisions",
            "ok": not (collisions or collision_error),
            "message": ("canonical C: drive has no ambiguous Windows names" if not (collisions or collision_error)
                        else "canonical C: drive has ambiguous or unreadable Windows paths"),
            "details": {"collisions": collisions, "error": collision_error},
        })

    modules_value = manifest_payload.get("modules")
    modules = modules_value if isinstance(modules_value, list) else []
    requires_chocolatey = any(
        isinstance(module, dict) and module.get("type") == "chocolatey"
        for module in modules
    )
    choco_path: Path | None = None
    choco_interface_error: str | None = None
    choco_windows_path: str | None = None
    if requires_chocolatey:
        foundation_manifest_path = bundle / "metadata" / "foundation-manifest.json"
        try:
            if _native_mono_receipt(bundle):
                choco_windows_path = r"C:\ProgramData\chocolatey\choco.exe"
            else:
                foundation_manifest = json.loads(foundation_manifest_path.read_text(encoding="utf-8"))
                interfaces = foundation_manifest.get("interfaces")
                chocolatey = interfaces.get("chocolatey") if isinstance(interfaces, dict) else None
                if not isinstance(chocolatey, dict):
                    raise ValueError("Chocolatey interface is missing")
                choco_windows_path = chocolatey.get("windowsPath")
            if not isinstance(choco_windows_path, str):
                raise ValueError("Chocolatey Windows path is missing")
            choco_path = _prefix_path_for_windows_path(prefix, choco_windows_path)
            if choco_path is None:
                raise ValueError("Chocolatey Windows path is invalid")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            choco_interface_error = str(exc)
    choco_ok = not requires_chocolatey or (
        choco_interface_error is None
        and _is_contained_regular_file(choco_path, prefix)
    )
    checks.append({
        "id": "chocolatey-readiness",
        "ok": choco_ok,
        "required": requires_chocolatey,
        "message": "manifest-declared Chocolatey executable exists" if requires_chocolatey and choco_ok else "Chocolatey is not required" if not requires_chocolatey else "manifest-declared Chocolatey executable is missing",
        "details": {
            "path": str(choco_path) if choco_path else None,
            "windowsPath": choco_windows_path,
            "manifestPath": "metadata/foundation-manifest.json",
            "interfaceError": choco_interface_error,
        },
    })

    launch_value = manifest_payload.get("launch")
    launch = launch_value if isinstance(launch_value, dict) else {}
    entrypoint = launch.get("entrypoint")
    launch_path = _prefix_path_for_windows_path(prefix, entrypoint) if isinstance(entrypoint, str) else None
    launch_ok = _is_contained_regular_file(launch_path, prefix)
    if launch_ok and runtime_target:
        from compat.static_analysis import pe_file_machine
        from runtime.catalog import guest_machine
        try:
            matches = pe_file_machine(launch_path) == guest_machine(runtime_target)
        except (OSError, ValueError):
            matches = False
        checks.append({"id": "launch-machine", "ok": matches,
                       "message": "entrypoint matches declared PE machine" if matches else
                                  "entrypoint does not match declared PE machine"})
    checks.append({
        "id": "launch-executable",
        "ok": launch_ok,
        "required": True,
        "message": "declared launch executable exists in canonical prefix" if launch_ok else "declared launch executable is missing from canonical prefix",
        "details": {"entrypoint": entrypoint, "resolvedPath": str(launch_path) if launch_path else None},
    })

    return {
        "valid": all(check["ok"] for check in checks),
        "materialized": materialization_ok,
        "launchExecutable": str(launch_path) if launch_path else None,
        "fileCount": actual_file_count,
        "byteSize": actual_byte_size,
        "checks": checks,
    }


ARCHIVE_RUNNER_ERROR = "historical archive-runner bundles are unsupported; rebuild with the carrier's Wine runtime"


def archive_runner_declared(manifest, runtime, graph):
    fields = {"runnerSource", "runnerUrl", "runnerSha256", "runnerArch"}
    recipe_runtime = manifest.get("runtime") or {}
    return recipe_runtime.get("runner") is not None or any(
        fields.intersection(record or {})
        for record in (recipe_runtime, runtime, graph.get("builderRuntime"), graph.get("runnerRuntime"))
    )


def verify_bundle(bundle_path: Path | str) -> dict[str, Any]:
    """Validate a Cage bundle and return machine-readable results."""
    return verify_bundle_with_native_plan(bundle_path)[0]


def verify_bundle_with_native_plan(bundle_path: Path | str) -> tuple[dict[str, Any], dict | None]:
    """Keep the verified ARM launch plan available to the caller without publishing it in the report."""
    bundle = Path(bundle_path)
    checks: list[dict[str, Any]] = []
    errors: list[str] = []
    warnings: list[str] = []

    def add_check(check_id: str, ok: bool, message: str,
                  *, details: dict[str, Any] | None = None,
                  error: str | None = None,
                  warning: str | None = None) -> None:
        check: dict[str, Any] = {"id": check_id, "ok": ok, "message": message}
        if details:
            check["details"] = details
        checks.append(check)
        if not ok and error:
            errors.append(error)
        if warning:
            warnings.append(warning)

    bundle_is_dir = bundle.exists() and bundle.is_dir() and not _has_symlink_ancestor(bundle)
    add_check(
        "bundle-directory",
        bundle_is_dir,
        "bundle path exists as a directory without symlink aliases" if bundle_is_dir
        else "bundle path is missing, not a directory, or reached through a symlink",
        error=f"bundle path is missing or not a directory: {bundle}",
    )

    missing = [rel for rel in REQUIRED_FILES if not (bundle / rel).exists()]
    add_check(
        "required-files",
        not missing,
        "all required bundle files are present" if not missing
        else "bundle is missing required files",
        details={"missing": missing} if missing else None,
    )
    for rel in missing:
        errors.append(f"missing required file: {rel}")

    parsed: dict[str, Any] = {}
    json_errors: list[str] = []
    for rel in JSON_FILES:
        path = bundle / rel
        if not path.exists():
            continue
        try:
            parsed[rel] = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            json_errors.append(f"invalid JSON in {rel}: {exc}")
    add_check(
        "json-readable",
        not json_errors,
        "bundle JSON files parse successfully" if not json_errors
        else "one or more bundle JSON files are invalid",
        details={"errors": json_errors} if json_errors else None,
    )
    errors.extend(json_errors)

    manifest = parsed.get("manifest.cage.json", {})
    runtime = parsed.get("runtime/runtime.json", {})
    launch = parsed.get("launch/entrypoint.json", {})
    graph = parsed.get("metadata/graph.json", {})
    provenance = parsed.get("metadata/provenance.json", {})
    status = parsed.get("metadata/status.json", {})
    step_evidence = parsed.get("metadata/step-evidence.json", {})
    build_plan = parsed.get("build/build-plan.json", {})

    if "appBuild" in provenance:
        from artifact.revisions import validate_revision
        try:
            validate_revision(provenance["appBuild"], manifest, graph)
        except (ValueError, KeyError, AttributeError, TypeError) as exc:
            add_check("app-revision", False, "invalid application revision", error=str(exc))
        else:
            add_check("app-revision", True, "revision matches the resolved recipe and archives")

    add_check(
        "manifest-schema",
        manifest.get("schemaVersion") in MANIFEST_SCHEMA_VERSIONS,
        "manifest schema is supported Cage v0",
        error="manifest schemaVersion must be one of: " + ", ".join(sorted(MANIFEST_SCHEMA_VERSIONS)),
    )
    add_check(
        "provenance-schema",
        provenance.get("schemaVersion") == "cage.bundle/v0",
        "provenance schema is cage.bundle/v0",
        error="metadata/provenance.json schemaVersion must be cage.bundle/v0",
    )
    add_check(
        "graph-schema",
        (graph.get("schemaVersion") == GRAPH_SCHEMA_VERSION and not graph.get("executionTarget"))
        or graph.get("schemaVersion") == DESKTOP_SCHEMA_VERSION,
        "graph uses a supported container or desktop contract",
        error="metadata/graph.json schemaVersion is unsupported",
    )
    add_check(
        "build-plan-phases",
        isinstance(build_plan.get("phases"), list) and bool(build_plan.get("phases")),
        "build plan contains phases",
        error="build/build-plan.json must contain a non-empty phases list",
    )
    status_ok = (
        status.get("schemaVersion") == STATUS_SCHEMA_VERSION
        and status.get("state") in STATUS_STATES
        and isinstance(status.get("runnable"), bool)
        and isinstance(status.get("materializedPrefix"), bool)
        and isinstance(status.get("hasDefaultLaunch"), bool)
    )
    add_check(
        "artifact-status",
        status_ok,
        "bundle status declares lifecycle state and runnability",
        details={"state": status.get("state"), "runnable": status.get("runnable")},
        error="metadata/status.json must declare supported state, runnable, materializedPrefix, and hasDefaultLaunch values",
    )
    step_evidence_ok = (
        step_evidence.get("schemaVersion") == STEP_EVIDENCE_SCHEMA_VERSION
        and isinstance(step_evidence.get("steps"), list)
    )
    add_check(
        "step-evidence",
        step_evidence_ok,
        "bundle records per-step evidence shell execution can refine",
        details={"stepCount": len(step_evidence.get("steps", [])) if isinstance(step_evidence.get("steps"), list) else None},
        error="metadata/step-evidence.json must contain a steps list",
    )

    expected_app = {
        "name": manifest.get("name"),
        "version": manifest.get("version"),
    }
    add_check(
        "graph-application-match",
        graph.get("application") == expected_app,
        "graph application matches manifest name/version",
        details={"expected": expected_app, "actual": graph.get("application")},
        error="graph application does not match manifest name/version",
    )

    graph_builder = graph.get("builderRuntime", {})
    graph_runner = graph.get("runnerRuntime", {})
    execution = manifest.get("execution")
    runtime_target = None
    if (isinstance(execution, dict) and "runtimeTargets" in execution) or "runtimeTarget" in provenance:
        from core.manifest import Manifest
        try:
            selected = provenance["runtimeTarget"]
            declared = Manifest.from_dict(manifest, stored=True).for_target(selected["architecture"])
            target = runtime.get("executionTarget") or runtime
            binding_ok = (declared.runtime_target == selected
                          and selected["architecture"] == target.get("architecture", "x86_64")
                          and (selected["provider"], selected["version"]) == (runtime["provider"], runtime["version"]))
        except (AttributeError, KeyError, TypeError, ValueError):
            binding_ok = False
        if binding_ok:
            runtime_target = selected
        add_check("runtime-target", binding_ok, "runtime matches the selected declared target",
                  error="runtime does not match the declared target")
    add_check(
        "builtin-wine-runtime",
        not archive_runner_declared(manifest, runtime, graph),
        "bundle uses the carrier's Wine runtime",
        error=ARCHIVE_RUNNER_ERROR,
    )
    runtime_pair = {
        "provider": runtime.get("provider"),
        "version": runtime.get("version"),
        "image": runtime.get("ociImage") or runtime.get("localOciImage"),
        "digest": runtime.get("digest"),
        "environment": runtime.get("environment"),
    }
    builder_pair = {
        "provider": graph_builder.get("provider"),
        "version": graph_builder.get("version"),
        "image": graph_builder.get("image") or graph_builder.get("ociImage") or graph_builder.get("localOciImage"),
        "digest": graph_builder.get("digest"),
        "environment": graph_builder.get("environment"),
    }
    runner_pair = {
        "provider": graph_runner.get("provider"),
        "version": graph_runner.get("version"),
        "image": graph_runner.get("image") or graph_runner.get("ociImage") or graph_runner.get("localOciImage"),
        "digest": graph_runner.get("digest"),
        "environment": graph_runner.get("environment"),
    }
    runtime_match = runtime_pair == builder_pair == runner_pair
    add_check(
        "graph-runtime-match",
        runtime_match,
        "runtime.json matches graph builderRuntime and runnerRuntime",
        details={
            "runtime": runtime_pair,
            "builderRuntime": builder_pair,
            "runnerRuntime": runner_pair,
        },
        error="runtime.json must match graph builderRuntime and runnerRuntime provider/version/image/digest",
    )

    foundation_artifacts: list[dict[str, Any]] = []
    foundation_module_count = 0
    for module in manifest.get("modules", []):
        if not isinstance(module, dict) or module.get("type") != "chocolatey":
            continue
        foundation_module_count += 1
        install = module.get("install")
        artifact = install.get("runtimeArtifact") if isinstance(install, dict) else None
        if isinstance(artifact, dict):
            foundation_artifacts.append(artifact)
    native_mono = _native_mono_receipt(bundle) if graph.get("schemaVersion") == DESKTOP_SCHEMA_VERSION else None
    foundation_trust_ok = foundation_module_count == 0
    expected_foundation_image = None
    if foundation_module_count and native_mono:
        foundation_trust_ok = foundation_module_count == 1 and not foundation_artifacts
    elif foundation_module_count:
        blocked_dry_run = (
            not foundation_artifacts
            and provenance.get("dryRun") is True
            and status.get("state") == "planned"
            and status.get("runnable") is False
        )
        try:
            identities = {profile_identity(artifact) for artifact in foundation_artifacts}
        except (KeyError, TypeError, ValueError):
            identities = set()
        artifact = (foundation_artifacts[0]
                    if len(foundation_artifacts) == foundation_module_count and len(identities) == 1 else None)
        expected_foundation_image = artifact.get("wineImage") if artifact else None
        expected_environment = artifact.get("environment") if artifact else None
        expected_digest = (
            expected_foundation_image.rsplit("@sha256:", 1)[1]
            if isinstance(expected_foundation_image, str) and "@sha256:" in expected_foundation_image
            else None
        )
        from runtime.catalog import is_release_candidate
        from core.chocolatey.assets.runtime_artifact import matches_runner_target

        recipe_runtime = manifest.get("runtime")
        recipe_runtime = recipe_runtime if isinstance(recipe_runtime, dict) else {}
        bound_version = runtime_pair["version"]
        candidate_version = (
            isinstance(bound_version, str)
            and recipe_runtime.get("channel") == "development"
            and recipe_runtime.get("version") == bound_version
            and recipe_runtime.get("image") == expected_foundation_image
            and is_release_candidate(runtime_pair["provider"], bound_version, "development", expected_foundation_image)
        )
        target = artifact.get("runnerTarget") if artifact else None
        correct_version = (
            matches_runner_target(target, runtime_pair["provider"], recipe_runtime.get("channel"),
                                  bound_version, recipe_runtime.get("image"))
            if target else artifact is not None and (bound_version == "11.0" or candidate_version)
            and artifact.get("wineVersions") == [f"wine-{bound_version}"]
        )
        foundation_trust_ok = blocked_dry_run or (
            artifact is not None
            and correct_version
            and expected_environment == {"WINEDLLOVERRIDES": ""}
            and expected_foundation_image is not None
            and all(pair["image"] == expected_foundation_image for pair in (runtime_pair, builder_pair, runner_pair))
            and all(pair["digest"] == expected_digest for pair in (runtime_pair, builder_pair, runner_pair))
            and all(pair["environment"] == expected_environment for pair in (runtime_pair, builder_pair, runner_pair))
        )
    add_check(
        "foundation-trust-root",
        foundation_trust_ok,
        "runtime metadata is anchored to the serialized foundation profile",
        details={"manifestArtifacts": foundation_artifacts, "runtime": runtime_pair,
                 "builderRuntime": builder_pair, "runnerRuntime": runner_pair},
        error="Foundation metadata must match one serialized producer profile image, digest, Wine version, and environment",
    )

    requested_packages: list[str] = []
    for module in manifest.get("modules", []):
        if isinstance(module, dict) and module.get("type") == "chocolatey":
            install = module.get("install")
            packages = module.get("packages") if module.get("packages") is not None else install.get("packages") if isinstance(install, dict) else None
            if isinstance(packages, list) and all(isinstance(package, str) for package in packages):
                requested_packages.extend(packages)
    requires_package_evidence = bool(requested_packages) and not (
        provenance.get("dryRun") is True and status.get("state") == "planned"
    )
    evidence_path = bundle / "metadata" / "chocolatey-package-evidence.json"
    evidence_error = None
    evidence: dict[str, Any] = {}
    if requires_package_evidence:
        try:
            if evidence_path.is_symlink() or not _is_contained_regular_file(evidence_path, bundle / "metadata"):
                raise ValueError("evidence path is not a contained regular file")
            evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            evidence_error = "missing" if isinstance(exc, FileNotFoundError) else str(exc)
    evidence_requested = evidence.get("requested") if isinstance(evidence, dict) else None
    expected_sources = {
        module.get("packageSource", "https://community.chocolatey.org/api/v2/")
        for module in manifest.get("modules", [])
        if isinstance(module, dict) and module.get("type") == "chocolatey"
    }
    expected_authority = "recipe-pinned-sha512" if native_mono else "host-resolved-public-feed-receipt"
    native_requests = {
        package["id"]: (package["version"], package["sha512"])
        for module in manifest.get("modules", []) if native_mono and module.get("type") == "chocolatey"
        for package in (module.get("packages") or (module.get("install") or {}).get("packages") or [])
        if isinstance(package, dict) and {"id", "version", "sha512"} <= package.keys()
    }

    def package_bytes_match(item: dict[str, Any]) -> bool:
        hash_re = r"^[0-9a-f]{64}$"
        files: dict[str, bytes] = {}
        for path_key, hash_key in (("nuspecPath", "nuspecSha256"), ("nupkgPath", "nupkgSha256")):
            relative = item.get(path_key)
            expected_hash = item.get(hash_key)
            if not isinstance(relative, str) or not relative or not isinstance(expected_hash, str):
                return False
            if re.fullmatch(hash_re, expected_hash) is None:
                return False
            candidate = bundle / "prefix/drive_c/ProgramData/chocolatey/lib" / relative
            if not _is_contained_regular_file(candidate, bundle / "prefix/drive_c/ProgramData/chocolatey/lib"):
                return False
            data = candidate.read_bytes()
            files[path_key] = data
            if hashlib.sha256(data).hexdigest() != expected_hash:
                return False
        try:
            root = ET.fromstring(files["nuspecPath"])
        except ET.ParseError:
            return False
        metadata = next((child for child in root if child.tag.rsplit("}", 1)[-1] == "metadata"), None)
        if metadata is None:
            return False
        nuspec = {child.tag.rsplit("}", 1)[-1]: (child.text or "").strip() for child in metadata}
        receipt = item.get("feedReceipt")
        return (
            item.get("authority") == expected_authority
            and isinstance(receipt, dict)
            and receipt.get("packageHashAlgorithm") == "SHA512"
            and isinstance(receipt.get("packageHash"), str)
            and re.fullmatch(r"^[0-9a-f]{128}$", receipt["packageHash"]) is not None
            and hashlib.sha512(files["nupkgPath"]).hexdigest() == receipt["packageHash"]
            and nuspec.get("id", "").casefold() == str(item.get("id", "")).casefold()
            and nuspec.get("version") == item.get("version") == receipt.get("version")
            and (not native_mono or (
                native_requests.get(item.get("id")) == (receipt["version"], receipt["packageHash"])
                and item.get("verifiedBeforeExecution") is True
            ))
        )

    evidence_ok = not requires_package_evidence
    if requires_package_evidence:
        return_codes = evidence.get("returnCodes") if isinstance(evidence, dict) else None
        return_codes_ok = (
            isinstance(return_codes, dict)
            and set(return_codes) == {"install", "settle", "query"}
            and all(type(return_codes[name]) is int and return_codes[name] == 0 for name in return_codes)
        )
        requested_shape_ok = (
            isinstance(evidence_requested, list)
            and all(isinstance(item, dict) for item in evidence_requested)
        )
        requested_items = cast(list[dict[str, Any]], evidence_requested) if requested_shape_ok else []
        evidence_ok = (
            evidence_error is None
            and isinstance(evidence, dict)
            and evidence.get("schemaVersion") == "cage.chocolatey-package-evidence/v0"
            and evidence.get("status") == "passed"
            and evidence.get("authority") == expected_authority
            and evidence.get("checks") == {"requestedPackages": True}
            and len(expected_sources) == 1
            and evidence.get("sourceUrl") in expected_sources
            and return_codes_ok
            and requested_shape_ok
            and [item.get("id") for item in requested_items] == requested_packages
            and all(
                item.get("observed") is True
                and isinstance(item.get("version"), str)
                and bool(item["version"].strip())
                and package_bytes_match(item)
                for item in requested_items
            )
        )
    add_check(
        "chocolatey-package-evidence",
        evidence_ok,
        "requested Chocolatey packages have exact installed-version evidence" if evidence_ok and requires_package_evidence
        else "Chocolatey package evidence is not required" if not requires_package_evidence
        else "requested Chocolatey package evidence is missing, malformed, failed, or mismatched",
        details={"path": "metadata/chocolatey-package-evidence.json", "requested": requested_packages,
                 "error": evidence_error, "evidence": evidence if evidence else None},
        error="metadata/chocolatey-package-evidence.json must prove every requested Chocolatey package and version"
        if requires_package_evidence else None,
    )

    manifest_runtime = manifest.get("runtime") if isinstance(manifest.get("runtime"), dict) else {}
    manifest_network = manifest_runtime["network"] if "network" in manifest_runtime else "none"
    network_shape_ok = True
    if manifest.get('schemaVersion') == 'cage.app/v1':
        # v1 serializes network intent only in permissions. The portable
        # desktop graph records its offline build runtime; the OCI graph keeps
        # the normalized default launch scope. Local decisions apply at launch.
        from core.capabilities import normalize
        try:
            contract = normalize(manifest.get('id'), manifest.get('execution'), manifest.get('permissions'),
                                 manifest.get('desktop', {}).get('id'))
            requested_network = any(item['kind'] == 'network' for item in contract['permissions']['requests'])
            manifest_network = ('host' if requested_network else 'none') if graph.get('schemaVersion') != DESKTOP_SCHEMA_VERSION else 'none'
            network_shape_ok = 'network' not in manifest_runtime
        except (ValueError, TypeError, KeyError):
            network_shape_ok = False
    runner_network = graph_runner["network"] if "network" in graph_runner else "none"
    network_ok = (
        network_shape_ok
        and isinstance(manifest_network, str)
        and isinstance(runner_network, str)
        and manifest_network in SUPPORTED_NETWORK_MODES
        and runner_network in SUPPORTED_NETWORK_MODES
        and manifest_network == runner_network
    )
    add_check(
        "runtime-network-match",
        network_ok,
        "manifest runtime.network matches graph runnerRuntime.network",
        details={
            "manifestRuntimeNetwork": manifest_network,
            "runnerRuntimeNetwork": runner_network,
            "allowed": sorted(SUPPORTED_NETWORK_MODES),
        },
        error="manifest runtime.network must match graph runnerRuntime.network and use a supported mode",
    )

    graph_launch = graph.get("launch", {})
    manifest_launch = manifest.get("launch")

    def launch_contract(value: Any) -> dict[str, Any]:
        if not isinstance(value, dict) or not isinstance(value.get("entrypoint"), str):
            return {}
        contract = {
            "entrypoint": value["entrypoint"],
            "args": value.get("args", []),
            "env": value.get("env", {}),
        }
        if value.get("workingDirectory") is not None:
            contract["workingDirectory"] = value["workingDirectory"]
        return contract

    expected_launch = launch_contract(manifest_launch)
    serialized_launch = launch_contract(launch)
    resolved_launch = launch_contract(graph_launch)
    launch_match = resolved_launch == serialized_launch == expected_launch
    add_check(
        "launch-match",
        launch_match,
        "graph launch contract matches launch/entrypoint.json",
        details={
            "manifest": expected_launch,
            "launch": serialized_launch,
            "graph": resolved_launch,
        },
        error="graph launch contract does not match launch/entrypoint.json",
    )

    compatibility = graph.get("compatibility", {})
    add_check(
        "exact-runtime-policy",
        compatibility.get("requiresExactRuntime") is True,
        "graph requires exact runtime compatibility",
        error="graph compatibility.requiresExactRuntime must be true for v0 bundles",
    )

    graphics = graph.get("graphics", {})
    modes = graphics.get("supportedModes", [])
    desktop_graph = graph.get("schemaVersion") == DESKTOP_SCHEMA_VERSION
    native_graph = graph.get("runnerRuntime", {}).get("sessionContract") == "cage.native-wine/v1"
    graphics_ok = (graphics.get("defaultMode") == "desktop" and modes == ["desktop"]
                   if desktop_graph else graphics.get("defaultMode") in modes and
                   ({"headless", "desktop"} == set(modes) if native_graph else {"headless", "selkies"}.issubset(set(modes))))
    if native_graph:
        from runtime.arm64ec import existing_runtime_target
        try:
            existing_runtime_target(runtime.get('executionTarget'))
            recognized_target = True
        except ValueError:
            recognized_target = False
        graphics_ok = (graphics_ok and recognized_target
                       and graph.get("builderRuntime", {}).get("executionTarget") == runtime.get("executionTarget")
                       and graph.get("runnerRuntime", {}).get("executionTarget") == runtime.get("executionTarget")
                       and runtime.get("architecture") == "aarch64" and graphics.get("sessionBackend") == "x11")
    add_check(
        "graphics-contract",
        graphics_ok,
        "graph supports its declared execution target graphics modes",
        details={"defaultMode": graphics.get("defaultMode"), "supportedModes": modes},
        error=("graph graphics must match its desktop contract" if desktop_graph
               else "graph graphics must include defaultMode and support headless and selkies"),
    )
    native_plan = None
    if native_graph and status.get("runnable") is True:
        try:
            from runtime.arm64ec import verified_native_plan
            native_plan = verified_native_plan(bundle)
            native_seal_ok = True
            native_seal_error = None
        except (OSError, ValueError, KeyError, TypeError) as exc:
            native_seal_ok = False
            native_seal_error = str(exc)
        add_check("native-prefix-seal", native_seal_ok, "native ARM prefix and runtime identity are sealed",
                  error="native ARM prefix seal failed: " + str(native_seal_error) if not native_seal_ok else None)
    if desktop_graph:
        from runtime.desktop_launch import digest_json, verify_inventory
        try:
            target = _load_json(bundle, "metadata/execution-target.json")
            receipt = _load_json(bundle, "metadata/desktop-build.json")
            if any((bundle / rel).is_symlink() for rel in ("metadata/execution-target.json", "metadata/desktop-build.json")):
                raise ValueError("linked desktop target receipts")
            desktop_ok = (
                target.get("schemaVersion") == "cage.desktop-runtime/v0"
                and target == graph.get("executionTarget") == runtime.get("executionTarget")
                and target == graph_builder.get("executionTarget") == graph_runner.get("executionTarget") == receipt.get("target")
                and digest_json(target) == runtime.get("targetDigest") == graph_runner.get("targetDigest")
                and receipt.get("manifestDigest") == digest_json(manifest)
                and receipt.get("seedDigest") == digest_json(receipt.get("inventory"))
                and not runtime_pair["image"] and not builder_pair["image"] and not runner_pair["image"]
            )
            verify_inventory(bundle / "prefix", receipt.get("inventory", []))
            from core.icon_sources import external, normalize_icon, read_artwork, check_digest, MAX_BINARY
            desktop = manifest.get("desktop") or {}
            spec = normalize_icon(desktop["icon"]) if "icon" in desktop else None
            if external(spec):
                if "sha256" not in spec:
                    raise ValueError("missing icon pin")
                check_digest(spec, read_artwork(bundle / "metadata/icon-source", MAX_BINARY))
            if native_mono:
                desktop_ok = desktop_ok and native_mono["construction"]["target"] == target
        except (OSError, ValueError, KeyError, TypeError):
            desktop_ok = False
        add_check("desktop-target-integrity", desktop_ok,
                  "desktop runtime and seed match their sealed identities",
                  error="desktop target or payload is missing, inconsistent or modified")

    node_ids = {node.get("id") for node in graph.get("nodes", [])}
    graph_nodes_ok = {"artifact:bundle", "launch:entrypoint", "prefix:wineprefix"}.issubset(node_ids)
    add_check(
        "graph-required-nodes",
        graph_nodes_ok,
        "graph contains required artifact, launch, and prefix nodes",
        details={"required": ["artifact:bundle", "launch:entrypoint", "prefix:wineprefix"]},
        error="graph is missing one or more required nodes",
    )

    from artifact.linux_state import declared_outputs, linux_state_identity
    try:
        output_paths = declared_outputs(bundle)
        needs_snapshot = bool(output_paths) and status.get("state") not in {"planned", "source-failed", "build-running", "build-failed"}
        if needs_snapshot:
            receipt = _load_json(bundle, "metadata/linux-state.json")
            base_image = graph["runnerRuntime"]["image"]
            linux_ok = (receipt.get("schemaVersion") == "cage.linux-state/v0"
                        and receipt.get("outputs") == output_paths
                        and receipt.get("baseImage") == base_image
                        and receipt.get("derivedRuntimeImage") == linux_state_identity(bundle, base_image))
        else:
            linux_ok = True
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        linux_ok = False
    add_check("linux-artifact-state", linux_ok,
              "declared Linux outputs match their sealed image identity" if linux_ok else "Linux application state is missing or modified",
              error="declared Linux artifact outputs require intact sealed state")

    structural_valid = bool(checks) and all(check["ok"] for check in checks)
    prefix_verification = verify_prefix_materialization(bundle, manifest=manifest, runtime_target=runtime_target)
    runnability_checks = prefix_verification["checks"]
    materialized_prefix = (
        structural_valid
        and status.get("materializedPrefix") is True
        and prefix_verification.get("materialized") is True
    )
    has_default_launch = structural_valid and status.get("hasDefaultLaunch") is True
    from runtime.catalog import execution_error

    runtime_error = execution_error(graph.get("runnerRuntime") or {}) if structural_valid else None
    if runtime_error:
        warnings.append(runtime_error)
    runnable = (
        structural_valid
        and not runtime_error
        and status.get("runnable") is True
        and materialized_prefix
        and has_default_launch
        and all(check.get("ok") is True for check in runnability_checks)
    )
    state = status.get("state")
    if structural_valid and not runnable:
        warnings.append(f"bundle is structurally valid but not runnable yet (state={state})")
    if runnable:
        classification = "runnable-artifact"
    elif state == "planned" or provenance.get("dryRun"):
        classification = "dry-run-placeholder"
    elif state == "build-failed":
        classification = "failed-build-artifact"
    elif state == "verification-failed":
        classification = "failed-verification-artifact"
    elif state == "source-failed":
        classification = "failed-source-artifact"
    else:
        classification = "non-runnable-artifact"
    return {
        "schemaVersion": VERIFICATION_SCHEMA_VERSION,
        "bundle": str(bundle),
        "valid": structural_valid,
        "structuralValid": structural_valid,
        "runnable": runnable,
        "classification": classification,
        "status": {
            "state": state,
            "runnable": status.get("runnable"),
            "dryRun": status.get("dryRun"),
            "materializedPrefix": status.get("materializedPrefix"),
            "hasDefaultLaunch": status.get("hasDefaultLaunch"),
        },
        "checks": checks,
        "runnabilityChecks": runnability_checks,
        "prefix": {
            "fileCount": prefix_verification.get("fileCount"),
            "byteSize": prefix_verification.get("byteSize"),
            "launchExecutable": prefix_verification.get("launchExecutable"),
        },
        "errors": errors,
        "warnings": warnings,
    }, native_plan if runnable else None


def _load_json(bundle: Path, rel: str) -> dict[str, Any]:
    return json.loads((bundle / rel).read_text(encoding="utf-8"))


def _file_summary(path: Path) -> dict[str, Any]:
    exists = path.exists()
    return {
        "path": str(path),
        "exists": exists,
        "type": "directory" if exists and path.is_dir() else "file" if exists else None,
        "size": path.stat().st_size if exists and path.is_file() else None,
    }
