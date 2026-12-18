"""Resolve runtime bindings from the catalog and exact candidates."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from core.chocolatey.assets.runtime_artifact import matches_runner_target, profile_identity

from core.manifest import ManifestError, RuntimeSpec
from runtime.catalog import (
    is_release_candidate,
    list_catalog_providers,
    resolve_catalog_version,
)


@dataclass(frozen=True)
class RuntimeBinding:
    provider: str
    version: str
    launcher: str
    requested_version: str | None = None
    resolved_version: str | None = None
    family: str | None = None
    runner: str | None = None
    runner_version: str | None = None
    package_version: str | None = None
    launcher_version: str | None = None
    source: str | None = None
    channel: str | None = None
    digest: str | None = None
    notes: str | None = None
    oci_image: str | None = None
    local_oci_image: str | None = None
    runtime_usable: bool | None = None
    environment: dict[str, str] | None = None
    architecture: str | None = None
    session_contract: str | None = None
    execution_target: dict[str, Any] | None = None

    def to_dict(self):
        d = {k: v for k, v in {
            "provider": self.provider,
            "version": self.version,
            "requestedVersion": self.requested_version,
            "resolvedVersion": self.resolved_version,
            "family": self.family,
            "runner": self.runner,
            "runnerVersion": self.runner_version,
            "packageVersion": self.package_version,
            "launcher": self.launcher,
            "launcherVersion": self.launcher_version,
            "source": self.source,
            "channel": self.channel,
            "digest": self.digest,
            "notes": self.notes,
            "ociImage": self.oci_image,
            "localOciImage": self.local_oci_image,
            "runtimeUsable": self.runtime_usable,
            "environment": self.environment,
            "architecture": self.architecture,
            "sessionContract": self.session_contract,
            "executionTarget": self.execution_target,
        }.items() if v is not None}
        return d


def resolve_oci_image(provider: str, version: str,
                      channel: str | None = None,
                      *, published: bool = True) -> str | None:
    """Resolve provider/version to an OCI image ref from the catalog.

    By default this returns the published GHCR ref, because that is what a
    normal Cage build should pull after CI publishes the runtime catalog.
    Pass ``published=False`` for the local developer tag.
    """
    entry = resolve_catalog_version(provider, version, channel)
    if entry is None:
        return None
    return entry.published_ref if published else entry.local_ref

def resolve_local_oci_image(provider: str, version: str,
                            channel: str | None = None) -> str | None:
    return resolve_oci_image(provider, version, channel, published=False)

def resolve_runtime(spec: RuntimeSpec) -> RuntimeBinding:
    if spec.provider == "wine-macos":
        from runtime.macos import runtime_target
        target = runtime_target()
        if spec.version != target["version"] or any((spec.image, spec.digest, spec.source, spec.channel)):
            raise ManifestError("native macOS requires its exact pinned runtime without overrides")
        return RuntimeBinding(provider=spec.provider, version=spec.version, launcher="wine",
                              architecture="arm64", runtime_usable=True,
                              session_contract="cage.macos-wine/v0", execution_target=target)
    if is_release_candidate(spec.provider, spec.version, spec.channel, spec.image):
        family = "wine-development" if spec.channel == "development" else spec.channel
        return RuntimeBinding(provider=spec.provider, version=spec.version, launcher="wine",
                              requested_version=spec.version, resolved_version=spec.version,
                              family=family, channel=spec.channel, source=spec.source,
                              digest=spec.digest, oci_image=spec.image, runtime_usable=True)

    entry = resolve_catalog_version(spec.provider, spec.version, spec.channel)
    if entry is None:
        known = set(list_catalog_providers())
        if spec.provider not in known:
            raise ManifestError(f"unsupported runtime provider: {spec.provider}")
        raise ManifestError(
            f"unsupported runtime version for {spec.provider}: {spec.version}. "
            "Add it to runtime/catalog.json before building."
        )

    from runtime.arm64ec import runtime_target
    return RuntimeBinding(
        provider=spec.provider,
        version=entry.version,
        requested_version=entry.requested_version,
        resolved_version=entry.resolved_version,
        family=entry.family,
        runner=entry.runner,
        runner_version=entry.runner_version,
        package_version=entry.package_version,
        launcher=entry.launcher,
        launcher_version=entry.launcher_version,
        source=spec.source,
        channel=entry.channel or spec.channel,
        digest=spec.digest,
        notes=entry.notes,
        oci_image=spec.image or entry.published_ref,
        local_oci_image=entry.local_ref,
        runtime_usable=entry.runtime_usable,
        architecture=entry.architecture,
        session_contract=entry.session_contract,
        execution_target=runtime_target() if spec.provider == "wine-arm64ec" else None,
    )


def required_foundation_artifact(manifest) -> dict[str, Any] | None:
    """Return the explicitly bound Chocolatey foundation profile."""
    artifacts: list[dict[str, Any]] = []
    identities: set[tuple[object, ...]] = set()
    for module in manifest.modules:
        if getattr(module, "type", None) != "chocolatey":
            continue
        artifact = module._runtime_artifact()
        if isinstance(artifact, dict):
            normalized = dict(artifact)
            artifacts.append(normalized)
            identities.add(profile_identity(normalized))
    if len(identities) > 1:
        raise ManifestError("Chocolatey modules declare conflicting foundations")
    return artifacts[0] if artifacts else None


def required_foundation_image(manifest) -> str | None:
    """Return the exact Wine image bound by the foundation."""
    artifact = required_foundation_artifact(manifest)
    return artifact["wineImage"] if artifact is not None else None


def resolve_manifest_runtime(manifest) -> RuntimeBinding:
    """Resolve a manifest runtime, honoring its exact foundation image."""
    binding = resolve_runtime(manifest.runtime)
    artifact = required_foundation_artifact(manifest)
    if artifact is None:
        return binding
    if binding.provider == "wine-macos":
        raise ManifestError("Chocolatey foundations are unsupported for native macOS")
    if binding.architecture == "aarch64":
        raise ManifestError("Chocolatey foundations are not qualified for ARM64EC; use the bound x86_64 Wine runtime")
    image = artifact["wineImage"]
    versions = artifact["wineVersions"]
    target = artifact.get("runnerTarget")
    if target is not None:
        if not matches_runner_target(target, binding.provider, binding.channel, binding.version, manifest.runtime.image):
            raise ManifestError("Chocolatey foundation must match the explicit runner family, version and image")
    elif binding.family in {"wine-development", "soda", "soda-experimental"} or versions != ["wine-11.0"]:
        if (binding.family != "wine-development" or image != binding.oci_image
                or versions != [f"wine-{binding.version}"]):
            raise ManifestError("Historical foundation must match the explicit runtime image and Wine version")
    return replace(
        binding,
        oci_image=image,
        local_oci_image=None,
        digest=image.rsplit("@sha256:", 1)[1],
        environment=dict(artifact["environment"]),
    )



def list_providers() -> list[str]:
    return list_catalog_providers()


def resolve_image(provider: str, version: str) -> str | None:
    return resolve_oci_image(provider, version)
