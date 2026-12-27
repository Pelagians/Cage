"""Install Chocolatey packages using a verified foundation."""
from __future__ import annotations

from dataclasses import dataclass
import base64
import json
import re
import shlex
from typing import Any
from urllib.parse import urlparse

from core.chocolatey import asset_sha256, load_asset, load_asset_bytes, render_asset
from core.chocolatey.assets.runtime_artifact import (
    FOUNDATION_FAMILIES, HOSTNAME_RE, OPEN_MONO_IMPLEMENTATION, UNSAFE_SOURCE_RE, validate_profile,
)
from runtime.catalog import published_repository

from .base import ModuleBase, ModuleError
from ..build_step import BuildStep

_PACKAGE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+\-]*$")
FOUNDATION_PROVIDER = "cage.framework-foundation"
DEFAULT_CHOCOLATEY_PACKAGE_SOURCE = "https://community.chocolatey.org/api/v2/"

_READINESS_STEPS = (
    ("verify-chocolatey.sh", "Diagnose Chocolatey readiness", 600, "diagnostic", "metadata/chocolatey-diagnostic.json"),
    ("feature-policy.sh", "Verify Chocolatey external-host policy", 360, "featurePolicyEvidence", "metadata/chocolatey-feature-policy.json"),
    ("smoke-lifecycle.sh", "Prove Chocolatey local package lifecycle", 1800, "smokeEvidence", "metadata/chocolatey-smoke.json"),
)


def _foundation_provider(runtime: dict[str, Any] | None) -> str | None:
    if runtime is None:
        return None
    # The validated profile binds the source-XDT Mono implementation by its
    # Chocolatey inventory and shim provider, just like the evidence verifier.
    return OPEN_MONO_IMPLEMENTATION if "chocolateyFiles" in runtime else FOUNDATION_PROVIDER


def _record_command(runtime: dict[str, Any] | None, asset_hashes: dict[str, str]) -> str:
    payload = {
        "schemaVersion": "cage.chocolatey-runtime/v1",
        "runtime": runtime,
        "runtimeAvailable": runtime is not None,
        "assets": asset_hashes,
        "prefixFoundation": _foundation_provider(runtime),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return (
        "mkdir -p \"${CAGE_BUNDLE_MOUNT:-/opt/cage}/metadata\" && "
        "python3 -c 'import json,sys; from pathlib import Path; "
        "p=Path(sys.argv[1]); p.write_text(json.dumps(json.loads(sys.argv[2]), indent=2, sort_keys=True) + \"\\n\", encoding=\"utf-8\")' "
        '"${CAGE_BUNDLE_MOUNT:-/opt/cage}/metadata/chocolatey-runtime-profile.json" '
        + shlex.quote(encoded)
    )


@dataclass
class ChocolateyModule(ModuleBase):
    """Install packages into a separately selected foundation."""

    type: str = "chocolatey"
    install: dict[str, Any] | None = None
    packages: list[str | dict[str, str]] | None = None
    package_source: str | None = None
    # Compiler inputs on a private copy only. Neither is a recipe field.
    _native_files: dict[str, str] | None = None
    _installer_urls: dict[str, dict[str, str]] | None = None

    def validate(self):
        requests = self.package_requests()
        runtime = self._runtime_artifact()
        source = self.package_source or DEFAULT_CHOCOLATEY_PACKAGE_SOURCE
        if UNSAFE_SOURCE_RE.search(source):
            raise ModuleError("chocolatey packageSource contains unsafe characters")
        parsed = urlparse(source)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or HOSTNAME_RE.fullmatch(parsed.hostname) is None
            or parsed.username
            or parsed.password
        ):
            raise ModuleError("chocolatey packageSource must be a plain HTTPS URL")
        return requests, runtime, source

    def capabilities(self) -> dict[str, str]:
        return {
            "package-manager": "chocolatey",
            "prefix-foundation": "cage-foundation",
        }

    def _packages(self) -> list[str]:
        return [package for package, _, _ in self.package_requests()]

    def package_requests(self) -> list[tuple[str, str | None, str | None]]:
        packages = self.packages if self.packages is not None else (self.install or {}).get("packages")
        if not isinstance(packages, list):
            raise ModuleError("chocolatey module 'install.packages' must be a list")
        requests = []
        for entry in packages:
            version = checksum = None
            if isinstance(entry, dict):
                if set(entry) not in ({"id", "version"}, {"id", "version", "sha512"}):
                    raise ModuleError("a versioned Chocolatey package requires id and version, with optional sha512")
                package, version, checksum = entry["id"], entry["version"], entry.get("sha512")
                if not isinstance(version, str) or not re.fullmatch(
                    r"(?:0|[1-9]\d*)(?:\.(?:0|[1-9]\d*)){2,3}(?:-[0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*)?", version, re.ASCII
                ) or len(version) > 128:
                    raise ModuleError("Chocolatey version must be an exact normalized NuGet version")
                if "sha512" in entry and (not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{128}", checksum)):
                    raise ModuleError("Chocolatey sha512 must be a complete lowercase digest")
            else:
                package = entry
            if not isinstance(package, str) or not _PACKAGE_RE.fullmatch(package):
                raise ModuleError(
                    "chocolatey install.packages names must begin with a letter or number and use "
                    f"letters, numbers, dots, underscores, plus, or dashes only: {package!r}"
                )
            requests.append((package, version, checksum))
        normalized_packages = [package.casefold() for package, _, _ in requests]
        if len(normalized_packages) != len(set(normalized_packages)):
            raise ModuleError("chocolatey module 'install.packages' must not contain duplicates")
        return requests

    def _runtime_artifact(self) -> dict[str, Any] | None:
        runtime = (self.install or {}).get("runtimeArtifact")
        if runtime is None:
            return None
        try:
            validate_profile(runtime)
        except ValueError as exc:
            raise ModuleError(str(exc)) from exc
        return {**{key: value for key, value in runtime.items() if value is not None},
                "wineVersions": list(runtime["wineVersions"]),
                "environment": dict(runtime["environment"])}

    def foundation_steps(self) -> list[BuildStep]:
        """Verify and seed the producer runtime once, before application modules."""
        _, runtime, _ = self.validate()
        asset_names = (
            "build-session.py",
            "windows-environment.py",
            "fetch-verified.sh",
            "failure-diagnostics.sh",
            "seed-foundation.sh",
            "runtime_artifact.py",
            "verify-chocolatey.sh",
            "feature-policy.sh",
            "smoke-lifecycle.sh",
            "install-package.sh",
            "package-evidence.py",
            "cage-chocolatey-smoke.0.1.0.nupkg",
        )
        asset_hashes = {name: asset_sha256(name) for name in asset_names}
        common_metadata: dict[str, Any] = {
            "runtimeId": runtime["id"] if runtime else None,
            "runtimeProvider": _foundation_provider(runtime),
            "runtimeAvailable": runtime is not None,
        }
        steps: list[BuildStep] = [BuildStep(
            commands=[_record_command(runtime, asset_hashes)],
            description="Record Chocolatey foundation profile",
            kind="metadata",
            metadata={**common_metadata, "output": "metadata/chocolatey-runtime-profile.json"},
        )]

        if runtime is None:
            seed_script = (
                "echo '[cage] ERROR: no Chocolatey foundation is bound; use cage build to select one' >&2\n"
                "exit 65"
            )
            steps.append(BuildStep(
                commands=[seed_script],
                description="Require a bound Chocolatey foundation",
                kind="prefix-seed",
                metadata={**common_metadata, "status": "unbound"},
            ))
        else:
            profile_json = json.dumps(runtime, sort_keys=True, separators=(",", ":")).encode("utf-8")
            repositories = {family: published_repository(family) for family in FOUNDATION_FAMILIES}
            helper = load_asset_bytes("runtime_artifact.py").replace(
                b"PUBLISHED_REPOSITORIES = None",
                f"PUBLISHED_REPOSITORIES = {repositories!r}".encode("utf-8"),
            )
            values = {
                "CAGE_FOUNDATION_PROFILE_BASE64": base64.b64encode(profile_json).decode("ascii"),
                "CAGE_FOUNDATION_PROFILE_KEY": runtime["manifestSha256"],
                "CAGE_FOUNDATION_HELPER_BASE64": base64.b64encode(helper).decode("ascii"),
            }
            common_metadata.update({
                "runtimeManifestSha256": runtime["manifestSha256"],
                "wineImage": runtime["wineImage"],
                "wineVersions": runtime["wineVersions"],
            })
            fetch_helper = load_asset("fetch-verified.sh").rstrip()
            steps.append(BuildStep(
                commands=[fetch_helper + "\n\n" + render_asset("seed-foundation.sh", values)],
                description="Seed Chocolatey foundation",
                kind="prefix-seed",
                timeout=1800,
                metadata={
                    **common_metadata,
                    "scriptAsset": "core/chocolatey/assets/seed-foundation.sh",
                    "scriptSha256": asset_hashes["seed-foundation.sh"],
                    "runtimeEvidence": "metadata/foundation-evidence.json",
                    "runtimeManifest": "metadata/foundation-manifest.json",
                },
            ))
        return steps + self.readiness_steps(runtime, common_metadata, asset_hashes)

    def readiness_steps(self, runtime=None, metadata=None, asset_hashes=None) -> list[BuildStep]:
        """Run the same checks after OCI seeding or native prefix adoption."""
        values = {
            "CHOCOLATEY_IDENTITY_CHECK": _identity_check(runtime, self._native_files),
            "SMOKE_NUPKG_BASE64": base64.b64encode(
                load_asset_bytes("cage-chocolatey-smoke.0.1.0.nupkg")
            ).decode("ascii"),
            "SMOKE_NUPKG_SHA256": asset_sha256("cage-chocolatey-smoke.0.1.0.nupkg"),
        }
        steps = []
        failure_helper = load_asset("failure-diagnostics.sh").rstrip()
        for asset_name, description, timeout, evidence_key, evidence_path in _READINESS_STEPS:
            steps.append(BuildStep(
                commands=[failure_helper + "\n\n" + render_asset(asset_name, values)],
                description=description,
                kind="wine-run",
                timeout=timeout,
                metadata={**(metadata or {}), "scriptAsset": f"core/chocolatey/assets/{asset_name}",
                          "scriptSha256": asset_hashes[asset_name] if asset_hashes else asset_sha256(asset_name),
                          evidence_key: evidence_path},
            ))
        return steps

    def build(self) -> list[BuildStep]:
        """Only install packages at this module's declared position."""
        requests, runtime, source = self.validate()
        packages = [package for package, _, _ in requests]
        if not packages:
            return []
        exact = any(version is not None for _, version, _ in requests)

        def install(package, version):
            urls = (self._installer_urls or {}).get(package, {})
            settings = " ".join(f"{key}={shlex.quote(path)}" for key, path in urls.items())
            command = f"  install_packages {shlex.quote(package)}"
            if version:
                command += f" --version {shlex.quote(version)}"
            return ("  " + settings if settings else "") + command + " || { install_rc=$?; break; }"

        values = {
            "CHOCOLATEY_IDENTITY_CHECK": _identity_check(runtime, self._native_files),
            "PACKAGE_ARGS": " ".join(shlex.quote(package) for package in packages),
            "PACKAGE_SOURCE": source,
            "SOURCE_ARG": " -s '" + source + "'",
            "EXACT_INSTALL_COMMANDS": "\n".join(install(p, v) for p, v, _ in requests) if exact else "",
            "EXACT_INSTALL": "true" if exact else "false",
            "EXACT_VERSIONS_JSON": json.dumps({package: version for package, version, _ in requests if version},
                                              separators=(",", ":")),
            "REQUESTED_PACKAGES_JSON": json.dumps(packages, separators=(",", ":")),
            "PACKAGE_EVIDENCE_HELPER_BASE64": base64.b64encode(load_asset_bytes("package-evidence.py")).decode("ascii"),
        }
        return [BuildStep(
            commands=[render_asset("install-package.sh", values)],
            description=f"Install Chocolatey packages: {' '.join(packages)}",
            kind="wine-run",
            timeout=1800,
            metadata={
                "runtimeId": runtime["id"] if runtime else None,
                "runtimeProvider": _foundation_provider(runtime),
                "runtimeAvailable": runtime is not None,
                "scriptAsset": "core/chocolatey/assets/install-package.sh",
                "scriptSha256": asset_sha256("install-package.sh"),
                "packageEvidence": "metadata/chocolatey-package-evidence.json",
                "requestedPackages": packages,
                **({"runtimeManifestSha256": runtime["manifestSha256"], "wineImage": runtime["wineImage"],
                    "wineVersions": runtime["wineVersions"]} if runtime else {}),
            },
        )]

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {"type": self.type}
        if self.install is not None or self.packages is not None:
            install = dict(self.install or {})
            runtime = self._runtime_artifact()
            if runtime is not None:
                install["runtimeArtifact"] = runtime
            result["install"] = install
        if self.packages is not None:
            result["packages"] = self.packages
        if self.package_source is not None:
            result["packageSource"] = self.package_source
        return result


def _identity_check(runtime: dict[str, Any] | None, files: dict[str, str] | None = None) -> str:
    files = files or (runtime or {}).get("chocolateyFiles")
    if not files:
        return "unofficial=()"
    checksum_file = "".join(
        f'{digest}  {name}\n' for name, digest in sorted(files.items())
    )
    return (
        '(cd "$(dirname "${CAGE_CHOCOLATEY_PREFIX_PATH:?}")" && '
        f"printf %s {shlex.quote(checksum_file)} | sha256sum --strict --status -c -) || exit 66\n"
        "unofficial=(--allow-unofficial-build)"
    )


__all__ = [
    "ChocolateyModule",
    "FOUNDATION_PROVIDER",
]
