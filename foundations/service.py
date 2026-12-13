"""Select a Cage construction definition and pin its sealed consumer profile."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess

from core.chocolatey.assets.runtime_artifact import matches_runner_target
from core.manifest import ManifestError
from runtime.providers import resolve_runtime
from foundations import cache, identity, producer
from foundations.framework import identity as framework_identity, producer as framework_producer


def select(manifest, *, force: bool = False, mono: bool = False,
           runtime_image: str | None = None, default_mono: bool = True) -> dict | None:
    declared_mono = manifest.runtime.foundation == "mono-chocolatey"
    mono = mono or declared_mono
    if force and mono:
        raise ManifestError("local Framework and Mono foundation requests cannot be combined")
    modules = [module for module in manifest.modules if module.type == "chocolatey"]
    if not modules:
        if force or mono:
            raise ManifestError("local foundation selection requires a Chocolatey module")
        return None
    pinned = [module for module in modules if module._runtime_artifact() is not None]
    if pinned:
        if force or mono:
            raise ManifestError("local foundation selection cannot replace an explicit runtimeArtifact")
        if len(pinned) != len(modules):
            raise ManifestError("pin the same runtimeArtifact on every Chocolatey module, or omit every pin for local construction")
        return None
    runtime = manifest.runtime
    if declared_mono and not (runtime.image or runtime.digest):
        raise ManifestError("an OCI mono-chocolatey recipe requires an exact runtime image or digest; "
                            "for native planning use cage build --target flatpak or appimage --dry-run")
    binding = resolve_runtime(runtime)
    if not force and not mono and (runtime.provider, binding.version) == ("wine", "11.0"):
        from foundations.mono.producer import plan
        from foundations.runner_contracts import STABLE_MONO_IMAGE, promoted_definitions

        # An implicit Stable build has one reviewed pin.
        if (not default_mono or binding.channel != "stable" or runtime.runner or runtime.source
                or runtime_image not in (None, STABLE_MONO_IMAGE)
                or runtime.image not in (None, STABLE_MONO_IMAGE)
                or (runtime.digest and runtime.digest.removeprefix("sha256:") != STABLE_MONO_IMAGE.split("@sha256:")[1])):
            raise ManifestError("Chocolatey requires the reviewed Stable carrier, an explicit local foundation, "
                                "or an exact runtimeArtifact on every Chocolatey module")
        stable = next(row for row in promoted_definitions() if row["target"]["image"] == STABLE_MONO_IMAGE)
        return plan(stable)
    if not (force or mono):
        raise ManifestError("Chocolatey requires an explicit local foundation or an exact runtimeArtifact "
                            "outside the reviewed Stable default")
    definitions = identity.definitions()
    if mono and (runtime.image or runtime.digest):
        from foundations.runner_contracts import promoted_definitions
        definitions += [row for row in promoted_definitions()
                        if row["target"]["family"] != "soda-experimental"
                        or binding.channel == "soda-experimental"]
    for definition in definitions:
        target = definition["target"]
        # Catalog aliases may select a reviewed construction pin, but an
        # explicit manifest or digest is never substituted.
        image = runtime.image or target["image"]
        if runtime.digest and runtime.digest.removeprefix("sha256:") != target["image"].split("@sha256:")[1]:
            continue
        if matches_runner_target(target, binding.provider, binding.channel, binding.version, image):
            if mono:
                from foundations.mono.producer import plan
                return plan(definition)
            return framework_identity.plan(definition)
    raise ManifestError(f"No local foundation construction matches {binding.provider} {binding.version} ({binding.oci_image})")


def bind(manifest, plan: dict, *, root: Path | None, authorization: Path | None, inputs: Path | None,
         offline: bool, timeout: int) -> tuple:
    from core.chocolatey.assets.runtime_artifact import FRAMEWORK_IMPLEMENTATION, OPEN_MONO_IMPLEMENTATION
    from core.manifest.manifest import _validate_foundation_boundary

    try:
        if plan["implementation"] == OPEN_MONO_IMPLEMENTATION:
            from foundations.mono import producer as mono_producer

            contract = mono_producer.record("contract.json")
            build = lambda stage: mono_producer.build(stage, plan, inputs=inputs,
                                                     offline=offline, timeout=timeout)
        elif plan["implementation"] == FRAMEWORK_IMPLEMENTATION:
            framework_producer.require_authorization(authorization, plan)
            contract = None
            build = lambda stage: framework_producer.build(stage, plan, authorization=authorization, inputs=inputs,
                                                 offline=offline, timeout=timeout)
        else:
            raise ValueError("unsupported foundation construction; use the original Cage revision to verify it")
        profile, metrics = cache.ensure(
            plan, cache.root_path(root), recover=producer.recover, build=build, contract=contract,
            lock_timeout=timeout if plan["implementation"] == OPEN_MONO_IMPLEMENTATION else 0,
        )
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as error:
        raise ManifestError(f"Local foundation {plan['constructionSha256']}: {error}") from error
    runtime = replace(manifest.runtime, image=plan["target"]["image"], version=plan["target"]["version"],
                      foundation=None)
    modules = [
        replace(module, install={**(module.install or {}), "runtimeArtifact": profile})
        if module.type == "chocolatey" else module for module in manifest.modules
    ]
    pinned = replace(manifest, runtime=runtime, modules=modules)
    _validate_foundation_boundary(pinned.runtime, pinned.modules, pinned.launch, pinned.compatibility)
    return pinned, metrics
