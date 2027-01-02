"""Module-first Cage manifest parser."""
from __future__ import annotations

import json
from pathlib import Path
from dataclasses import dataclass, field, replace
from typing import Any

from core.chocolatey.assets.runtime_artifact import matches_runner_target, profile_identity

from .errors import ManifestError
from .desktop import normalize_desktop
from .helpers import _reject_unknown, _required_str, _optional_str, _drop_none, _load_strict_yaml
from .constants import (
    ROOT_FIELDS,
    RUNTIME_FIELDS,
    BUILD_FIELDS,
    LAUNCH_FIELDS,
    SOURCE_FIELDS,
    SUPPORTED_SCHEMA_VERSIONS,
    ALLOWED_RUNTIME_NETWORK_MODES,
    ALLOWED_WINE_GRAPHICS_MODES,
    ALLOWED_SOURCE_TYPES,
    ALLOWED_SOURCE_POLICIES,
    ENTRYPOINT_FIELDS,
    FILE_ASSOCIATION_FIELDS,
)
from ..compatibility import CompatibilityPolicyError, normalize_compatibility_policy
from ..modules import parse_module, ModuleBase, ModuleError


def load_manifest(path: Path) -> Manifest:
    return Manifest.from_dict(read_recipe(path)).bind_local_icon(path.parent)


def read_recipe(path: Path) -> dict:
    """Parse YAML or JSON before validating the requested recipe fields."""
    suffix = path.suffix.lower()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise ManifestError(f"file not found: {path}") from exc
    except (OSError, UnicodeError) as exc:
        raise ManifestError(f"cannot read recipe: {path}") from exc

    if suffix in {".yaml", ".yml"}:
        data = _load_strict_yaml(text)
    else:
        try:
            data = json.loads(text)
            if isinstance(data, dict) and data.get('schemaVersion') == 'cage.app/v1':
                def unique(pairs):
                    value = {}
                    for key, item in pairs:
                        if key in value:
                            raise ManifestError('duplicate JSON key: ' + key)
                        value[key] = item
                    return value
                data = json.loads(text, object_pairs_hook=unique)
        except json.JSONDecodeError as exc:
            raise ManifestError(f"invalid JSON at line {exc.lineno}, column {exc.colno}: {exc.msg}") from exc
    if not isinstance(data, dict):
        raise ManifestError("manifest root must be an object")
    return data


@dataclass(frozen=True)
class RuntimeSpec:
    """Runtime configuration."""
    provider: str
    version: str
    source: str | None = None
    channel: str | None = None
    digest: str | None = None
    image: str | None = None
    network: str = "none"
    wine_graphics: str = "xwayland"
    foundation: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RuntimeSpec:
        _reject_unknown(data, RUNTIME_FIELDS, "runtime")
        provider = _required_str(data, "runtime.provider")
        version = _required_str(data, "runtime.version")
        network = _optional_str(data, "network") or "none"
        foundation = _optional_str(data, "foundation")
        if "foundation" in data and foundation != "mono-chocolatey":
            raise ManifestError("runtime.foundation must be mono-chocolatey")
        
        if network not in ALLOWED_RUNTIME_NETWORK_MODES:
            raise ManifestError(
                f"runtime.network must be one of {sorted(ALLOWED_RUNTIME_NETWORK_MODES)}, got {network!r}"
            )
        wine_graphics = _optional_str(data, "wineGraphics") or "xwayland"
        if wine_graphics not in ALLOWED_WINE_GRAPHICS_MODES:
            raise ManifestError(
                "runtime.wineGraphics must be one of: "
                + ", ".join(sorted(ALLOWED_WINE_GRAPHICS_MODES))
            )
        if wine_graphics == "wayland" and provider not in {"wine", "staging", "wine-arm64ec"}:
            raise ManifestError(
                "runtime.wineGraphics native Wayland requires a Wine provider; exact target support is checked by its adapter"
            )

        from runtime.catalog import is_release_candidate, list_catalog_providers, resolve_catalog_version

        channel = _optional_str(data, "channel")
        image = _optional_str(data, "image")
        if resolve_catalog_version(provider, version, channel) is None and not is_release_candidate(
                provider, version, channel, image):
            known = set(list_catalog_providers())
            if provider not in known:
                raise ManifestError(f"unsupported runtime provider: {provider}")
            raise ManifestError(
                f"unsupported runtime version for {provider}: {version}. "
                "Add it to runtime/catalog.json before building."
            )
        
        return cls(
            provider=provider,
            version=version,
            source=_optional_str(data, "source"),
            channel=_optional_str(data, "channel"),
            digest=_optional_str(data, "digest"),
            image=_optional_str(data, "image"),
            network=network,
            wine_graphics=wine_graphics,
            foundation=foundation,
        )

    def to_dict(self) -> dict[str, Any]:
        return _drop_none({
            "provider": self.provider,
            "version": self.version,
            "source": self.source,
            "channel": self.channel,
            "digest": self.digest,
            "image": self.image,
            "network": self.network,
            "wineGraphics": self.wine_graphics,
            "foundation": self.foundation,
        })


@dataclass(frozen=True)
class BuildSpec:
    """Build-time settings kept separate from runtime settings."""
    network: str = "none"

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> BuildSpec:
        data = data or {}
        if not isinstance(data, dict):
            raise ManifestError("build must be a dict")
        _reject_unknown(data, BUILD_FIELDS, "build")
        network = _optional_str(data, "network") or "none"
        if network not in ALLOWED_RUNTIME_NETWORK_MODES:
            raise ManifestError(
                f"build.network must be one of {sorted(ALLOWED_RUNTIME_NETWORK_MODES)}, got {network!r}"
            )
        return cls(network=network)

    def to_dict(self) -> dict[str, Any]:
        return {"network": self.network}


@dataclass(frozen=True)
class LaunchSpec:
    """Launch configuration."""
    entrypoint: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    working_directory: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LaunchSpec:
        _reject_unknown(data, LAUNCH_FIELDS, "launch")
        args = data.get("args", []) or []
        env = data.get("env", {}) or {}
        if not isinstance(args, list) or not all(isinstance(x, str) for x in args):
            raise ManifestError("launch.args must be a list of strings")
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise ManifestError("launch.env must be an object with string keys and values")
        return cls(
            entrypoint=_required_str(data, "launch.entrypoint"),
            args=args,
            env=env,
            working_directory=_optional_str(data, "workingDirectory"),
        )

    def to_dict(self) -> dict[str, Any]:
        return _drop_none({
            "entrypoint": self.entrypoint,
            "args": self.args,
            "env": self.env,
            "workingDirectory": self.working_directory,
        })


@dataclass(frozen=True)
class SourceSpec:
    """Source declaration for integrity verification."""
    id: str
    type: str
    policy: str
    url: str | None = None
    source: str | None = None
    path: str | None = None
    sha256: str | None = None
    description: str | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], index: int) -> SourceSpec:
        if not isinstance(data, dict):
            raise ManifestError(f"sources[{index}] must be an object")
        _reject_unknown(data, SOURCE_FIELDS, f"sources[{index}]")
        sid = _optional_str(data, "id")
        if not sid:
            raise ManifestError(f"sources[{index}].id is required")
        source_type = _required_str(data, f"sources[{index}].type")
        if source_type not in ALLOWED_SOURCE_TYPES:
            raise ManifestError(
                f"sources[{index}].type must be one of: " + ", ".join(sorted(ALLOWED_SOURCE_TYPES))
            )
        policy = _required_str(data, f"sources[{index}].policy")
        if policy not in ALLOWED_SOURCE_POLICIES:
            raise ManifestError(
                f"sources[{index}].policy must be one of: " + ", ".join(sorted(ALLOWED_SOURCE_POLICIES))
            )
        return cls(
            id=sid,
            type=source_type,
            policy=policy,
            url=_optional_str(data, "url"),
            source=_optional_str(data, "source"),
            path=_optional_str(data, "path"),
            sha256=_optional_str(data, "sha256"),
            description=_optional_str(data, "description"),
        )

    def to_dict(self) -> dict[str, Any]:
        return _drop_none({
            "id": self.id,
            "type": self.type,
            "policy": self.policy,
            "url": self.url,
            "source": self.source,
            "path": self.path,
            "sha256": self.sha256,
            "description": self.description,
        })


def resolve_module_capabilities(modules: list[ModuleBase]) -> dict[str, dict[str, Any]]:
    """Resolve declared module capability providers or raise on conflicts."""
    resolved: dict[str, dict[str, Any]] = {}
    for index, module in enumerate(modules):
        for slot, provider in module.capabilities().items():
            claim = {
                "slot": slot,
                "provider": provider,
                "moduleType": module.type,
                "moduleIndex": index,
            }
            existing = resolved.get(slot)
            if existing and existing["provider"] != provider:
                raise ManifestError(
                    "modules cannot be used together; PowerShell capability conflict on "
                    f"slot '{slot}': {existing['moduleType']} provides "
                    f"{existing['provider']}, but {module.type} provides {provider}"
                )
            resolved[slot] = claim
    return resolved


def _validate_module_combinations(modules: list[ModuleBase]) -> None:
    """Validate module capability combinations."""
    resolve_module_capabilities(modules)


def _validate_foundation_boundary(
    runtime: RuntimeSpec,
    modules: list[ModuleBase],
    launch: LaunchSpec | None,
    compatibility: dict[str, Any],
) -> None:
    """Protect the selected foundation from recipe-level compatibility changes."""
    chocolatey_modules = [module for module in modules if module.type == "chocolatey"]
    if not chocolatey_modules:
        return
    from runtime.catalog import is_release_candidate

    historical_runtime = (runtime.provider, runtime.version) == ("wine", "11.0") or is_release_candidate(
        runtime.provider, runtime.version, runtime.channel, runtime.image)
    identities: set[tuple[object, ...]] = set()
    producer_environment = {}
    for module in chocolatey_modules:
        artifact = module._runtime_artifact()
        if artifact is None:
            continue
        target = artifact.get("runnerTarget")
        if target is not None:
            if not matches_runner_target(target, runtime.provider, runtime.channel, runtime.version, runtime.image):
                raise ManifestError("Chocolatey foundation must match the explicit runner family, version and image")
        elif not historical_runtime:
            raise ManifestError("A detached Chocolatey foundation requires Wine 11.0 or its exact candidate image")
        identities.add(profile_identity(artifact))
        producer_environment.update(artifact["environment"])
    if len(identities) > 1:
        raise ManifestError("Chocolatey modules declare conflicting foundations")
    package_sources = {getattr(module, "package_source", None) or "https://community.chocolatey.org/api/v2/"
                       for module in chocolatey_modules}
    if len(package_sources) != 1:
        raise ManifestError("Chocolatey modules must use one verified package source")
    all_packages = [package.casefold() for module in chocolatey_modules for package in module._packages()]
    if len(all_packages) != len(set(all_packages)):
        raise ManifestError("Chocolatey package names must be unique across ordered modules")
    launch_collisions = sorted(set(launch.env if launch else {}) & set(producer_environment))
    if launch_collisions:
        raise ManifestError(
            "launch.env cannot override foundation-owned environment: "
            + ", ".join(launch_collisions)
        )
    if compatibility:
        raise ManifestError("Chocolatey foundations cannot declare Cage compatibility policy")
    mutating = sorted({
        module.type for module in modules
        if module.type in {"winetricks", "script", "dll", "registry", "extract", "windows-service"}
        or (module.type == "check" and getattr(module, "command", None))
    })
    if mutating:
        raise ManifestError(
            "Chocolatey foundations cannot combine with compatibility-mutating module: "
            + ", ".join(mutating)
        )


@dataclass(frozen=True)
class Manifest:
    """Simplified Manifest for module-first architecture.
    
    This Manifest parses modules directly without expansion into intermediate fields.
    Modules are first-class build directives that generate build steps.
    """
    schema_version: str
    name: str
    version: str
    runtime: RuntimeSpec
    build: BuildSpec = field(default_factory=BuildSpec)
    modules: list[ModuleBase] = field(default_factory=list)
    sources: list[SourceSpec] = field(default_factory=list)
    launch: LaunchSpec | None = None
    compatibility: dict[str, Any] = field(default_factory=dict)
    provenance: dict[str, Any] = field(default_factory=dict)
    exports: list[dict[str, Any]] = field(default_factory=list)
    entrypoints: list[dict[str, Any]] = field(default_factory=list)
    file_associations: list[dict[str, Any]] = field(default_factory=list)
    desktop: dict[str, Any] = field(default_factory=dict)
    application_id: str | None = None
    execution: dict[str, Any] = field(default_factory=dict)
    permissions: dict[str, Any] = field(default_factory=dict)

    # Build-time binding only. Serializing always yields the complete declaration.
    icon_source: bytes | None = field(default=None, repr=False, compare=False)
    declared_runtime: RuntimeSpec | None = None
    runtime_target: dict[str, str] | None = None

    @property
    def local_icon(self):
        spec = self.desktop.get("icon")
        return spec if spec and "path" in spec and not spec["path"].startswith("C:/") else None

    def bind_local_icon(self, recipe_dir):
        """Snapshot recipe-relative bytes before planning. Only the pin is portable."""
        from core.icon_sources import external_artwork
        spec = self.local_icon
        if self.icon_source is not None or not spec:
            return self
        try:
            artwork, digest = external_artwork(spec, recipe_dir, None)
        except (OSError, ValueError) as exc:
            raise ManifestError(f"desktop.icon: {exc}") from exc
        desktop = dict(self.desktop, icon=dict(spec, sha256=digest))
        return replace(self, desktop=desktop, icon_source=artwork)

    def for_target(self, architecture=None, *, wine_version=None):
        """Bind a build or replay a seal without rewriting the authored runtime."""
        import platform
        from runtime.catalog import desktop_target, select_runtime_target

        rows = self.execution.get("runtimeTargets")
        if not rows or self.runtime_target is not None and architecture is None and wine_version is None:
            return self
        declared = self.declared_runtime or self.runtime
        try:
            row = select_runtime_target(rows, declared, platform.machine() if architecture is None else architecture,
                                        wine_version=wine_version)
        except ValueError as exc:
            raise ManifestError(str(exc)) from exc
        if self.runtime_target is not None and self.runtime_target != row:
            raise ManifestError("conflicting runtime selection")
        if self.compatibility.get("arch", "win64") != row["prefixArchitecture"]:
            raise ManifestError("conflicting prefix architecture")
        # Signed Wine alternates use the same qualified construction tools.
        # The exact runtime version is bound by the shared plan.
        selected = replace(declared, provider=row["provider"],
                           version=desktop_target()["version"] if wine_version is not None else row["version"],
                           channel=row.get("channel"))
        return replace(self, runtime=selected, declared_runtime=declared, runtime_target=row)

    def require_standard_installers(self) -> None:
        """Only the shared Flatpak compiler binds external installers to exact package calls."""
        if any(m.type == "chocolatey" and "installerOverrides" in (m.install or {}) for m in self.modules):
            raise ManifestError("install.installerOverrides requires shared Flatpak construction")

    def require_container_build(self) -> None:
        self.require_standard_installers()
        if self.schema_version == "cage.app/v1":
            from core.capabilities import require_standard_execution
            require_standard_execution(self.permissions, self.for_target())
            if "runtimeTargets" in self.execution and "oci" not in self.execution["targets"]:
                raise ManifestError("OCI target not selected by recipe")

    @classmethod
    def from_dict(cls, data: dict[str, Any], *, stored: bool = False) -> Manifest:
        """Parse a manifest from a dict.
        
        This is the new simplified parser that handles modules directly.
        """
        if not isinstance(data, dict):
            raise ManifestError("manifest must be an object")
        v1 = data.get("schemaVersion") == "cage.app/v1"
        fields = ROOT_FIELDS | {"execution"} | ({"id", "permissions"} if v1 else set())
        _reject_unknown(data, fields, "manifest")
        capabilities = None
        execution = {}
        if not v1 and "execution" in data:
            from core.capabilities import normalize_runtime_targets
            if not isinstance(data["execution"], dict) or set(data["execution"]) != {"runtimeTargets"}:
                raise ManifestError("v0 execution only accepts runtimeTargets")
            try:
                desktop = data.get("desktop")
                execution["runtimeTargets"] = normalize_runtime_targets(
                    data["execution"]["runtimeTargets"], desktop_id=desktop.get("id") if isinstance(desktop, dict) else None)
            except ValueError as exc:
                raise ManifestError(str(exc)) from exc
        if v1:
            from core.capabilities import normalize, CapabilityError
            if isinstance(data.get('runtime'), dict) and 'network' in data['runtime']:
                raise ManifestError('runtime.network is forbidden in v1; use permissions')
            try:
                capabilities = normalize(data.get('id'), data.get('execution'), data.get('permissions'),
                                         data.get('desktop', {}).get('id') if isinstance(data.get('desktop'), dict) else None)
            except CapabilityError as exc:
                raise ManifestError(str(exc)) from exc
        
        schema_version = _required_str(data, "schemaVersion")
        if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
            raise ManifestError(
                "schemaVersion must be one of: " + ", ".join(sorted(SUPPORTED_SCHEMA_VERSIONS))
            )
        name = _required_str(data, "name")
        version = _required_str(data, "version")
        
        # Parse runtime
        runtime_data = data.get("runtime", {})
        if not isinstance(runtime_data, dict):
            raise ManifestError("runtime must be a dict")
        if v1:
            runtime_data = {**runtime_data, 'network': 'host' if any(r['kind'] == 'network' for r in capabilities['permissions']['requests']) else 'none'}
        runtime = RuntimeSpec.from_dict(runtime_data)
        build = BuildSpec.from_dict(data.get("build"))
        
        # Parse modules (first-class, no expansion)
        modules_data = data.get("modules", []) or []
        if not isinstance(modules_data, list):
            raise ManifestError("modules must be a list")
        try:
            modules = [parse_module(m, i, stored=stored) for i, m in enumerate(modules_data)]
        except ModuleError as exc:
            raise ManifestError(str(exc)) from exc
        _validate_module_combinations(modules)
        
        # Parse sources
        sources_data = data.get("sources", []) or []
        if not isinstance(sources_data, list):
            raise ManifestError("sources must be a list")
        sources = [SourceSpec.from_dict(s, i) for i, s in enumerate(sources_data)]
        source_ids = [source.id for source in sources]
        duplicate_source_ids = sorted({sid for sid in source_ids if source_ids.count(sid) > 1})
        if duplicate_source_ids:
            raise ManifestError("duplicate source id(s): " + ", ".join(duplicate_source_ids))
        
        # Parse launch
        launch_data = data.get("launch")
        if launch_data is not None and not isinstance(launch_data, dict):
            raise ManifestError("launch must be a dict")
        launch = LaunchSpec.from_dict(launch_data) if launch_data is not None else None
        
        raw_compatibility = data.get("compatibility", {}) or {}
        if not isinstance(raw_compatibility, dict):
            raise ManifestError("compatibility must be a dict")
        try:
            compatibility = normalize_compatibility_policy(raw_compatibility)
        except CompatibilityPolicyError as exc:
            raise ManifestError(str(exc)) from exc
        if not stored:
            if compatibility.get("dllPolicy") and (
                "WINEDLLOVERRIDES" in compatibility.get("env", {})
                or (launch is not None and "WINEDLLOVERRIDES" in launch.env)
            ):
                raise ManifestError("compatibility.dllPolicy cannot be combined with a raw WINEDLLOVERRIDES")
        if runtime.foundation == "mono-chocolatey":
            chocolatey = [module for module in modules if module.type == "chocolatey"]
            if not chocolatey:
                raise ManifestError("runtime.foundation: mono-chocolatey requires a Chocolatey module")
            if any((module.install or {}).get("runtimeArtifact") is not None for module in chocolatey):
                raise ManifestError("runtime.foundation cannot replace an explicit runtimeArtifact")
        
        # Parse provenance
        provenance = data.get("provenance", {}) or {}
        if not isinstance(provenance, dict):
            raise ManifestError("provenance must be a dict")
        
        # Parse exports
        exports = data.get("exports", []) or []
        if not isinstance(exports, list):
            raise ManifestError("exports must be a list")
        
        # Validate suite metadata before serializing it into artifacts.
        entrypoints = data.get("entrypoints", []) or []
        if not isinstance(entrypoints, list) or not all(isinstance(x, dict) for x in entrypoints):
            raise ManifestError("entrypoints must be a list of objects")
        ids: set[str] = set()
        for index, entrypoint in enumerate(entrypoints):
            _reject_unknown(entrypoint, ENTRYPOINT_FIELDS, f"entrypoints[{index}]")
            for key in ("id", "name", "executable"):
                _required_str(entrypoint, f"entrypoints[{index}].{key}")
            args = entrypoint.get("args", [])
            env = entrypoint.get("env", {})
            if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
                raise ManifestError(f"entrypoints[{index}].args must be a list of strings")
            if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
                raise ManifestError(f"entrypoints[{index}].env must be an object with string keys and values")
            if not stored and compatibility.get("dllPolicy") and "WINEDLLOVERRIDES" in env:
                raise ManifestError("compatibility.dllPolicy cannot be combined with a raw WINEDLLOVERRIDES")
            _optional_str(entrypoint, "workingDirectory")
            if entrypoint["id"] in ids:
                raise ManifestError(f"entrypoints[{index}].id is duplicated: {entrypoint['id']}")
            ids.add(entrypoint["id"])
        
        from ..modules.direct3d import configure
        try:
            configure(modules, compatibility, runtime.provider, launch, entrypoints)
        except CompatibilityPolicyError as exc:
            raise ManifestError(str(exc)) from exc
        _validate_foundation_boundary(runtime, modules, launch, compatibility)

        # Parse file associations
        file_associations = data.get("fileAssociations", []) or []
        if not isinstance(file_associations, list) or not all(isinstance(x, dict) for x in file_associations):
            raise ManifestError("fileAssociations must be a list of objects")
        if file_associations and not ids:
            raise ManifestError("fileAssociations require entrypoints")
        for index, association in enumerate(file_associations):
            _reject_unknown(association, FILE_ASSOCIATION_FIELDS, f"fileAssociations[{index}]")
            ref = _required_str(association, f"fileAssociations[{index}].entrypoint")
            if ref not in ids:
                raise ManifestError(f"fileAssociations[{index}].entrypoint references unknown entrypoint: {ref}")
            extensions = association.get("extensions", [])
            mime = association.get("mime", [])
            if not isinstance(extensions, list) or not all(isinstance(x, str) and x.startswith(".") for x in extensions):
                raise ManifestError(f"fileAssociations[{index}].extensions must be a list of extensions like .docx")
            if not isinstance(mime, list) or not all(isinstance(x, str) and x for x in mime):
                raise ManifestError(f"fileAssociations[{index}].mime must be a list of MIME strings")
        
        return cls(
            schema_version=schema_version,
            name=name,
            version=version,
            runtime=runtime,
            build=build,
            modules=modules,
            sources=sources,
            launch=launch,
            compatibility=compatibility,
            provenance=provenance,
            exports=exports,
            entrypoints=entrypoints,
            file_associations=file_associations,
            desktop=normalize_desktop(data.get("desktop")),
            application_id=capabilities['id'] if capabilities else None,
            execution=capabilities['execution'] if capabilities else execution,
            permissions=capabilities['permissions'] if capabilities else {},
        )

    def to_dict(self) -> dict[str, Any]:
        """Convert manifest to dict."""
        result = {
            "schemaVersion": self.schema_version,
            "name": self.name,
            "version": self.version,
            "runtime": (self.declared_runtime or self.runtime).to_dict(),
        }
        if self.schema_version == 'cage.app/v1':
            result['runtime'].pop('network', None)
            result.update(id=self.application_id, execution=self.execution, permissions=self.permissions)
        elif self.execution:
            result['execution'] = self.execution
        if self.build.network != "none":
            result["build"] = self.build.to_dict()
        
        if self.modules:
            result["modules"] = [m.to_dict() for m in self.modules]
        
        if self.sources:
            result["sources"] = [s.to_dict() for s in self.sources]
        
        if self.launch:
            result["launch"] = self.launch.to_dict()
        
        if self.compatibility:
            result["compatibility"] = self.compatibility
        
        if self.provenance:
            result["provenance"] = self.provenance
        
        if self.exports:
            result["exports"] = self.exports
        
        if self.entrypoints:
            result["entrypoints"] = self.entrypoints
        
        if self.file_associations:
            result["fileAssociations"] = self.file_associations
        if self.desktop:
            result["desktop"] = self.desktop
        
        
        return result


__all__ = ["Manifest", "RuntimeSpec", "BuildSpec", "LaunchSpec", "SourceSpec", "resolve_module_capabilities"]
