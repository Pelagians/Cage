"""Shared, format-independent desktop payload and qualification boundary."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import re
import shutil

from artifact.inspection import verify_bundle
from artifact.graph import DESKTOP_SCHEMA_VERSION
from artifact.linux_state import declared_outputs
from core.compatibility import compatibility_environment, compile_wine_dll_overrides
from core.manifest import Manifest
from runtime.catalog import desktop_target
from runtime.desktop_launch import DesktopError, copy_file, digest_json, inventory_tree, verify_inventory, windows_path


def stage_notices(source, destination):
    """Retain deduplicated SDK notices without their /usr absolute links."""
    destination = Path(destination)
    shutil.copytree(source, destination, symlinks=True, copy_function=shutil.copy2)
    for path in destination.rglob('*'):
        if path.is_symlink() and os.path.isabs(os.readlink(path)):
            original = Path(os.readlink(path))
            if not original.is_relative_to('/usr/share/licenses'):
                raise DesktopError('unexpected platform license link: ' + str(original))
            target = destination / original.relative_to('/usr/share/licenses')
            path.unlink()
            path.symlink_to(os.path.relpath(target, path.parent))
    inventory_tree(destination)


def stage_desktop_fonts(destination, platform_root):
    """Identical pinned font families and aliases for both desktop formats."""
    destination, platform_root = Path(destination), Path(platform_root)
    fonts = destination / 'share/fonts/cage-desktop'
    source = platform_root / 'share/fonts'
    inventory_tree(source)  # Reject escaping links and special files before copying.
    shutil.copytree(source, fonts, copy_function=shutil.copy2)
    stage_notices(platform_root / 'share/licenses', destination / 'share/licenses/cage-desktop-platform')
    config = destination / 'share/cage/fonts.conf'
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('<?xml version="1.0"?><!DOCTYPE fontconfig SYSTEM "urn:fontconfig:fonts.dtd">'
        '<fontconfig><dir prefix="relative">../fonts/cage-desktop</dir>'
        '<cachedir prefix="xdg">fontconfig</cachedir>'
        '<alias><family>sans-serif</family><prefer><family>DejaVu Sans</family></prefer></alias>'
        '<alias><family>serif</family><prefer><family>Liberation Serif</family></prefer></alias>'
        '<alias><family>monospace</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>'
        '<alias><family>Tahoma</family><prefer><family>DejaVu Sans</family></prefer></alias>'
        '<alias><family>Arial</family><prefer><family>Liberation Sans</family></prefer></alias>'
        '<alias><family>Courier New</family><prefer><family>Liberation Mono</family></prefer></alias>'
        '<alias><family>Consolas</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>'
        '<alias><family>Lucida Console</family><prefer><family>DejaVu Sans Mono</family></prefer></alias>'
        '<alias><family>Segoe UI</family><prefer><family>Carlito</family></prefer></alias>'
        '</fontconfig>\n')


def validate_desktop_recipe(manifest, *, mono=False, locked_dependencies=False, stored=False):
    manifest = manifest.for_target()
    target = desktop_target(manifest.runtime.provider)
    if not manifest.desktop or not manifest.launch:
        raise DesktopError("desktop export requires desktop metadata and a default launch")
    if manifest.runtime.provider != target["provider"] or manifest.runtime.version != target["version"]:
        raise DesktopError("the desktop target requires its pinned Wine provider/version")
    if (manifest.runtime.image or manifest.runtime.digest or manifest.runtime.source
            or manifest.runtime.channel and manifest.runtime_target is None):
        raise DesktopError("custom OCI images/runners cannot be substituted for a qualified desktop runtime")
    wayland = manifest.runtime.wine_graphics == 'wayland'
    if wayland:
        if manifest.schema_version == 'cage.app/v1':
            displays = [r for r in manifest.to_dict()['permissions']['requests'] if r['kind'] == 'display']
            allowed = (target['architecture']=='x86_64' and target['provider']=='wine' and target['version']=='11.0'
                       and len(displays)==1 and displays[0]['backend']=='wayland' and displays[0]['required'])
        else:
            # Installed legacy ARM apps retain their existing state/profile ABI.
            # This explicit candidate does not qualify ARM v1 permission parity.
            allowed = target['architecture']=='aarch64' and target['provider']=='wine-arm64ec' and target['version']=='11.20'
        if not allowed:
            raise DesktopError('native Wayland requires its pinned desktop target and matching display selection')
        target = {**target, 'id':target['id']+'-wayland', 'graphics':'wayland'}
    if (manifest.runtime.wine_graphics != "xwayland" and not wayland) or (manifest.schema_version != "cage.app/v1" and manifest.runtime.network != "none") or manifest.build.network != "none":
        raise DesktopError("desktop builds require an admitted display backend and offline build/run")
    if manifest.exports:
        raise DesktopError("additional outputs need later desktop qualification")
    # Reuse the suite schema, but qualify only the default application here.
    for entry in manifest.entrypoints:
        if (len(manifest.entrypoints) != 1 or entry['executable'] != manifest.launch.entrypoint
                or entry.get('args', []) != manifest.launch.args
                or entry.get('env', {}) != manifest.launch.env
                or entry.get('workingDirectory') != manifest.launch.working_directory):
            raise DesktopError("desktop associations currently require one entrypoint identical to launch")
    for association in manifest.file_associations:
        if not association.get('mime') or any(not re.fullmatch(r'[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*', mime)
                                               for mime in association['mime']):
            raise DesktopError("desktop associations require explicit valid MIME types")
    from core.modules.direct3d import Direct3DModule
    for module in manifest.modules:
        if isinstance(module, Direct3DModule) and not (mono or locked_dependencies):
            continue
        if module.type == "chocolatey" and mono and target["architecture"] == "x86_64":
            continue
        if (locked_dependencies and not mono and target["architecture"] == "x86_64"
                and (module.type in {"windows-service", "install", "dll"}
                     or (module.type == "extract" and module.sha256 and module.archive_format() == "zip"
                         and module.target[:2].lower() == "c:"))):
            continue
        if module.type not in {"files", "registry", "check"} or (module.type == "check" and module.command):
            raise DesktopError(f"desktop builds do not support module {module.type}; foundation and Linux-state workflows remain container-only")
    if mono:
        from builder.desktop_mono import validate_requests
        validate_requests(manifest)
        if not stored:
            _source_xdt_dll_overrides(manifest)
    policy = manifest.compatibility
    if policy.get("arch", "win64") != "win64" or policy.get("graphics", {}).get("backend", "wined3d") not in {"wined3d", "none", "auto"}:
        raise DesktopError("desktop builds require win64 prefixes and builtin Wine graphics")
    env = {**compatibility_environment(policy), **manifest.launch.env}
    for key in env:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise DesktopError("invalid desktop environment key")
        if key in {"PATH", "WINEPREFIX", "WINE", "WINESERVER", "WINELOADER", "HOME", "FLATPAK_ID"} or key.startswith(("LD_", "DYLD_", "XDG_")):
            raise DesktopError(f"desktop environment key is runtime-owned: {key}")
        if manifest.schema_version == 'cage.app/v1' and (key.startswith('CAGE_') or key in {'DISPLAY','WAYLAND_DISPLAY','WAYLAND_SOCKET','XAUTHORITY'}):
            raise DesktopError('v1 managed environment keys are runtime-owned')
    if "WINEARCH" in manifest.launch.env:
        raise DesktopError("launch.env cannot override desktop WINEARCH")
    if env.get("WINEARCH", "win64") != "win64":
        raise DesktopError("desktop compatibility environment must use win64")
    return target


def _stored_manifest(manifest, sealed):
    if manifest.runtime_target or not manifest.execution.get("runtimeTargets"):
        return manifest
    if not isinstance(sealed, dict) or not sealed.get("architecture"):
        raise DesktopError("missing desktop execution architecture")
    return manifest.for_target(sealed["architecture"])


def stored_desktop_target(manifest, sealed, *, mono=False, locked_dependencies=False):
    """Admit an exact beta seal for export without rebinding it to today's pins."""
    manifest = _stored_manifest(manifest, sealed)
    current = validate_desktop_recipe(manifest, mono=mono, locked_dependencies=locked_dependencies, stored=True)
    if sealed == current:
        return current
    if current["provider"] == "wine-arm64ec":
        from runtime.arm64ec import existing_runtime_target
        previous = existing_runtime_target(sealed)
        # The exporter materializes the current RPM payload. Older FEX variants
        # remain readable by their own retained launchers, never repackaged.
        if previous["payloadDigest"] == current["payloadDigest"] and previous["graphics"] == current["graphics"]:
            return previous
    else:
        previous = json.loads((Path(__file__).resolve().parents[1] / "runtime/legacy/desktop-wine-11.0.json").read_text())
        if current["graphics"] == "wayland":
            previous = {**previous, "id": previous["id"] + "-wayland", "graphics": "wayland"}
        if sealed == previous:
            return previous
    raise DesktopError("unknown desktop runtime target or display backend; retained the original bundle")


def normalize_seed(prefix):
    """Remove only generated build-host mappings from a fresh build prefix."""
    prefix = Path(prefix)
    from runtime.desktop_launch import _real_path
    users = _real_path(prefix, "drive_c/users")
    if users.exists() and any(p.is_symlink() for p in users.iterdir()):
        raise DesktopError("linked Wine user; seed retained")
    for path in _real_path(prefix, "dosdevices").iterdir():
        if path.name != "c:":
            if not path.is_symlink():
                raise DesktopError(f"unexpected Wine drive object: {path}")
            path.unlink()
    for path in users.glob("*/*"):
        if path.is_symlink() and os.path.isabs(os.readlink(path)):
            if path.name not in {"Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos", "Templates"}:
                raise DesktopError(f"unexpected generated user link: {path}")
            path.unlink()
            path.mkdir()
    return inventory_tree(prefix)


def seal_desktop_bundle(bundle, target, runtime_evidence):
    bundle = Path(bundle)
    inventory = normalize_seed(bundle / "prefix")
    recipe = json.loads((bundle / "manifest.cage.json").read_text())
    if (recipe.get("desktop") or {}).get("icon"):
        from artifact.icons import installed_icon
        installed_icon(bundle / "prefix", recipe, inventory=inventory, source=bundle / "metadata/icon-source")
    graph_path = bundle / "metadata/graph.json"
    graph = json.loads(graph_path.read_text())
    graph["recipeRuntime"] = {"builder": graph["builderRuntime"], "runner": graph["runnerRuntime"]}
    native = {"provider": target["provider"], "version": target["version"], "resolvedVersion": target["version"],
              "launcher": "wine", "executionTarget": target, "targetDigest": digest_json(target), "network": "none"}
    graph.update(schemaVersion=DESKTOP_SCHEMA_VERSION, executionTarget=target,
                 builderRuntime=native, runnerRuntime=native,
                 graphics={"defaultMode": "desktop", "supportedModes": ["desktop"],
                           "sessionBackend": target['graphics'], "wineGraphics": "wayland" if target['graphics']=='wayland' else "xwayland"})
    for node in graph["nodes"]:
        if node["kind"] == "runtime-image":
            node.update(kind="runtime-target", label=target["id"], runtime=native)
    graph_path.write_text(json.dumps(graph, indent=2, sort_keys=True) + "\n")
    (bundle / "runtime/runtime.json").write_text(json.dumps(native, indent=2, sort_keys=True) + "\n")
    receipt = {"schemaVersion": "cage.desktop-build/v0", "target": target,
               "seedDigest": digest_json(inventory), "inventory": inventory,
               "manifestDigest": digest_json(recipe),
               "buildScriptSha256": hashlib.sha256((bundle / "build/run.sh").read_bytes()).hexdigest()
                    if (bundle / "build/run.sh").is_file() else None,
               "runtimeEvidence": runtime_evidence,
               "qualification": "built-with-target-runtime; application workflow proof is separate"}
    (bundle / "metadata/desktop-build.json").write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")
    return receipt


def serialized_seed_inventory(inventory, format):
    """Flatpak normalizes files and directories. AppImage extraction recreates directories."""
    result = []
    for row in inventory:
        if row["type"] == "directory":
            row = dict(row, mode=0o755)
        elif format == "flatpak" and row["type"] == "file":
            row = dict(row, mode=0o755 if row["mode"] & 0o111 else 0o644)
        result.append(row)
    return result


def stage_desktop_seed(bundle, destination, plan):
    """Verify the producer seal before applying packaging modes to a private copy."""
    bundle = Path(bundle)
    inventory = json.loads((bundle / "metadata/desktop-build.json").read_text())["inventory"]
    if digest_json(inventory) != plan.get("sourceBundleSeedDigest", plan["seedDigest"]):
        raise DesktopError("source inventory changed after export planning")
    seed = destination / "seed"
    shutil.copytree(bundle / "prefix", seed, symlinks=True, copy_function=copy_file)
    verify_inventory(seed, inventory)
    if "sourceBundleSeedDigest" in plan:
        deployed = serialized_seed_inventory(inventory, plan["format"])
        if digest_json(deployed) != plan["seedDigest"]:
            raise DesktopError("export seed does not match its serialized plan")
        for source, target in zip(inventory, deployed):
            if source["mode"] != target["mode"]:
                (seed / source["path"]).chmod(target["mode"])
        verify_inventory(seed, deployed)
        inventory = deployed
    manifest = json.loads((bundle / "manifest.cage.json").read_text())
    if digest_json(manifest) != plan["sourceManifestDigest"]:
        raise DesktopError("source manifest changed after export planning")
    for name, data in (("desktop.json", plan), ("seed-inventory.json", inventory), ("manifest.cage.json", manifest)):
        (destination / name).write_text(json.dumps(data, sort_keys=True) + "\n")
    return manifest


def create_desktop_export_plan(bundle, *, format=None):
    from artifact.revisions import read_build

    bundle = Path(bundle).resolve()
    verification = verify_bundle(bundle)
    if not verification.get("valid") or not verification.get("runnable"):
        raise DesktopError("desktop export requires a verified, materialized application bundle: "
                           + "; ".join(verification.get("errors", [])))
    parse_payload, graph, _, fields = read_build(bundle)
    if "compatibility" in parse_payload:
        parse_payload["compatibility"] = {k: v for k, v in parse_payload["compatibility"].items() if k != "schemaVersion"}
    manifest = _stored_manifest(Manifest.from_dict(parse_payload, stored=True), graph.get("executionTarget"))
    if declared_outputs(bundle):
        raise DesktopError("absolute Linux-state outputs are not portable desktop assets")
    path = bundle / "metadata/desktop-build.json"
    if path.is_symlink() or not path.is_file():
        raise DesktopError("bundle has no qualified desktop build; rebuild with cage build --target flatpak")
    receipt = json.loads(path.read_text())
    foundation = receipt.get("runtimeEvidence", {}).get("foundation")
    locked = receipt.get("runtimeEvidence", {}).get("dependencyLock")
    if locked is not None:
        if (not isinstance(locked, dict) or locked.get("format") not in ("flatpak", "appimage")
                or (format is not None and locked["format"] != format)):
            raise DesktopError("locked construction requires a separate build for each desktop format")
        dependency_receipt = bundle / "metadata/dependency-construction.json"
        if (dependency_receipt.is_symlink() or not dependency_receipt.is_file()
                or dependency_receipt.stat().st_size > 2 * 1024**2):
            raise DesktopError("desktop dependency construction receipt is missing or invalid")
        material = dependency_receipt.read_bytes()
        try:
            construction = json.loads(material)
        except (UnicodeError, ValueError) as exc:
            raise DesktopError("desktop dependency construction receipt is malformed") from exc
        if (hashlib.sha256(material).hexdigest() != locked.get("constructionSha256")
                or not isinstance(construction, dict)
                or construction.get("schemaVersion") != "cage.dependency-construction/v1"
                or construction.get("lockSha256") != locked.get("lockSha256")):
            raise DesktopError("desktop dependency construction receipt has changed")
    if foundation and format is not None and foundation["construction"]["format"] != format:
        raise DesktopError(f"native Mono requires a separate {format} application build")
    if foundation and foundation["construction"]["format"] == "appimage":
        from artifact.appimage import tools_lock
        if foundation["construction"]["appimageToolsSha256"] != digest_json(tools_lock()):
            raise DesktopError("AppImage tools changed since native Mono construction")
    target = stored_desktop_target(manifest, receipt.get("target"), mono=foundation is not None,
                                   locked_dependencies=locked is not None)
    target_path = bundle / "metadata/execution-target.json"
    if target_path.is_symlink() or not target_path.is_file() or json.loads(target_path.read_text()) != target:
        raise DesktopError("desktop execution target receipt is missing or inconsistent")
    if graph.get("schemaVersion") != DESKTOP_SCHEMA_VERSION or graph.get("executionTarget") != target:
        raise DesktopError("graph does not identify the actual desktop execution target")
    if receipt.get("schemaVersion") != "cage.desktop-build/v0" or receipt.get("target") != target:
        raise DesktopError("desktop runtime target mismatch")
    if receipt.get("manifestDigest") != digest_json(manifest.to_dict()):
        raise DesktopError("desktop recipe changed after build")
    inventory = receipt.get("inventory", [])
    if not inventory or digest_json(inventory) != receipt.get("seedDigest"):
        raise DesktopError("desktop inventory seal is invalid")
    verify_inventory(bundle / "prefix", inventory)
    if not manifest.runtime_target:
        # Declared widths were checked by verify_bundle. Legacy AMD64 also accepts WoW64.
        from compat.static_analysis import AnalysisError, pe_file_machine

        try:
            machine = pe_file_machine(windows_path(bundle / "prefix", manifest.launch.entrypoint))
        except (OSError, AnalysisError) as exc:
            raise DesktopError("desktop entrypoint is not a Windows PE executable") from exc
        if machine != 0x8664 and not (machine == 0x14C and target["architecture"] == "x86_64"):
            raise DesktopError("desktop entrypoint architecture is unsupported by the pinned Wine target")
    from runtime import desktop_launch
    launcher_hash = hashlib.sha256(Path(desktop_launch.__file__).read_bytes()).hexdigest()
    environment = {**compatibility_environment(manifest.compatibility), **manifest.launch.env}
    if foundation and "sourceXdt" in foundation["construction"].get("componentLocks", {}):
        overrides = _source_xdt_dll_overrides(manifest)
        if overrides:
            environment["WINEDLLOVERRIDES"] = overrides
    plan = {**fields, "schemaVersion": "cage.desktop-export-plan/v0", "application": {"name": manifest.name, "version": manifest.version},
            "desktop": manifest.desktop, "launch": manifest.launch.to_dict(),
            "mimeTypes": sorted({mime for item in manifest.file_associations for mime in item.get('mime', [])}),
            "display": {"policy": "xft-dpi", "fallbackDpi": 96, "fonts": "freedesktop-desktop/v1"},
            "environment": environment,
            "target": target, "seedDigest": receipt["seedDigest"],
            "sourceManifestDigest": receipt["manifestDigest"],
            "state": {"schemaVersion": "cage.desktop-state/v0", "managerVersion": 1, "launcherSha256": launcher_hash, "upgradePolicy": "explicit-qualified-generations" if manifest.desktop.get("updates") else "refuse-mismatch-retain-data"},
            "qualification": receipt["qualification"]}
    from artifact.icons import installed_icon
    plan["icon"] = installed_icon(bundle / "prefix", plan, inventory=inventory,
                                  source=bundle / "metadata/icon-source").selected
    if foundation:
        plan["foundation"] = foundation
    if format in ("flatpak", "appimage"):
        deployed = serialized_seed_inventory(inventory, format)
        if deployed != inventory or (format == "flatpak" and foundation):
            plan["sourceBundleSeedDigest"] = plan["seedDigest"]
            plan["seedDigest"] = digest_json(deployed)
    if locked:
        plan["dependencyLock"] = locked
    if format == "flatpak" and (manifest.runtime_target or {}).get("flatpakMultiarchFor"):
        plan["multiarchFor"] = manifest.runtime_target["flatpakMultiarchFor"]
    if manifest.schema_version == 'cage.app/v1':
        if target.get('architecture') != 'x86_64' or manifest.runtime.provider != 'wine' or manifest.runtime.version != '11.0':
            raise DesktopError('managed v1 desktop exports initially require native x86_64 Wine 11.0')
        plan.update(recipe=manifest.to_dict())
        plan['state'].update(managerVersion=2, schemaVersion='cage.desktop-state/v2')
    return plan


def _source_xdt_dll_overrides(manifest):
    policy = manifest.compatibility.get("dllPolicy", {})
    if ("WINEDLLOVERRIDES" in manifest.compatibility.get("env", {})
            or "WINEDLLOVERRIDES" in manifest.launch.env
            or policy.get("mscoree", "builtin") != "builtin"):
        raise DesktopError("source-XDT desktop requires builtin mscoree; use typed DLL policy for other DLLs")
    if policy:
        return compile_wine_dll_overrides(
            {"winemenubuilder.exe": "disabled", "mshtml": "disabled", **policy, "mscoree": "builtin"}
        )
    return ""
