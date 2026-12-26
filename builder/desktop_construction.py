"""Verified inputs and deterministic construction identity for desktop builds."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import shutil
import tempfile

from artifact.desktop import validate_desktop_recipe
from builder.pipeline import build_plan, generate_build_script
from core import media, windows_paths, wine_prefix
from core.sources import audit_manifest_sources, sha256_file, verify_manifest_sources
from runtime.desktop_launch import DesktopError, digest_json, inventory_tree, verify_inventory


def _inputs(manifest):
    for module in manifest.modules:
        if module.type == "files":
            for mapping in module.mappings:
                if "source" in mapping:
                    yield mapping["source"], mapping.get("sha256")
        elif module.type == "registry" and module.file:
            yield module.file, module.sha256


def _relative(name):
    if (not name or any(ord(c) < 32 for c in name) or ":" in name or "\\" in name
            or any(p in {"", ".", ".."} for p in name.split("/"))):
        raise DesktopError("deferred inputs require canonical relative workspace paths")
    return name


def construction_plan(manifest):
    """Describe a deferred Flatpak build without opening the workspace or embedding commands."""
    from core.modules import direct3d
    if direct3d.requested(manifest):
        raise DesktopError("Direct3D modules require an eager desktop build")
    target = validate_desktop_recipe(manifest)
    if target["architecture"] != "x86_64" or target["provider"] != "wine":
        raise DesktopError("deferred Flatpak construction requires the x86_64 Wine target")
    if not manifest.sources:
        raise DesktopError("deferred construction requires pinned local sources")
    sources = {}
    for source in manifest.sources:
        name = _relative(source.path)
        if name in sources or not re.fullmatch("[a-f0-9]{64}", source.sha256 or ""):
            raise DesktopError("deferred sources need unique paths and lowercase SHA-256 pins")
        sources[name] = source

    # A local media-stage receipt cannot choose between different trusted archives.
    # Bind every module input before accepting any local data.
    archives = [s for s in sources.values() if s.type == "archive"]
    bindings = {}
    for name, pin in _inputs(manifest):
        name = _relative(name)
        if name in sources:
            source = sources[name]
            if pin and pin != source.sha256:
                raise DesktopError("module checksum differs from declared source")
        else:
            if pin or len(archives) != 1:
                raise DesktopError("deferred input needs a declared file or one pinned archive")
            source = archives[0]
        bindings[name] = source.id
    if any(str(parent) in bindings for name in bindings for parent in Path(name).parents):
        raise DesktopError("overlapping deferred input paths")

    script = generate_build_script(manifest, settle_prefix=True)
    return {
        "schemaVersion": "cage.flatpak-construction/v1",
        "manifestDigest": digest_json(manifest.to_dict()),
        "target": target,
        "inputs": bindings,
        "operationsDigest": digest_json(build_plan(manifest)),
        "buildScriptSha256": hashlib.sha256(script.encode()).hexdigest(),
        "helpers": {Path(m.__file__).name: sha256_file(Path(m.__file__))
                    for m in (media, windows_paths, wine_prefix)},
    }


def verify_staging(bundle, plan, inputs, input_inventory):
    """Compare the actual execution files to the independently pinned local compilation."""
    verify_inventory(inputs, input_inventory)
    build = bundle / "build"
    for name, expected in {**plan["helpers"], "run.sh": plan["buildScriptSha256"]}.items():
        path = build / name
        if path.is_symlink() or sha256_file(path) != expected:
            raise DesktopError(f"construction helper or script changed: {name}")
    recipe = json.loads((bundle / "manifest.cage.json").read_text())
    operations = json.loads((build / "build-plan.json").read_text())
    if (digest_json(recipe) != plan["manifestDigest"] or not isinstance(operations, dict)
            or digest_json(operations.get("phases")) != plan["operationsDigest"]):
        raise DesktopError("construction recipe or ordered operations changed")


def preflight_sources(manifest, workspace, *, mono=False, plan=None):
    if plan is not None:
        root = Path(workspace).resolve()
        for name in [*(s.path for s in manifest.sources), *plan["inputs"]]:
            path = root / name
            if path.resolve() != path:
                raise DesktopError("linked deferred input path")
        for source in manifest.sources:
            if not (root / source.path).is_file():
                raise DesktopError(f"missing local construction source: {source.id}")
    integrity = verify_manifest_sources(manifest, workspace=workspace)
    policy = audit_manifest_sources(manifest, workspace=workspace)
    if not integrity["valid"] or not policy["valid"]:
        raise DesktopError("source preflight failed: " + "; ".join([*integrity["errors"], *policy["errors"]]))
    if (not manifest.sources and not mono) or any(not source.sha256 for source in manifest.sources):
        raise DesktopError("desktop builds require checksum-pinned source declarations")
    return integrity, policy


def snapshot_sources(manifest, workspace, destination, *, plan=None):
    """Copy only consumed module inputs and verify the bytes that will be mounted."""
    workspace, destination = Path(workspace).resolve(), Path(destination)
    destination.mkdir(parents=True, exist_ok=True)
    if plan is not None and (destination.is_symlink() or any(destination.iterdir())):
        raise DesktopError("deferred input destination must be fresh")
    for name, declared_hash in _inputs(manifest):
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise DesktopError("desktop inputs must be relative workspace paths")
        source, copied = workspace / relative, destination / relative
        if copied.exists():
            continue
        if source.is_symlink():
            raise DesktopError("desktop source cannot be a symlink")
        copied.parent.mkdir(parents=True, exist_ok=True)
        if source.is_file():
            pins = [s.sha256 for s in manifest.sources if s.path == name and s.sha256]
            expected = declared_hash or (pins[0] if pins else None)
            if not expected:
                raise DesktopError(f"desktop file source needs a checksum: {name}")
            shutil.copyfile(source, copied)
            if sha256_file(copied) != expected:
                raise DesktopError(f"copied desktop source hash mismatch: {name}")
        elif source.is_dir():
            receipt_path = source.parent / "metadata/media-stage.json"
            if receipt_path.parent.is_symlink() or receipt_path.is_symlink() or not receipt_path.is_file():
                raise DesktopError(f"directory input needs Cage media staging from a pinned archive: {name}")
            receipt = json.loads(receipt_path.read_text())
            if not isinstance(receipt, dict):
                raise DesktopError(f"invalid media staging receipt: {name}")
            matches = [s for s in manifest.sources if s.sha256 == receipt.get("sourceSha256") and s.path]
            if len(matches) != 1 or (plan is not None and matches[0].id != plan["inputs"][name]):
                raise DesktopError(f"staged directory has no unique pinned archive: {name}")
            archive = workspace / matches[0].path
            with tempfile.TemporaryDirectory() as td:
                if archive.is_symlink() or not archive.is_file():
                    raise DesktopError("staged archive hash mismatch")
                private = Path(td) / "input" / archive.name
                private.parent.mkdir()
                shutil.copyfile(archive, private)
                if sha256_file(private) != matches[0].sha256:
                    raise DesktopError("staged archive hash mismatch")
                expected = media.stage_media(private, name="verified", workspace=Path(td))
                inventory = inventory_tree(Path(expected["stagedPath"]))
                shutil.copytree(source, copied, symlinks=True)
                verify_inventory(copied, inventory)
        else:
            raise DesktopError(f"missing desktop source: {name}")
    return destination
