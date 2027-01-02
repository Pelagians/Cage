#!/usr/bin/env python3
"""Cage CLI — package and run Windows applications on Wine."""
from __future__ import annotations
import argparse, json, subprocess, sys
from dataclasses import replace
from pathlib import Path

from artifact.bundle import create_bundle, update_bundle_execution_metadata
from artifact.checkpoint import CheckpointError, inspect_checkpoint, resume_checkpoint
from artifact.oci import (
    OCIExportError,
    build_oci_image,
    create_oci_export_plan,
    export_oci_image,
    verify_oci_image_metadata,
)
from artifact.inspection import inspect_bundle, verify_bundle
from artifact.index import (
    ArtifactIndexError,
    default_index_path,
    list_artifacts,
    register_bundle,
    resolve_artifact,
    resolve_bundle_reference,
)
from artifact.kube import (
    KubeExportError,
    create_kube_export_plan,
    export_kube_manifest,
)
from builder.executor import execute_inside_container
from builder.pipeline import build_plan
from container.manager import (
    build_container,
    list_definitions,
    get_image_ref,
)
from compat.corpus import load_default_corpus
from compat.evidence import run_compat_test
from compat.failure_analysis import FailureAnalysisError, analyze_failure_path
from core.manifest import ManifestError, RuntimeSpec, load_manifest
from core.capabilities import CapabilityError
from core.sources import audit_manifest_sources, verify_manifest_sources
from core.media import MediaStageError, stage_media
from runtime.providers import list_providers, resolve_manifest_runtime, resolve_runtime
from runtime.launcher import RunError, build_run_plan, execute_run_plan
from runtime.desktop_launch import DesktopError
from artifact.storage import StorageError, storage_status, prune_storage, doctor


def cmd_revisions(args):
    from artifact import revision_ledger, storage
    manifest = load_manifest(Path(args.manifest))
    try:
        if args.operation == "plan":
            result = revision_ledger.plan(manifest, remote=args.remote, branch=args.branch,
                                          initialize=args.initialize)
        else:
            result = revision_ledger.publish(manifest, storage.read_json(Path(args.plan)),
                                             remote=args.remote, branch=args.branch)
    except (ValueError, OSError) as exc:
        print(f"cage: revision error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


def cmd_component_check(args):
    from artifact.components import check
    result = check(args.source, kind=args.format, online=args.online, engine=args.engine)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_apps(args):
    from artifact.installed import discover
    result = discover(getattr(args, 'app_id', None), installation=getattr(args, 'installation', None),
                      arch=getattr(args, 'arch', None), branch=getattr(args, 'branch', None))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 15 if result['issues'] else 0


def cmd_storage(args):
    options = dict(output_dir=args.output_dir, index_path=args.artifact_index,
                   build_dirs=args.build_dir, state_dirs=args.state_dir,
                   package_dirs=args.package_dir, tool_cache=args.tool_cache)
    try:
        if getattr(args, 'installed', False):
            options['installed'] = True
        if args.command == 'doctor':
            result = doctor(**options, required_free_mib=args.required_free_mib, bundle=args.bundle)
        elif args.storage_command == 'prune':
            result = prune_storage(**options, apply=args.apply, min_age_hours=args.min_age_hours)
        else:
            result = storage_status(**options)
    except OSError as exc:
        raise StorageError(str(exc)) from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    failed = result.get('healthy') is False or any(item.get('error') for item in result.get('builds', []))
    return 15 if failed else 0


# ---- manifest commands ----


def cmd_inspect(args):
    if getattr(args, "bundle", None) or getattr(args, "preview", None):
        if args.manifest != "icons" or not args.bundle:
            raise ManifestError("expected cage inspect icons BUNDLE [--preview [FILE]]")
        from artifact.desktop import create_desktop_export_plan
        from artifact.icons import installed_icon, preview
        bundle = Path(args.bundle).resolve()
        plan = create_desktop_export_plan(bundle)
        receipt = json.loads((bundle / "metadata/desktop-build.json").read_text())
        selection = installed_icon(bundle / "prefix", plan, inventory=receipt["inventory"],
                                   source=bundle / "metadata/icon-source", inspect=True)
        result = selection.report()
        if args.preview:
            try:
                preview(selection, args.preview)
            except (OSError, ValueError, ImportError) as exc:
                raise DesktopError(f"cannot render icon preview: {exc}") from exc
            result["preview"] = str(Path(args.preview).absolute())
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    manifest = load_manifest(Path(args.manifest)).for_target()
    from foundations.service import select

    payload = manifest.to_dict()
    runtime = manifest.runtime
    if runtime.foundation == "mono-chocolatey" and not (runtime.image or runtime.digest):
        # Native requests are bound by the selected desktop build target.
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    construction = select(manifest)
    if construction:
        payload["foundationConstruction"] = construction
        payload["resolvedRuntime"] = resolve_runtime(manifest.runtime).to_dict()
        payload["resolvedRuntime"]["ociImage"] = construction["target"]["image"]
    else:
        payload["resolvedRuntime"] = resolve_manifest_runtime(manifest).to_dict()
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def cmd_plan(args):
    manifest = load_manifest(Path(args.manifest)).for_target()
    manifest.require_container_build()
    from foundations.service import select

    construction = select(manifest, force=getattr(args, "local_foundation", False),
                          mono=getattr(args, "mono_foundation", False))
    if getattr(args, "ordered_history", False):
        from builder.compatibility_history import plan_history

        image = construction["target"]["image"] if construction else resolve_manifest_runtime(manifest).oci_image
        result = plan_history(manifest, image, construction, args.workspace)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if construction:
        print(json.dumps({"manifest": manifest.name, "version": manifest.version,
                          "foundationConstruction": construction, "applicationBuild": "after foundation verification"},
                         indent=2, sort_keys=True))
        return 0
    binding = resolve_manifest_runtime(manifest)
    result = {
        "manifest": manifest.name,
        "version": manifest.version,
        "runtimeProvider": binding.provider,
        "runtimeVersion": binding.version,
        "requestedRuntimeVersion": binding.requested_version,
        "resolvedRuntimeVersion": binding.resolved_version,
        "runner": binding.runner,
        "runnerVersion": binding.runner_version,
        "packageVersion": binding.package_version,
        "launcher": binding.launcher,
        "launcherVersion": binding.launcher_version,
        "ociImage": binding.oci_image,
        "localOciImage": binding.local_oci_image,
        "runtimeUsable": binding.runtime_usable,
        "phases": build_plan(manifest),
    }
    print(json.dumps(result, indent=2))
    return 0


def cmd_foundations(args):
    if args.mono_foundation:
        from foundations.mono.qualification import construction_index

        index = construction_index(include_experimental=args.include_experimental, exact_image=args.exact_image)
        if args.exact_image is not None and len(index["foundations"]) != 1:
            raise ManifestError("no unique reviewed Mono definition for the exact image")
    else:
        from foundations.framework.qualification import construction_index

        if args.exact_image is not None:
            raise ManifestError("--exact-image currently requires --mono-foundation")
        index = construction_index(include_experimental=args.include_experimental)
    print(json.dumps(index, indent=2, sort_keys=True))
    return 0


def cmd_sources_verify(args):
    manifest = load_manifest(Path(args.manifest))
    workspace = Path(args.workspace) if args.workspace else Path.cwd()
    result = verify_manifest_sources(manifest, workspace=workspace)
    if (manifest.desktop or {}).get("icon"):
        from artifact.icons import publisher_source
        if publisher_source(manifest, workspace) is not None:
            result["iconSha256"] = manifest.desktop["icon"]["sha256"]
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("valid") else 8


def cmd_sources_audit(args):
    manifest = load_manifest(Path(args.manifest))
    workspace = Path(args.workspace) if args.workspace else Path.cwd()
    result = audit_manifest_sources(manifest, workspace=workspace)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("valid") else 8


def cmd_sources_prepare(args):
    from core.sources import prepare_portable_source
    from artifact.icons import publisher_source
    path = Path(args.manifest)
    workspace = Path(args.workspace or Path.cwd())
    if args.icon_only:
        # Dependency markers have not been expanded yet. Validate only the desktop input.
        from artifact.icons import publisher_artwork
        from core.icon_sources import external
        from core.manifest.desktop import normalize_desktop
        from core.manifest.manifest import read_recipe
        spec = normalize_desktop(read_recipe(path).get("desktop")).get("icon")
        if not external(spec) or args.source_id or args.stage_name:
            raise ManifestError("--icon-only requires a local or URL icon and no archive options")
        _, digest = publisher_artwork(spec, path.parent, workspace, prepare=True)
        print(json.dumps(dict(prepared=True, iconSha256=digest), indent=2))
        return 0
    manifest = load_manifest(path)
    artwork = publisher_source(manifest, workspace, prepare=True)
    if artwork is not None and not manifest.sources:
        result = {"prepared": True}
    else:
        result = prepare_portable_source(manifest, workspace=args.workspace, source_id=args.source_id,
                                         stage_name=args.stage_name)
    if artwork is not None:
        result["iconSha256"] = manifest.desktop["icon"]["sha256"]
    print(json.dumps(result, indent=2))
    return 0


def cmd_media_stage(args):
    result = stage_media(
        Path(args.source),
        name=args.name,
        workspace=Path(args.workspace) if args.workspace else Path.cwd(),
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0




def cmd_debug_checkpoint_inspect(args):
    result = inspect_checkpoint(Path(args.path))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("valid") else 13


def cmd_debug_checkpoint_resume(args):
    result = resume_checkpoint(
        Path(args.path),
        output_dir=Path(args.output),
        name=args.name,
        overwrite=args.overwrite,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_failure_analyze(args):
    result = analyze_failure_path(Path(args.path), write=not args.no_write)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0

def cmd_compat_test(args):
    result = run_compat_test(
        Path(args.manifest),
        output_dir=Path(args.output),
        workspace=Path(args.workspace) if args.workspace else Path.cwd(),
        graphics=args.graphics,
        network=args.network,
        engine=args.engine,
        mode=args.mode,
        build_timeout=args.build_timeout,
        run_timeout=args.run_timeout,
        entrypoints=args.entrypoint,
        all_entrypoints=args.all_entrypoints,
        run_files=args.file,
        module_cache_dir=Path(args.module_cache_dir) if args.module_cache_dir else None,
        resume_from_bundle=Path(args.resume_from_bundle) if args.resume_from_bundle else None,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("success") else 9



def cmd_compat_corpus(args):
    print(json.dumps(load_default_corpus(), indent=2, sort_keys=True))
    return 0


def cmd_dependency_lock(args):
    from builder.dependency_lock import MAX_DOCUMENT_BYTES, compile_lock, read_document

    recipe, _ = read_document(args.manifest)
    catalog, digest = read_document(args.catalog, expected=args.catalog_sha256)
    if args.accept or args.proposal or args.proposal_sha256 or args.before_module is not None:
        if not (args.accept and args.proposal and args.proposal_sha256 and args.before_module is not None):
            raise ManifestError('proposal acceptance needs the proposal, SHA-256, explicit pins and insertion index')
        proposal, _ = read_document(args.proposal, expected=args.proposal_sha256)
        report = proposal.get('proposal', proposal)
        if (not isinstance(report, dict) or report.get('schemaVersion') != 'cage.dependency-proposal/v1'
                or report.get('catalogSha256') != digest):
            raise ManifestError('proposal does not match the reviewed catalog')
        runner = report.get('runner')
        if runner and (not isinstance(runner, dict) or not isinstance(recipe.get('runtime'), dict)
                       or runner.get('image') != recipe['runtime'].get('image')
                       or runner.get('configSha256') != args.runner_config_sha256):
            raise ManifestError('proposal was reviewed against another runtime')
        try:
            suggested = {operation['ref'] for row in report['observations']
                         for operation in row['suggestedOperations'] if operation['type'] == 'dependency'}
        except (KeyError, TypeError) as exc:
            raise ManifestError('invalid dependency proposal observations') from exc
        modules = recipe.get('modules')
        if (not set(args.accept) <= suggested or not isinstance(modules, list)
                or not 0 <= args.before_module <= len(modules)):
            raise ManifestError('accepted pins must be proposed and inserted at an existing recipe boundary')
        modules[args.before_module:args.before_module] = [{'type': 'dependency', 'ref': ref} for ref in args.accept]
    result = compile_lock(recipe, catalog, digest, args.runner_config_sha256, args.workspace,
                          target=args.target, recipe_dir=args.manifest.parent)
    rendered = json.dumps(result, indent=2, sort_keys=True)
    if len(rendered.encode('ascii')) + 1 > MAX_DOCUMENT_BYTES:
        raise ManifestError('compiled dependency lock exceeds 2 MiB')
    print(rendered)
    return 0


def cmd_bottles_import(args):
    from builder.bottles_import import import_bottles
    print(json.dumps(import_bottles(args.manifest, args.review, args.review_sha256), indent=2, sort_keys=True))
    return 0


def cmd_analyze(args):
    from builder.dependency_lock import _catalog, read_document
    from compat.static_analysis import AnalysisError, analyze, propose, validate_runner

    if bool(args.runner_inventory) != bool(args.runner_inventory_sha256):
        raise ManifestError('runner inventory and its SHA-256 must be supplied together')
    if bool(args.catalog) != bool(args.catalog_sha256):
        raise ManifestError('catalog and its SHA-256 must be supplied together')
    try:
        inventory = None
        inventory_digest = None
        if args.runner_inventory:
            value, inventory_digest = read_document(args.runner_inventory, expected=args.runner_inventory_sha256)
            inventory = validate_runner(value)
        result = analyze(args.target)
        catalog = catalog_digest = None
        if args.catalog:
            value, catalog_digest = read_document(args.catalog, expected=args.catalog_sha256)
            catalog = _catalog(value)
        result['proposal'] = propose(result, inventory, catalog)
        result['proposal']['catalogSha256'] = catalog_digest
        result['proposal']['runtimeInventorySha256'] = inventory_digest
        print(json.dumps(result, indent=2, sort_keys=True))
    except (AnalysisError, OSError) as exc:
        raise ManifestError(str(exc)) from exc
    return 0


def cmd_eagle(args):
    from compat.eagle_adapter import diagnose
    from compat.static_analysis import AnalysisError
    try:
        print(json.dumps(diagnose(args), indent=2, sort_keys=True))
    except AnalysisError as exc:
        raise ManifestError(str(exc)) from exc
    return 0


def cmd_build(args):
    locked_config = None
    desktop_lock = None
    if getattr(args, 'dependency_lock_sha256', None):
        from builder.dependency_lock import read_lock

        if ((args.target == 'container' and args.engine not in (None, 'podman'))
                or (args.target != 'container' and args.engine is not None)
                or any(getattr(args, name, None) for name in (
                'runtime_image', 'module_cache_dir', 'image_tag',
                'mono_foundation', 'local_foundation', 'verified_chocolatey_inputs', 'foundation_offline',
                'chocolatey_feed_dir', 'foundation_authorization', 'foundation_inputs', 'foundation_cache_dir'))):
            raise ManifestError('locked dependency builds cannot override the locked inputs, runtime or execution backend')
        manifest, locked_config, locked_inputs, locked_events = read_lock(
            args.manifest, args.dependency_lock_sha256, args.workspace or Path.cwd(), args.dependency_authorization,
            target=args.target)
        if args.target == 'container':
            args.runtime_image = manifest.runtime.image
            args.engine = 'podman'
        else:
            desktop_lock = {'inputs': locked_inputs, 'events': locked_events, 'lockSha256': args.dependency_lock_sha256}
    else:
        if getattr(args, 'dependency_authorization', None):
            raise ManifestError('--dependency-authorization requires a dependency lock')
        manifest = load_manifest(Path(args.manifest))
    manifest = manifest.for_target()
    from foundations.service import bind, select

    verified_inputs = getattr(args, "verified_chocolatey_inputs", False)
    if getattr(args, "target", "container") in {"flatpak", "appimage"}:
        from builder.flatpak import build_flatpak_bundle, eager_target
        from core.modules import direct3d
        runtime = manifest.runtime
        chocolatey = [module for module in manifest.modules if module.type == "chocolatey"]
        native_default = (
            desktop_lock is None and manifest.schema_version == "cage.app/v1"
            and (runtime.provider, runtime.version) == ("wine", "11.0")
            and not any((runtime.image, runtime.digest, runtime.channel, runtime.source))
            and bool(chocolatey)
            and all((module.install or {}).get("runtimeArtifact") is None for module in chocolatey)
        )
        if native_default and runtime.foundation is None:
            manifest = replace(manifest, runtime=replace(runtime, foundation="mono-chocolatey"))
        mono = args.mono_foundation or manifest.runtime.foundation == "mono-chocolatey"
        if any(getattr(args, name, None) for name in (
            "engine", "runtime_image", "image_tag",
            "local_foundation", "foundation_authorization",
        )):
            raise DesktopError("container runtime/cache options do not apply to desktop build targets")
        module_cache_dir = getattr(args, "module_cache_dir", None)
        if module_cache_dir and not direct3d.requested(manifest):
            raise DesktopError("desktop --module-cache-dir requires dxvk or vkd3d-proton")
        if mono:
            if not verified_inputs or not args.foundation_offline:
                raise DesktopError("native Mono requires --verified-chocolatey-inputs and --foundation-offline")
            if not args.dry_run and (args.foundation_inputs is None or args.chocolatey_feed_dir is None):
                raise DesktopError("native Mono requires --foundation-inputs and --chocolatey-feed-dir")
        elif verified_inputs or args.foundation_offline or args.foundation_inputs or args.chocolatey_feed_dir or args.foundation_cache_dir:
            raise DesktopError("desktop foundation inputs require --mono-foundation")
        if args.dry_run:
            target = eager_target(manifest, args.target, mono=mono, locked_dependencies=desktop_lock is not None)
            from builder.desktop_mono import native_plan
            result = {"schemaVersion": "cage.desktop-build-plan/v0", "target": target,
                      "phases": native_plan(manifest) if mono else build_plan(manifest), "dryRun": True}
            if mono:
                from foundations.desktop_mono import native_construction
                from runtime.desktop_launch import digest_json

                result["foundation"] = {
                    "format": args.target,
                    "constructionSha256": digest_json(native_construction(target, args.target)),
                }
        else:
            result = build_flatpak_bundle(manifest, Path(args.output),
                        workspace=Path(args.workspace or Path.cwd()), store=args.flatpak_store,
                        timeout=min(args.build_timeout, 900), mono_inputs=args.foundation_inputs,
                        mono_feed=args.chocolatey_feed_dir, format=args.target, foundation_cache=args.foundation_cache_dir,
                        dependency_lock=desktop_lock, module_cache_dir=module_cache_dir)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    if args.chocolatey_feed_dir:
        raise ManifestError("--chocolatey-feed-dir requires a native desktop target")
    manifest.require_container_build()
    construction = select(manifest, force=getattr(args, "local_foundation", False),
                          mono=getattr(args, "mono_foundation", False),
                          runtime_image=getattr(args, "runtime_image", None),
                          default_mono=not locked_config)
    if verified_inputs:
        from builder.chocolatey_inputs import requests_for

        try:
            requests_for(manifest)
        except ValueError as error:
            raise ManifestError(str(error)) from error
    workspace = Path(args.workspace).resolve() if args.workspace else Path.cwd().resolve()
    foundation_metrics = None
    if construction:
        if getattr(args, "runtime_image", None) not in (None, construction["target"]["image"]):
            raise ManifestError("--runtime-image cannot replace the local foundation runner")
        if getattr(args, "engine", None) not in (None, "podman"):
            raise ManifestError("local foundation construction requires rootless Podman and its exact runner")
        if args.dry_run:
            print(json.dumps({"dryRun": True, "foundationConstruction": construction,
                              **({"verifiedChocolateyInputs": True} if verified_inputs else {}),
                              "applicationBuild": "after foundation verification"}, indent=2, sort_keys=True))
            return 0
        from artifact.bundle import next_build_path

        destination = next_build_path(manifest, Path(args.output))
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(destination)
        manifest, foundation_metrics = bind(
            manifest, construction, root=getattr(args, "foundation_cache_dir", None),
            authorization=getattr(args, "foundation_authorization", None), inputs=getattr(args, "foundation_inputs", None),
            offline=getattr(args, "foundation_offline", False), timeout=args.build_timeout,
        )
        args.engine = "podman"
    bundle_path = create_bundle(
        manifest, Path(args.output), dry_run=args.dry_run,
    )
    if locked_config:
        (bundle_path / 'metadata/dependency-lock.json').write_text(json.dumps({
            'lockSha256': args.dependency_lock_sha256, 'runnerImage': manifest.runtime.image,
            'runnerConfigSha256': locked_config, 'scope': 'approved plan; see execution result for observed status',
        }, indent=2) + '\n')

    if not args.dry_run:
        integrity = verify_manifest_sources(manifest, workspace=workspace)
        policy = audit_manifest_sources(manifest, workspace=workspace)
        (bundle_path / "metadata/source-integrity.json").write_text(
            json.dumps(integrity, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        (bundle_path / "metadata/source-policy.json").write_text(
            json.dumps(policy, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        if not integrity.get("valid") or not policy.get("valid"):
            errors = [*integrity.get("errors", []), *policy.get("errors", [])]
            error = "source preflight failed: " + "; ".join(str(item) for item in errors)
            update_bundle_execution_metadata(
                bundle_path,
                state="source-failed",
                runnable=False,
                materialized_prefix=False,
                has_default_launch=manifest.launch is not None,
                error=error,
                log_excerpt=error,
            )
            result = {
                "bundle": str(bundle_path),
                "dryRun": False,
                "sourceIntegrity": integrity,
                "sourcePolicy": policy,
                "status": "source-failed",
                "error": error,
            }
            print(json.dumps(result, indent=2))
            return 1

    binding = resolve_manifest_runtime(manifest)
    base_image = getattr(args, "runtime_image", None) or binding.oci_image or get_image_ref(
        manifest.runtime.provider, manifest.runtime.version)
    if ((manifest.desktop.get('updates') or manifest.schema_version=='cage.app/v1') and manifest.runtime.provider in {'wine', 'staging'}
            and binding.environment is None and not args.dry_run and not args.runtime_image):
        from builder.executor import _find_engine, _resolve_image_ref
        base_image = _resolve_image_ref(manifest, _find_engine(args.engine)) or base_image
    if manifest.runtime.provider == "wine-arm64ec" and not args.dry_run and not args.runtime_image:
        from container.manager import get_image_available
        if get_image_available(manifest.runtime.provider, manifest.runtime.version,
                               build_cmd=args.engine or "podman", published=False):
            base_image = binding.local_oci_image

    if args.dry_run:
        artifact_entry = register_bundle(
            bundle_path,
            index_path=default_index_path(Path(args.output)),
        )
        oci = build_oci_image(bundle_path, base_image,
                              output_tag=args.image_tag)
        result = {
            "bundle": str(bundle_path),
            "graph": str(bundle_path / "metadata" / "graph.json"),
            "artifactIndex": artifact_entry["indexPath"],
            "artifact": artifact_entry,
            "dryRun": True,
            "baseImage": base_image,
            "ociImage": oci["outputTag"],
            "ociMapping": oci,
            "status": "dry-run — no Wine commands executed",
            **({"verifiedChocolateyInputs": True} if verified_inputs else {}),
        }
        print(json.dumps(result, indent=2))
        return 0

    # ---- Real execution inside container ----
    print(f"[cage] Starting real build in container ({base_image})...",
          file=sys.stderr)
    sys.stderr.flush()

    foundation_options = {}
    if foundation_metrics or getattr(args, "foundation_cache_dir", None) or getattr(args, "foundation_offline", False):
        foundation_options = {"foundation_cache_dir": getattr(args, "foundation_cache_dir", None),
                              "foundation_offline": getattr(args, "foundation_offline", False)}
    if verified_inputs:
        foundation_options["verified_chocolatey_inputs"] = True
    if locked_config:
        foundation_options['locked_image_config'] = locked_config
    from contextlib import nullcontext
    from builder.dependency_lock import staged_inputs

    with (staged_inputs(workspace, locked_inputs) if locked_config else nullcontext(workspace)) as execution_workspace:
        build_result = execute_inside_container(
            manifest,
            bundle_path,
            engine=args.engine,
            image_ref=base_image,
            timeout=args.build_timeout,
            workspace=execution_workspace,
            module_cache_dir=Path(args.module_cache_dir) if args.module_cache_dir else None,
            **foundation_options,
        )

    # Write build result to bundle metadata
    (bundle_path / "metadata" / "execution-result.json").write_text(
        json.dumps(build_result.to_dict(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    if locked_config and build_result.success:
        from builder.dependency_lock import observed_dependencies
        try:
            receipt = observed_dependencies(bundle_path, locked_events, args.dependency_lock_sha256, manifest)
        except ManifestError as exc:
            update_bundle_execution_metadata(bundle_path, state='verification-failed', runnable=False, error=str(exc))
            raise
        (bundle_path / 'metadata/dependency-construction.json').write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + '\n', encoding='utf-8')

    # Write OCI mapping
    if manifest.runtime.provider == "wine-arm64ec":
        base_image = build_result.image_ref
    oci = build_oci_image(bundle_path, base_image,
                          output_tag=args.image_tag)
    from artifact.revisions import record_build
    try:
        revision = record_build(bundle_path, manifest) if build_result.success else {}
    except DesktopError as exc:
        update_bundle_execution_metadata(bundle_path, state="verification-failed", runnable=False, error=str(exc))
        raise
    artifact_entry = register_bundle(
        bundle_path,
        index_path=default_index_path(Path(args.output)),
    ) if build_result.success else None

    result = {
        **revision,
        "bundle": str(bundle_path),
        "graph": str(bundle_path / "metadata" / "graph.json"),
        "artifactIndex": artifact_entry["indexPath"] if artifact_entry else str(default_index_path(Path(args.output))),
        "artifact": artifact_entry,
        "dryRun": False,
        "baseImage": base_image,
        "ociImage": oci["outputTag"],
        "ociMapping": oci,
        "execution": build_result.to_dict(),
    }
    if foundation_metrics is not None:
        result["foundation"] = foundation_metrics
    if not build_result.success:
        result["failureAnalysis"] = analyze_failure_path(bundle_path, write=True)

    print(json.dumps(result, indent=2))

    if build_result.success:
        print(f"\n[cage] Build SUCCESS — bundle at {bundle_path}",
              file=sys.stderr)
        if build_result.prefix_size is not None:
            size_mb = build_result.prefix_size / (1024 * 1024)
            print(f"[cage] Prefix: {size_mb:.1f} MB, "
                  f"{build_result.prefix_file_count} files",
                  file=sys.stderr)
    else:
        print(
            f"\n[cage] Build FAILED — evidence bundle at {bundle_path}; "
            f"see {bundle_path}/logs/build.log",
            file=sys.stderr,
        )
        return 1

    return 0


# ---- run command ----

def cmd_run(args):
    bundle = resolve_bundle_reference(args.bundle, index_path=args.artifact_index)
    plan = build_run_plan(
        bundle,
        graphics=args.graphics,
        renderer=args.renderer, allow_gpu=args.allow_gpu,
        engine=args.engine,
        selkies_port=args.selkies_port,
        container_name=args.name,
        entrypoint=args.entrypoint,
        files=args.files,
        network=args.network,
        allow_non_runnable=args.dry_run,
        state_dir=args.state_dir,
        writable_files=args.writable_files,
        state_action=args.state_action,
        bounded=args.bounded,
        receipt=args.receipt,
        receipt_sha256=args.receipt_sha256,
        receipt_output=args.receipt_output,
    )
    if args.dry_run:
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    result = execute_run_plan(plan, timeout=args.timeout)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("success") else int(result.get("exitCode") or 1)


def cmd_package_update(args):
    from artifact.updates import update_flatpak
    result = update_flatpak(args.package, args.previous_package, rollback=args.command == "rollback", repair=args.command == 'rollback-repair',
                            files=args.files, cache=args.cache_dir)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_release(args):
    from artifact import releases
    from artifact.release_install import deploy, operate
    import subprocess
    try:
        operation = args.release_command
        if operation == 'keygen':
            result = releases.generate_key(args.private_key, args.public_key)
        elif operation == 'create':
            result = releases.create_release(args.spec, args.private_key, args.output, engine=args.engine)
        elif operation == 'fetch':
            value = releases.fetch_release(args.release, args.key, args.format, cache=args.cache_dir)
            result = {'verified': True, 'releaseSha256': value['digest'], 'directory': value['directory'],
                      'publisherKeySha256': value['manifest']['publisherKeySha256']}
        elif operation in ('install', 'update', 'rollback-repair'):
            result = deploy(args.release, args.key, args.format, action=operation, cache=args.cache_dir,
                            files=args.files, engine=args.engine, state_dir=args.state_dir, exports_dir=args.exports_dir,
                            accepted=args.accept_permissions, adopt=args.adopt_existing)
        else:
            result = operate(args.application, args.key, args.format, action=operation,
                             cache=args.cache_dir, files=getattr(args, 'files', ()),
                             appimage_mode=getattr(args, 'appimage_mode', 'extract'))
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0

    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise releases.ReleaseError(str(exc)) from exc


def cmd_permissions(args):
    from artifact import permissions
    from core.capabilities import compile_capabilities
    if args.permissions_command == 'plan':
        result = compile_capabilities(load_manifest(Path(args.recipe)), args.format)
    elif args.permissions_command == 'bind':
        location = {'base':args.base}
        if args.path is not None:location['path']=args.path
        result = permissions.bind(args.application,args.format,args.request,location)
    elif args.permissions_command == 'accept':
        from artifact.release_v2 import _accept, _save_acceptance
        _, release, _ = permissions.installed(args.application,args.format)
        contract = _accept(release,args.contract)
        _save_acceptance(release,contract)
        result = {'acceptedContractDigest':contract,'applicationId':args.application,'nativeOverridesWritten':False}
    else:
        result = permissions.inspect(args.application,args.format)
    print(json.dumps(result,indent=2,sort_keys=True))
    return 0


def cmd_recover_flatpak(args):
    from artifact.updates import recover_flatpak
    print(json.dumps(recover_flatpak(args.directory), indent=2, sort_keys=True))
    return 0


def cmd_migrate(args):
    if args.format == 'flatpak':
        from artifact.updates import migrate_flatpak
        result = migrate_flatpak(args.package, args.previous_package, files=args.files,
                                 cache=args.cache_dir, state_dir=args.state_dir)
        print(json.dumps(result, indent=2))
        return 0
    if args.cache_dir or args.state_dir:
        raise DesktopError('AppImage migration uses its installed application state and package directory')
    receipt=Path(str(args.package)+'.json')
    if receipt.is_file() and json.loads(receipt.read_text()).get('plan',{}).get('state',{}).get('managerVersion')==2:
        raise DesktopError('v1 AppImage state transitions require separately qualified managed release support; no artifact code executed')
    import subprocess
    return subprocess.run([str(Path(args.package).absolute()), '--cage-migrate', '--previous-package',
                           str(Path(args.previous_package).absolute()), '--', *args.files]).returncode


# ---- image commands ----

def cmd_image_verify(args):
    result = verify_oci_image_metadata(
        args.image,
        engine=args.engine,
        timeout=args.timeout,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get('valid') else 1


# ---- container commands ----


def cmd_container_list(args):
    print(json.dumps(list_definitions(), indent=2))
    return 0


def cmd_container_build(args):
    result = build_container(
        args.provider, args.version,
        registry=args.registry, push=args.push,
        build_cmd=args.engine,
    )
    print(json.dumps(result.to_dict(), indent=2))
    return 0 if result.success else 1


def cmd_container_ref(args):
    ref = get_image_ref(args.provider, args.version)
    print(ref)
    return 0


def cmd_container_oci(args):
    from container.oci_transport import export_image, import_image, verify_archive

    options = {"expected_config": args.config, "architecture": args.architecture}
    try:
        archive = Path(args.archive)
        if args.container_command == "export-oci":
            result = export_image("podman", args.image, archive, **options)
        elif args.container_command == "import-oci":
            result = import_image("podman", archive, expected_sha256=args.archive_sha256, **options)
        else:
            result = verify_archive(archive, expected_sha256=args.archive_sha256, **options)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        detail = getattr(error, "stderr", None)
        raise RunError(f"OCI runtime transport: {detail.strip()[-2000:] if detail else error}") from error
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_runners_discover(args):
    from runtime.release_discovery import discover

    try:
        result = discover(family=args.family, previous=Path(args.previous) if args.previous else None,
                          limit=args.limit)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise RunError(f"runtime release discovery failed: {error}") from error
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0

# ---- bundle commands ----


def cmd_prefix_audit(args):
    from core.windows_paths import audit_drive, split_path

    prefix = Path(args.prefix).absolute()
    try:
        case_sensitive = set()
        for directory in args.case_sensitive:
            drive, parts = split_path(directory)
            if drive != "C":
                raise ValueError("case-sensitive directories must be on C:/")
            case_sensitive.add(parts)
        root = prefix / "drive_c"
        if args.prefix_command == "normalize":
            from core.windows_normalize import materialize_normalization, plan_normalization
            plan = plan_normalization(root, case_sensitive=case_sensitive)
            valid = not (plan["conflicts"] or plan["unsafePaths"])
            if valid and args.output:
                output = Path(args.output)
                if Path(output.absolute()).is_relative_to(prefix):
                    raise ValueError("normalized C: output must be outside the original prefix")
                materialize_normalization(root, output, plan, case_sensitive=case_sensitive)
            print(json.dumps({"schemaVersion": "cage.prefix-normalization/v1", "prefix": str(prefix),
                              "output": str(Path(args.output).absolute()) if valid and args.output else None,
                              **plan}, indent=2))
            return int(not valid)
        result = audit_drive(root, case_sensitive=case_sensitive)
    except (OSError, ValueError) as error:
        raise RunError(str(error)) from error
    print(json.dumps({
        "schemaVersion": "cage.prefix-audit/v1",
        "prefix": str(prefix),
        "caseCollisions": result.collisions,
        "unsafePaths": result.unsafe,
    }, indent=2))
    return int(bool(result.collisions or result.unsafe))


def cmd_bundle_inspect(args):
    summary = inspect_bundle(Path(args.bundle))
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def cmd_bundle_verify(args):
    result = verify_bundle(Path(args.bundle))
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result["valid"] else 1


def cmd_export_oci(args):
    bundle = resolve_bundle_reference(args.bundle, index_path=args.artifact_index)
    if args.dry_run:
        plan = create_oci_export_plan(bundle, tag=args.tag, graphics=args.graphics)
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    result = export_oci_image(
        bundle,
        tag=args.tag,
        engine=args.engine,
        context_dir=Path(args.context_dir) if args.context_dir else None,
        timeout=args.timeout,
        push=args.push,
        graphics=args.graphics,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("success") else 1


def cmd_export_flatpak(args):
    from artifact.flatpak import create_flatpak_export_plan, export_flatpak
    bundle = resolve_bundle_reference(args.bundle, index_path=args.artifact_index)
    if args.dry_run:
        result = create_flatpak_export_plan(bundle, allow_gpu=args.allow_gpu, multiarch_for=args.multiarch_for)
    else:
        if not args.output:
            raise DesktopError("--output is required unless --dry-run")
        result = export_flatpak(bundle, output=args.output, store=args.flatpak_store, allow_gpu=args.allow_gpu,
                                multiarch_for=args.multiarch_for, context_dir=args.context_dir, timeout=args.timeout)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_export_appimage(args):
    from artifact.appimage import create_appimage_export_plan, export_appimage
    bundle = resolve_bundle_reference(args.bundle, index_path=args.artifact_index)
    if args.dry_run:
        result = create_appimage_export_plan(bundle, allow_host_access=args.allow_host_access)
    else:
        if not args.output:
            raise DesktopError("--output is required unless --dry-run")
        result = export_appimage(bundle, output=args.output, store=args.flatpak_store,
            allow_host_access=args.allow_host_access, context_dir=args.context_dir,
            cache=args.tool_cache, timeout=args.timeout)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def cmd_export_kube(args):
    bundle = resolve_bundle_reference(args.bundle, index_path=args.artifact_index)
    image_verification = None
    if args.graphics == "selkies":
        image_verification = verify_oci_image_metadata(args.image, engine=args.engine)
        if not image_verification.get("valid"):
            raise KubeExportError(
                "Selkies Kubernetes export requires cage image verify to pass for --image"
            )
    if args.dry_run:
        plan = create_kube_export_plan(
            bundle,
            image=args.image,
            namespace=args.namespace,
            name=args.name,
            state_size=args.state_size,
            exports_size=args.exports_size,
            no_pvc=args.no_pvc,
            replicas=args.replicas,
            graphics=args.graphics,
            allow_mutable_tag=args.allow_mutable_tag,
            image_verification=image_verification,
        )
        print(json.dumps(plan, indent=2, sort_keys=True))
        return 0

    if not args.output:
        raise KubeExportError('export kube requires --output unless --dry-run is used')
    result = export_kube_manifest(
        bundle,
        image=args.image,
        output_path=Path(args.output),
        namespace=args.namespace,
        name=args.name,
        state_size=args.state_size,
        exports_size=args.exports_size,
        no_pvc=args.no_pvc,
        replicas=args.replicas,
        graphics=args.graphics,
        allow_mutable_tag=args.allow_mutable_tag,
        image_verification=image_verification,
    )
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


# ---- artifact index commands ----

def cmd_artifacts_list(args):
    payload = list_artifacts(args.index)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


def cmd_artifacts_resolve(args):
    payload = resolve_artifact(args.reference, index_path=args.index)
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 0


# ---- provider commands ----


def cmd_providers(args):
    rows = []
    for name in list_providers():
        rs = RuntimeSpec(
            provider=name,
            version=args.version or "latest",
        )
        try:
            binding = resolve_runtime(rs)
            rows.append({
                "provider": binding.provider,
                "version": binding.version,
                "requestedVersion": binding.requested_version,
                "resolvedVersion": binding.resolved_version,
                "runner": binding.runner,
                "runnerVersion": binding.runner_version,
                "packageVersion": binding.package_version,
                "ociImage": binding.oci_image,
                "launcher": binding.launcher,
                "launcherVersion": binding.launcher_version,
                "notes": binding.notes,
            })
        except Exception as exc:
            rows.append({
                "provider": name, "error": str(exc),
            })
    if args.json:
        print(json.dumps({"schemaVersion": "cage.providers/v1", "providers": rows}, indent=2))
    else:
        for row in rows:
            print(json.dumps(row, indent=2))
    return 0


# ---- parser ----


def build_parser():
    parser = argparse.ArgumentParser(
        prog="cage",
        description="Package and run Windows applications on Wine.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    from artifact.revision_ledger import DEFAULT_BRANCH
    revisions = sub.add_parser("revisions", help="Coordinate app builds with a Git-backed revision ledger")
    actions = revisions.add_subparsers(dest="operation", required=True)
    proposal = actions.add_parser("plan", help="Read the ledger and propose a shared revision for this recipe")
    proposal.add_argument("--initialize", action="store_true", help="Allow a new ledger branch if absent")
    publish = actions.add_parser("publish", help="Record the approved revision after all required builds succeed")
    for action in (proposal, publish):
        action.add_argument("manifest", help="Source recipe used by all builds")
        action.add_argument("--remote", default="origin", help="Configured Git remote (default origin)")
        action.add_argument("--branch", default=DEFAULT_BRANCH, help="Dedicated ledger branch (default cage-revisions)")
        action.set_defaults(func=cmd_revisions)
    publish.add_argument("plan", help="JSON produced by cage revisions plan")

    components = sub.add_parser("components", help="Inspect Direct3D component updates without installing")
    check = components.add_subparsers(required=True).add_parser("check", help="Compare a build or installation with qualified versions")
    check.add_argument("source", help="Bundle directory, package with receipt, installed app ID or local OCI image")
    check.add_argument("--format", choices=["flatpak", "appimage", "oci"], help="Inspect an installed app ID or local OCI image")
    check.add_argument("--online", action="store_true", help="Read Cage's qualified catalog on main for this check only")
    check.add_argument("--engine", choices=["podman", "docker"], help="Local OCI inspection engine")
    check.set_defaults(func=cmd_component_check)

    apps = sub.add_parser('apps', help='Inspect native Cage Flatpaks and retained data without launching')
    commands = apps.add_subparsers(required=True)
    commands.add_parser('list', help='List installed Cage applications and retained state').set_defaults(func=cmd_apps)
    inspect = commands.add_parser('inspect', help='Select one installed application or retained state by ID')
    inspect.add_argument('app_id', metavar='APP_ID')
    inspect.add_argument('--installation', help='Select user, system or a named system installation')
    inspect.add_argument('--arch')
    inspect.add_argument('--branch')
    inspect.set_defaults(func=cmd_apps)

    storage = sub.add_parser('storage', help='Inspect protected state and preview cleanup of completed export staging')
    storage_sub = storage.add_subparsers(dest='storage_command', required=True)
    status = storage_sub.add_parser('status', help='Read-only bundle, generation, disk and staging report')
    prune = storage_sub.add_parser('prune', help='Preview cleanup; deletion requires --apply')
    prune.add_argument('--apply', action='store_true', help='Remove only verified disposable build files')
    prune.add_argument('--min-age-hours', type=float, default=24, help='Minimum completed-build/cache age (default: 24)')
    diagnostic = sub.add_parser('doctor', help='Read-only storage and selected bundle diagnostics')
    diagnostic.add_argument('--bundle', help='Bundle path or indexed app reference to verify')
    diagnostic.add_argument('--required-free-mib', type=float, default=1024, help='Requested free-space reserve (not a build-size estimate)')
    for command in (status, diagnostic):
        command.add_argument('--installed', action='store_true', help='Also inspect installed Cage Flatpaks and retained state')
    for command in (status, prune, diagnostic):
        command.add_argument('--output-dir', default='dist', help='Artifact directory; discover direct *.build staging children')
        command.add_argument('--artifact-index', help='Existing Cage artifact index')
        command.add_argument('--build-dir', action='append', default=[], help='Additional export staging directory; repeatable')
        command.add_argument('--state-dir', action='append', default=[], help='Exact application state root containing state.json; repeatable')
        command.add_argument('--package-dir', action='append', default=[], help='Additional AppImage installation or Flatpak recovery cache; repeatable')
        command.add_argument('--tool-cache', help='Explicit AppImage build-tool download cache; runtime stores are never pruned')
        command.set_defaults(func=cmd_storage)

    # inspect
    p = sub.add_parser("inspect", help="Print a normalized manifest or inspect icons in a desktop bundle")
    p.add_argument("manifest", help="Recipe path or the keyword icons")
    p.add_argument("bundle", nargs="?", help="Built desktop bundle for inspect icons")
    p.add_argument("--preview", nargs="?", const="cage-icons.png", help="Write an icon contact sheet as PNG")
    p.set_defaults(func=cmd_inspect)

    # plan
    p = sub.add_parser("plan", help="Print deterministic builder phases "
                                    "with OCI image reference")
    p.add_argument("manifest")
    p.add_argument("--local-foundation", action="store_true", help="Plan an authorized native .NET Framework construction")
    p.add_argument("--mono-foundation", action="store_true", help="Plan the local Wine Mono Chocolatey foundation")
    p.add_argument("--ordered-history", action="store_true", help="Report ordered OCI construction identities without creating cache entries")
    p.add_argument("--workspace", help="Workspace root for ordered history input verification (default: cwd)")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("prefix", help="Inspect a Wine prefix's Windows filesystem")
    psub = p.add_subparsers(dest="prefix_command", required=True)
    for operation, help_text in (
        ("audit", "Report ambiguous names and unsafe paths in drive_c"),
        ("normalize", "Plan or write a separate normalized C: tree, leaving the source prefix intact"),
    ):
        p = psub.add_parser(operation, help=help_text)
        p.add_argument("prefix")
        p.add_argument("--case-sensitive", action="append", default=[], metavar="C:/DIRECTORY",
                       help="Use exact spelling for children of this directory")
        if operation == "normalize":
            target = p.add_mutually_exclusive_group(required=True)
            target.add_argument("--dry-run", action="store_true")
            target.add_argument("--output", help="Create a new normalized drive_c tree at this path")
        p.set_defaults(func=cmd_prefix_audit)

    p = sub.add_parser("foundations", help="List exact local foundation construction definitions offline")
    p.add_argument("--mono-foundation", action="store_true", help="List current reviewed Wine Mono qualification targets")
    p.add_argument("--include-experimental", action="store_true", help="Include the Soda Experimental definition")
    p.add_argument("--exact-image", help="Select one reviewed Mono carrier by its immutable OCI reference")
    p.set_defaults(func=cmd_foundations)

    p = sub.add_parser('dependency', help='Compile reviewed dependency definitions into Cage operations')
    dependency = p.add_subparsers(dest='dependency_command', required=True)
    p = dependency.add_parser('lock', help='Resolve ordered references and verify the local input closure')
    p.add_argument('manifest', type=Path)
    p.add_argument('--catalog', type=Path, required=True)
    p.add_argument('--catalog-sha256', required=True)
    p.add_argument('--runner-config-sha256')
    p.add_argument('--target', choices=('container', 'flatpak', 'appimage'), default='container')
    p.add_argument('--workspace', type=Path, default=Path.cwd())
    p.add_argument('--proposal', type=Path)
    p.add_argument('--proposal-sha256')
    p.add_argument('--accept', action='append', help='Explicit dependency pin to accept from the proposal')
    p.add_argument('--before-module', type=int, help='Zero-based recipe boundary for accepted pins')
    p.set_defaults(func=cmd_dependency_lock)
    p = dependency.add_parser('import-bottles', help='Translate explicitly reviewed local Bottles steps')
    p.add_argument('manifest', type=Path)
    p.add_argument('--review', type=Path, required=True)
    p.add_argument('--review-sha256', required=True)
    p.set_defaults(func=cmd_bottles_import)

    p = sub.add_parser('analyze', help='Inspect Windows files offline and report advisory dependency observations')
    p.add_argument('target', type=Path)
    p.add_argument('--runner-inventory', type=Path)
    p.add_argument('--runner-inventory-sha256')
    p.add_argument('--catalog', type=Path)
    p.add_argument('--catalog-sha256')
    p.set_defaults(func=cmd_analyze)

    p = sub.add_parser('eagle', help='Inspect or trace using a pinned local Eagle carrier')
    p.add_argument('--image', required=True)
    p.add_argument('--config-sha256', required=True)
    p.add_argument('--eagle-sha256', required=True)
    p.add_argument('--providers-sha256', required=True)
    p.add_argument('--profile', choices=('winrt', 'dwrite', 'com', 'wait', 'd2d', 'loader'))
    p.add_argument('--target', type=Path)
    p.add_argument('--target-sha256')
    p.set_defaults(func=cmd_eagle)

    # build
    p = sub.add_parser("build", help="Create an immutable execution bundle "
                                     "(dry-run or real via container)")
    p.add_argument("manifest")
    p.add_argument("--target", choices=["container", "flatpak", "appimage"], default="container",
                   help="Build execution target; container remains the default")
    p.add_argument("--flatpak-store", default=".cage/flatpak", help="Isolated desktop build dependency store")
    p.add_argument("--output", default="dist",
                   help="Output directory")
    p.add_argument("--workspace",
                   help="Workspace root for recipe-local sources (default: cwd)")
    p.add_argument("--dry-run", action="store_true",
                   help="Record contract without executing Wine commands")
    p.add_argument("--engine", default=None,
                   help="Container engine (docker, podman). "
                        "Auto-detect if omitted.")
    p.add_argument("--timeout", dest="build_timeout", type=int, default=7200,
                   help="Max seconds for container build and generated Wine phase timeout (default: 7200)")
    p.add_argument("--runtime-image",
                   help="Explicit container image used to execute the build")
    p.add_argument("--image-tag",
                   help="Optional OCI output tag (e.g. myapp:latest)")
    p.add_argument("--module-cache-dir",
                   help="Module payload cache directory for downloads used during builds")
    p.add_argument("--local-foundation", action="store_true", help="Build or reuse an authorized native .NET Framework foundation")
    p.add_argument("--mono-foundation", action="store_true", help="Build or reuse the local Wine Mono Chocolatey foundation")
    p.add_argument("--verified-chocolatey-inputs", action="store_true",
                   help="Verify every exact nupkg before building and use a read-only local feed")
    p.add_argument("--foundation-cache-dir", type=Path, help="Private cache of verified local foundations")
    p.add_argument("--foundation-inputs", type=Path, help="Directory of original, hash-pinned vendor dependencies")
    p.add_argument("--chocolatey-feed-dir", type=Path, help="Local, recipe-pinned nupkg closure for desktop Mono")
    p.add_argument("--foundation-authorization", type=Path, help="Local use authorization record for the exact construction")
    p.add_argument("--foundation-offline", action="store_true", help="Do not pull a runner or fetch dependencies for foundation construction")
    p.add_argument('--dependency-lock-sha256', help='Build from this exact, reviewed dependency lock instead of an ordinary recipe')
    p.add_argument('--dependency-authorization', type=Path, help='Private use approval for restricted locked inputs')
    p.set_defaults(func=cmd_build)

    # run
    p = sub.add_parser("run", help="Run a verified Cage execution bundle")
    p.add_argument("bundle", help="Path to Cage bundle directory or app name from artifact index")
    p.add_argument("--artifact-index", default=None,
                   help="Artifact index path for resolving app names (default: dist/.cage/artifacts.json)")
    p.add_argument("--renderer", choices=["auto", "hardware", "software"], help="Verify Mesa OpenGL before desktop launch")
    p.add_argument("--allow-gpu", action="store_true", help="Grant local Podman access to usable DRM render nodes")
    p.add_argument("--graphics", choices=["headless", "selkies", "desktop"],
                   help="Graphics mode; defaults to metadata/graph.json defaultMode")
    p.add_argument("--engine", default=None,
                   help="Container engine (podman, docker). Auto-detect if omitted.")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the run plan without starting the container")
    p.add_argument("--network", choices=["none", "bridge", "host"],
                   help="Runtime container network mode; defaults to bundle runtime.network")
    p.add_argument("--entrypoint", help="Named suite entrypoint id to run")
    p.add_argument("--state-dir", help="Persistent managed Wine container state directory")
    p.add_argument("--state-action", choices=["update", "rollback", "state-info", "migrate", "rollback-repair"], help="Explicit generation action; requires --state-dir")
    p.add_argument("--writable-files", action="store_true", help="Allow writes within the parent directories of explicitly passed files")
    p.add_argument("files", nargs="*", help="Host files to pass to the selected application entrypoint")
    p.add_argument("--selkies-port", type=int, default=3001,
                   help="Host loopback HTTPS port for --graphics selkies")
    p.add_argument("--name", help="Optional container name")
    p.add_argument("--timeout", type=int, default=None,
                   help="Max seconds for the run process (bounded Wine tasks default to 600)")
    p.add_argument("--bounded", action="store_true",
                   help="End the universal Selkies session when its task exits and require task status")
    p.add_argument("--receipt", help="Capture a fresh file below C:/CageReceipts/ at task exit")
    p.add_argument("--receipt-sha256", help="Expected SHA256 of the output's exact bytes")
    p.add_argument("--receipt-output", help="New directory for captured output, outside the application bundle")
    p.set_defaults(func=cmd_run)

    for operation in ("update", "rollback", "rollback-repair"):
        p = sub.add_parser(operation, help="Deploy a retained package and trial a qualified state generation")
        p.add_argument("format", choices=["flatpak"])
        p.add_argument("package", help="Target Cage .flatpak bundle with adjacent export receipt")
        p.add_argument("--previous-package", required=True, help="Currently installed Cage bundle, retained for recovery")
        p.add_argument("--cache-dir", help="Private disk-backed package recovery directory")
        p.add_argument("files", nargs="*", help="Documents to open during the trial")
        p.set_defaults(func=cmd_package_update)
    p = sub.add_parser('migrate', help='Adopt recorded legacy state with a same-version managed baseline')
    p.add_argument('format', choices=['flatpak', 'appimage'])
    p.add_argument('package', help='Generation-aware baseline package')
    p.add_argument('--previous-package', required=True, help='Exact legacy package with its export receipt')
    p.add_argument('--cache-dir', help='Flatpak package recovery directory')
    p.add_argument('--state-dir', help='Explicit Flatpak application state directory, if nonstandard')
    p.add_argument('files', nargs='*', help='Documents to open during the migration trial')
    p.set_defaults(func=cmd_migrate)
    p = sub.add_parser("recover-flatpak", help="Restore retained deployment matching the committed prefix generation")
    p.add_argument("directory", help="Recovery directory printed by cage update")
    p.set_defaults(func=cmd_recover_flatpak)

    p = sub.add_parser('release', help='Create, verify and deploy publisher-signed application releases')
    rsub = p.add_subparsers(dest='release_command', required=True)
    rp = rsub.add_parser('keygen', help='Generate an explicit publisher keypair; never replaces keys')
    rp.add_argument('--private-key', required=True)
    rp.add_argument('--public-key', required=True)
    rp.set_defaults(func=cmd_release)
    rp = rsub.add_parser('create', help='Sign a release from qualified exports and evidence')
    rp.add_argument('spec')
    rp.add_argument('--private-key', required=True)
    rp.add_argument('--output', required=True)
    rp.add_argument('--engine', default='podman')
    rp.set_defaults(func=cmd_release)
    for operation in ('fetch', 'install', 'update', 'run', 'rollback', 'rollback-repair', 'recover', 'info'):
        rp = rsub.add_parser(operation)
        rp.add_argument('release' if operation in ('fetch', 'install', 'update', 'rollback-repair') else 'application')
        rp.add_argument('--key', required=True, help='Publisher public key obtained through a trusted channel')
        rp.add_argument('--format', required=True, choices=['flatpak', 'appimage', 'oci'])
        rp.add_argument('--cache-dir', help='Private retained release cache and installation ledger')
        if operation == 'run':
            rp.add_argument('--appimage-mode', choices=('extract', 'fuse'), default='extract',
                            help='Explicit managed AppImage execution adapter (default: extract)')
        if operation in ('install', 'update', 'rollback-repair'):
            rp.add_argument('--engine', default='podman')
            rp.add_argument('--state-dir', help='OCI persistent state parent, fixed at installation')
            rp.add_argument('--exports-dir', help='OCI document directory, fixed at installation')
            rp.add_argument('--accept-permissions', metavar='CONTRACT_SHA256', help='Explicitly accept the inspected v1 capability contract, including broad grants')
            rp.add_argument('--adopt-existing', action='store_true', help='Verify and adopt an exact existing v2 installation/state; never resets data')
        if operation in ('install', 'update', 'run', 'rollback', 'rollback-repair'):
            rp.add_argument('files', nargs='*', help='Documents to open during launch or trial')
        rp.set_defaults(func=cmd_release)

    p = sub.add_parser('permissions', help='Plan, inspect and adopt native-first v1 capabilities')
    psub = p.add_subparsers(dest='permissions_command', required=True)
    for operation in ('plan','inspect','bind','accept'):
        pp = psub.add_parser(operation)
        pp.add_argument('recipe' if operation == 'plan' else 'application')
        pp.add_argument('--format', required=True, choices=['oci','flatpak','appimage'])
        if operation == 'bind':
            from core.capabilities import BASES
            pp.add_argument('request')
            pp.add_argument('--base',required=True,choices=sorted(BASES))
            pp.add_argument('--path')
        if operation == 'accept':pp.add_argument('--contract',required=True,help='Inspected capability contract SHA256')
        pp.set_defaults(func=cmd_permissions)

    # image
    p = sub.add_parser("image", help="Inspect and verify Cage application OCI images")
    isub = p.add_subparsers(dest="image_command", required=True)

    ip = isub.add_parser("verify", help="Verify OCI labels match embedded Cage metadata")
    ip.add_argument("image", help="OCI image reference to verify")
    ip.add_argument("--engine", default=None,
                    help="Container engine (podman, docker). Auto-detect if omitted.")
    ip.add_argument("--timeout", type=int, default=60,
                    help="Max seconds for image inspect/read commands")
    ip.set_defaults(func=cmd_image_verify)

    # container
    p = sub.add_parser("container", help="Manage Cage runtime OCI containers")
    csub = p.add_subparsers(dest="container_command", required=True)

    cp = csub.add_parser("list", help="List available container build definitions")
    cp.set_defaults(func=cmd_container_list)

    cp = csub.add_parser("build", help="Build a runtime container image")
    cp.add_argument("provider",
                    choices=list_providers(),
                    help="Runtime provider name")
    cp.add_argument("version",
                    help="Wine version tag (e.g. 11.0)")
    cp.add_argument("--engine", default="docker",
                    help="Container build engine (docker/podman)")
    cp.add_argument("--registry",
                    help="Registry to tag and push to")
    cp.add_argument("--push", action="store_true",
                    help="Push after building")
    cp.set_defaults(func=cmd_container_build)

    cp = csub.add_parser("ref", help="Print OCI image reference")
    cp.add_argument("provider", help="Provider name")
    cp.add_argument("version", help="Version tag")
    cp.set_defaults(func=cmd_container_ref)

    for operation, help_text in (
        ("export-oci", "Export a local Podman runtime without changing its config identity"),
        ("verify-oci", "Verify a single-platform OCI runtime archive offline"),
        ("import-oci", "Load a verified config-addressed runtime archive into the selected Podman store"),
    ):
        cp = csub.add_parser(operation, help=help_text)
        if operation == "export-oci":
            cp.add_argument("image")
        cp.add_argument("archive")
        cp.add_argument("--config", required=True, help="Pinned runtime config digest, including sha256:")
        cp.add_argument("--architecture", required=True, choices=["amd64", "arm64"])
        if operation != "export-oci":
            cp.add_argument("--archive-sha256", required=operation == "import-oci")
        cp.set_defaults(func=cmd_container_oci)

    # upstream candidate discovery
    p = sub.add_parser("runners", help="Discover upstream runtime candidates")
    rsub = p.add_subparsers(dest="runners_command", required=True)

    rp = rsub.add_parser("discover", help="Report upstream source candidates without installing or promoting them")
    rp.add_argument("--family", help="Limit discovery to one monitored runtime family")
    rp.add_argument("--previous", help="Previous discovery JSON used to detect changed upstream tag identities")
    rp.add_argument("--limit", type=int, default=3, help="Maximum returned candidates per family")
    rp.set_defaults(func=cmd_runners_discover)

    # bundle
    p = sub.add_parser("bundle", help="Inspect and verify Cage execution bundles")
    bsub = p.add_subparsers(dest="bundle_command", required=True)

    bp = bsub.add_parser("inspect", help="Print bundle summary from metadata/graph.json")
    bp.add_argument("bundle", help="Path to Cage bundle directory")
    bp.set_defaults(func=cmd_bundle_inspect)

    bp = bsub.add_parser("verify", help="Validate bundle contract and graph consistency")
    bp.add_argument("bundle", help="Path to Cage bundle directory")
    bp.set_defaults(func=cmd_bundle_verify)

    # artifacts
    p = sub.add_parser("artifacts", help="List and resolve locally indexed Cage artifacts")
    asub = p.add_subparsers(dest="artifacts_command", required=True)

    ap = asub.add_parser("list", help="Print the local artifact index")
    ap.add_argument("--index", default=None,
                    help="Artifact index path (default: dist/.cage/artifacts.json)")
    ap.set_defaults(func=cmd_artifacts_list)

    ap = asub.add_parser("resolve", help="Resolve app or app@version to a bundle")
    ap.add_argument("reference", help="Artifact reference, e.g. notepad-plus-plus or notepad-plus-plus@8.6.0")
    ap.add_argument("--index", default=None,
                    help="Artifact index path (default: dist/.cage/artifacts.json)")
    ap.set_defaults(func=cmd_artifacts_resolve)

    # sources
    p = sub.add_parser("sources", help="Verify recipe source files and hashes")
    ssub = p.add_subparsers(dest="sources_command", required=True)

    sp = ssub.add_parser('prepare', help='Prepare a pinned portable archive and recipe artwork')
    sp.add_argument('manifest')
    sp.add_argument('--workspace')
    sp.add_argument('--source-id', help='Choose a source when the recipe declares more than one')
    sp.add_argument('--stage-name', help='Staging name; defaults to application name-version')
    sp.add_argument('--icon-only', action='store_true', help='Prepare just the recipe artwork')
    sp.set_defaults(func=cmd_sources_prepare)

    sp = ssub.add_parser("verify", help="Verify local recipe sources and sha256 values")
    sp.add_argument("manifest", help="Path to Cage manifest")
    sp.add_argument("--workspace", help="Workspace root for relative local sources (default: cwd)")
    sp.set_defaults(func=cmd_sources_verify)

    sp = ssub.add_parser("audit", help="Audit local recipe source paths for blocked policy artifacts")
    sp.add_argument("manifest", help="Path to Cage manifest")
    sp.add_argument("--workspace", help="Workspace root for relative local sources (default: cwd)")
    sp.set_defaults(func=cmd_sources_audit)

    # media
    p = sub.add_parser("media", help="Stage BYO media into the Cage workspace")
    msub = p.add_subparsers(dest="media_command", required=True)

    mp = msub.add_parser("stage", help="Stage local BYO media under sources/<name>/media")
    mp.add_argument("source", help="Local directory, archive, ISO, or file to stage")
    mp.add_argument("--name", required=True, help="Safe source id/name for workspace staging")
    mp.add_argument("--workspace", help="Workspace root for staged media (default: cwd)")
    mp.add_argument("--overwrite", action="store_true", help="Replace an existing staged media directory")
    mp.set_defaults(func=cmd_media_stage)


    # debug helpers
    p = sub.add_parser("debug", help="Debug Cage bundles and installer workflows")
    dsub = p.add_subparsers(dest="debug_command", required=True)

    dp = dsub.add_parser("checkpoint", help="Inspect or resume prepared-prefix checkpoints")
    cpsub = dp.add_subparsers(dest="checkpoint_command", required=True)

    cp = cpsub.add_parser("inspect", help="Locate and validate a checkpoint bundle or output parent")
    cp.add_argument("path", help="Checkpoint bundle path or compat-test output parent")
    cp.set_defaults(func=cmd_debug_checkpoint_inspect)

    cp = cpsub.add_parser("resume", help="Copy a checkpoint bundle into a fresh mutable attempt directory")
    cp.add_argument("path", help="Checkpoint bundle path or compat-test output parent")
    cp.add_argument("--output", required=True, help="Directory where the fresh attempt bundle will be copied")
    cp.add_argument("--name", help="Attempt bundle directory name")
    cp.add_argument("--overwrite", action="store_true", help="Replace an existing attempt bundle")
    cp.set_defaults(func=cmd_debug_checkpoint_resume)

    # failure analysis
    p = sub.add_parser("failure", help="Analyze Windows/Wine installer failure logs")
    fsub = p.add_subparsers(dest="failure_command", required=True)

    fp = fsub.add_parser("analyze", help="Analyze a Cage bundle, log directory, or log file")
    fp.add_argument("path", help="Bundle directory, log directory, or log file to analyze")
    fp.add_argument("--no-write", action="store_true", help="Do not write metadata/failure-analysis.json or failure-summary.md")
    fp.set_defaults(func=cmd_failure_analyze)

    # compatibility evidence
    p = sub.add_parser("compat", help="Collect compatibility evidence for a recipe")
    csub = p.add_subparsers(dest="compat_command", required=True)

    cp = csub.add_parser("test", help="Run source/build/verify/run-plan compatibility evidence pass")
    cp.add_argument("manifest", help="Path to Cage manifest")
    cp.add_argument("--workspace", help="Workspace root for relative local sources (default: cwd)")
    cp.add_argument("--output", default="dist", help="Output directory for evidence bundles")
    cp.add_argument("--graphics", choices=["headless", "selkies"], default="headless", help="Graphics mode for run-plan/run evidence")
    cp.add_argument("--network", choices=["none", "bridge", "host"], help="Runtime network mode for run-plan/run evidence")
    cp.add_argument("--engine", default=None, help="Container engine name to record/use in evidence")
    cp.add_argument("--mode", choices=["dry-run", "build", "run"], default="dry-run", help="Evidence mode: dry-run, real build, or real build+run")
    cp.add_argument("--build-timeout", type=int, default=600, help="Max seconds for real build mode")
    cp.add_argument("--run-timeout", type=int, default=None, help="Max seconds for real run mode")
    cp.add_argument("--entrypoint", action="append", default=[], help="Suite entrypoint id to include in run-plan/run evidence; repeatable")
    cp.add_argument("--all-entrypoints", action="store_true", help="Collect run-plan/run evidence for every manifest entrypoint")
    cp.add_argument("--file", action="append", default=[], help="Host file to pass to selected entrypoint(s); repeatable")
    cp.add_argument("--module-cache-dir", help="Module payload cache directory for downloads used during builds")
    cp.add_argument("--resume-from-bundle", help="Prepared checkpoint bundle or output parent to seed into the new attempt")
    cp.set_defaults(func=cmd_compat_test)

    cp = csub.add_parser("corpus", help="Print the default curated compatibility corpus")
    cp.set_defaults(func=cmd_compat_corpus)

    # export
    p = sub.add_parser("export", help="Export Cage bundles to deployable artifacts")
    esub = p.add_subparsers(dest="export_command", required=True)

    ep = esub.add_parser("flatpak", help="Export a qualified desktop-target bundle as a Flatpak")
    ep.add_argument("bundle", help="Desktop-target bundle path")
    ep.add_argument("--artifact-index", default=None)
    ep.add_argument("--output", help="Output .flatpak file")
    ep.add_argument("--multiarch-for", metavar="APP_ID", help="Approve the exact v0 target's Flatpak multiarch request")
    ep.add_argument("--allow-gpu", action="store_true", help="Declare native DRI in a standalone v0 Flatpak")
    ep.add_argument("--context-dir", help="New staging directory retained for inspection")
    ep.add_argument("--flatpak-store", default=".cage/flatpak", help="Isolated build-time Flatpak store")
    ep.add_argument("--timeout", type=int, default=900)
    ep.add_argument("--dry-run", action="store_true")
    ep.set_defaults(func=cmd_export_flatpak)

    ep = esub.add_parser("appimage", help="Export a qualified desktop seed as a native AppImage")
    ep.add_argument("bundle", help="Desktop-target bundle path")
    ep.add_argument("--artifact-index", default=None)
    ep.add_argument("--output", help="Output .AppImage file")
    ep.add_argument("--context-dir", help="New staging directory retained for inspection")
    ep.add_argument("--flatpak-store", default=".cage/flatpak", help="Build-time pinned native payload store")
    ep.add_argument("--tool-cache", default=".cage/appimage-tools", help="Checksum-verified tool cache")
    ep.add_argument("--allow-host-access", action="store_true",
                    help="Accept ordinary host-process filesystem/network access; AppImage cannot enforce recipe isolation")
    ep.add_argument("--timeout", type=int, default=1800)
    ep.add_argument("--dry-run", action="store_true")
    ep.set_defaults(func=cmd_export_appimage)

    ep = esub.add_parser("oci", help="Export a verified bundle as a runnable OCI application image")
    ep.add_argument("bundle", help="Path to Cage bundle directory or app name from artifact index")
    ep.add_argument("--artifact-index", default=None,
                    help="Artifact index path for resolving app names (default: dist/.cage/artifacts.json)")
    ep.add_argument("--tag", required=True, help="Output OCI image tag")
    ep.add_argument("--dry-run", action="store_true", help="Print the OCI export plan without building")
    ep.add_argument("--graphics", choices=["headless", "selkies", "desktop"], default="headless",
                    help="Application image session target")
    ep.add_argument("--engine", default=None, help="Container build engine (podman, docker). Auto-detect if omitted.")
    ep.add_argument("--context-dir", help="Optional build context directory to materialize")
    ep.add_argument("--timeout", type=int, default=600, help="Max seconds for image build/push commands")
    ep.add_argument("--push", action="store_true", help="Push the image after a successful local build")
    ep.set_defaults(func=cmd_export_oci)

    ep = esub.add_parser("kube", help="Export Kubernetes manifests for a Cage app image")
    ep.add_argument("bundle", help="Path to Cage bundle directory or app name from artifact index")
    ep.add_argument("--artifact-index", default=None,
                    help="Artifact index path for resolving app names (default: dist/.cage/artifacts.json)")
    ep.add_argument("--image", required=True, help="Digest-pinned OCI image ref, e.g. ghcr.io/org/app@sha256:...")
    ep.add_argument("--engine", default=None, help="Container engine used to verify Selkies image metadata")
    ep.add_argument("--namespace", default="default", help="Kubernetes namespace for generated resources")
    ep.add_argument("--name", help="Kubernetes resource base name; defaults to sanitized app name")
    ep.add_argument("--state-size", default="10Gi", help="State PVC size when PVCs are enabled")
    ep.add_argument("--exports-size", default="10Gi", help="Exports PVC size when PVCs are enabled")
    ep.add_argument("--replicas", type=int, default=1, help="Deployment replica count")
    ep.add_argument("--graphics", choices=["headless", "selkies"], default="headless", help="CAGE_GRAPHICS value")
    ep.add_argument("--no-pvc", action="store_true", help="Use emptyDir volumes instead of PVCs")
    ep.add_argument("--allow-mutable-tag", action="store_true", help="Allow tag-only image refs instead of requiring @sha256")
    ep.add_argument("--output", help="Write Kubernetes YAML to this file; required unless --dry-run")
    ep.add_argument("--dry-run", action="store_true", help="Print the Kubernetes export plan without writing YAML")
    ep.set_defaults(func=cmd_export_kube)

    # providers
    p = sub.add_parser("providers", help="List available runtime providers")
    p.add_argument("--version", default="latest",
                   help="Version to resolve against")
    p.add_argument("--json", action="store_true", help="Return the providers in one JSON document")
    p.set_defaults(func=cmd_providers)

    return parser


def main(argv=None):
    parser = build_parser()
    args, unknown = parser.parse_known_args(argv)
    if unknown:
        # Python 3.11 argparse does not resume a trailing ``nargs='*'``
        # positional after optional arguments in a subparser.  Cage supports
        # Python 3.11, so recover only non-option run-file arguments while
        # continuing to reject misspelled or unsupported flags.
        if (args.command in {"run", "update", "rollback", "migrate", "rollback-repair"} or
            args.command == 'release' and getattr(args, 'release_command', '') in {'install', 'update', 'run', 'rollback', 'rollback-repair'}) and all(not item.startswith("-") for item in unknown):
            args.files.extend(unknown)
        else:
            parser.error(f"unrecognized arguments: {' '.join(unknown)}")
    try:
        return args.func(args)
    except StorageError as exc:
        print(f"cage: storage error: {exc}", file=sys.stderr)
        return 15
    except (ManifestError, CapabilityError) as exc:
        print(f"cage: manifest error: {exc}", file=sys.stderr)
        return 2
    except DesktopError as exc:
        print(f"cage: desktop export error: {exc}", file=sys.stderr)
        return 14
    except FileExistsError as exc:
        print(f"cage: artifact exists: {exc}", file=sys.stderr)
        return 3
    except RunError as exc:
        print(f"cage: run error: {exc}", file=sys.stderr)
        return 4
    except OCIExportError as exc:
        print(f"cage: export error: {exc}", file=sys.stderr)
        return 5
    except KubeExportError as exc:
        print(f"cage: kube export error: {exc}", file=sys.stderr)
        return 7
    except MediaStageError as exc:
        print(f"cage: media error: {exc}", file=sys.stderr)
        return 11
    except FailureAnalysisError as exc:
        print(f"cage: failure-analysis error: {exc}", file=sys.stderr)
        return 12
    except CheckpointError as exc:
        print(f"cage: checkpoint error: {exc}", file=sys.stderr)
        return 13
    except ArtifactIndexError as exc:
        print(f"cage: artifact index error: {exc}", file=sys.stderr)
        return 6
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
