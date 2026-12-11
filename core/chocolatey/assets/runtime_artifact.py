"""Verify and safely extract a CFW prepared-runtime artifact.

This file is embedded into Cage's generated build script so the consumer uses
one executable verification path in tests and inside the runtime container.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from typing import Any
from urllib.parse import urlparse


SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
REVISION_RE = re.compile(r"^[0-9a-f]{40}$")
IMAGE_RE = re.compile(r"^ghcr\.io/pelagians/cage-wine@sha256:[0-9a-f]{64}$")
STAGING_IMAGE_RE = re.compile(r"^ghcr\.io/pelagians/cage-wine-staging@sha256:[0-9a-f]{64}$")
RUNTIME_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
UNSAFE_SOURCE_RE = re.compile(r"[\x00-\x1f\x7f$`';&|<>]")
HOSTNAME_RE = re.compile(
    r"^(?=.{1,253}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(?:\.(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?))*$"
)
PROFILE_FIELDS = {"id", "url", "evidenceUrl", "manifestUrl", "manifestSha256",
                  "wineImage", "wineVersions", "environment", "sessionContract",
                  "runnerTarget", "runnerBindingSha256", "constructionSha256", "chocolateyFiles", "shimProvider"}
MONO_CONTRACT = "cage.mono-chocolatey-contract/v1"
MONO_IMPLEMENTATION = "cage.mono-chocolatey/v1"
OPEN_MONO_CONTRACT = "cage.mono-chocolatey-scoop/v1"
OPEN_MONO_IMPLEMENTATION = "cage.mono-chocolatey-scoop/v1"
OPEN_SHIM_PROVIDER = "cage.scoop-shim/v1"
MONO_CHOCOLATEY_FILES = {"choco.exe", "chocolatey.dll", "tools/shimgen.exe"}
XDT_ASSEMBLY_FILES = {"Microsoft.Web.XmlTransform.dll", "Chocolatey.NuGet.PackageManagement.dll", "chocolatey.dll"}
MONO_PROOFS = {"wineIdentity", "wineMono", "pwsh", "synchroX86", "synchroX64", "featurePolicy",
               "chocolateyLifecycle", "shimgen", "noNativeFramework"}
REQUIRED_INTERFACE = "chocolatey"
RUNNER_PROOFS = {"wineIdentity", "installer", "prePwshPolicy", "pathConversions", "pwsh",
                 "preparedFinalizer", "featurePolicy", "chocolatey", "synchroX64", "synchroX86",
                 "chocolateyLifecycle"}
MAX_MEMBERS = 250_000
MAX_UNCOMPRESSED_BYTES = 32 * 1024 * 1024 * 1024


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise ValueError(message)


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    _require(isinstance(value, dict), f"JSON root must be an object: {path}")
    return value


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_source(field: str, value: str) -> None:
    _require(UNSAFE_SOURCE_RE.search(value) is None, f"chocolatey runtimeArtifact.{field} contains unsafe characters")
    parsed = urlparse(value)
    if parsed.scheme == "https":
        _require(bool(parsed.hostname) and HOSTNAME_RE.fullmatch(parsed.hostname) is not None
                 and parsed.username is None and parsed.password is None,
                 f"chocolatey runtimeArtifact.{field} must be a plain HTTPS URL")
        return
    if parsed.scheme == "file":
        _require(parsed.netloc in ("", "localhost") and parsed.path.startswith("/"),
                 f"chocolatey runtimeArtifact.{field} must use an absolute file URL")
        return
    _require(value.startswith("/"),
             f"chocolatey runtimeArtifact.{field} must use https://, file://, or an absolute path")


def validate_profile(profile: dict[str, Any]) -> None:
    _require(isinstance(profile, dict), "chocolatey install.runtimeArtifact must be an object")
    unknown = sorted(set(profile) - PROFILE_FIELDS)
    if unknown:
        raise ValueError(f"unknown Chocolatey runtimeArtifact field: {unknown[0]}")
    for field in ("id", "url", "evidenceUrl", "manifestUrl", "manifestSha256", "wineImage"):
        value = profile.get(field)
        _require(isinstance(value, str) and bool(value),
                 f"chocolatey runtimeArtifact.{field} must be a non-empty string")
    _require(RUNTIME_ID_RE.fullmatch(profile["id"]) is not None,
             "chocolatey runtimeArtifact.id must be a safe cache identifier")
    _require(SHA256_RE.fullmatch(profile["manifestSha256"]) is not None,
             "chocolatey runtimeArtifact.manifestSha256 must be a complete lowercase sha256")
    target = profile.get("runnerTarget")
    runner_bound = "runnerTarget" in profile or "runnerBindingSha256" in profile
    if runner_bound:
        validate_runner_target(profile, target)
    else:
        _require(IMAGE_RE.fullmatch(profile["wineImage"]) is not None,
                 "chocolatey runtimeArtifact.wineImage must be a digest-pinned ghcr.io/pelagians/cage-wine image")
    if "constructionSha256" in profile:
        key = profile["constructionSha256"]
        _require(runner_bound and isinstance(key, str) and SHA256_RE.fullmatch(key)
                 and profile["id"] == f"cage-local-{key}", "invalid local foundation construction identity")
        _require(all(profile[field] == f"file:///opt/cage-foundation/{name}" for field, name in (
            ("url", "cfw-runtime-prefix.tar.gz"), ("manifestUrl", "cfw-runtime-manifest.json"),
            ("evidenceUrl", "runtime.json"),
        )), "local CFW foundation must use the isolated read-only cache mount")
    if "chocolateyFiles" in profile:
        files = profile["chocolateyFiles"]
        _require("constructionSha256" in profile and isinstance(files, dict)
                 and (set(files) == MONO_CHOCOLATEY_FILES or (
                     profile.get("shimProvider") == OPEN_SHIM_PROVIDER
                     and set(files) == MONO_CHOCOLATEY_FILES | XDT_ASSEMBLY_FILES))
                 and all(isinstance(value, str) and SHA256_RE.fullmatch(value) for value in files.values()),
                 "unofficial Chocolatey requires local construction and all tool digests")
    if "shimProvider" in profile:
        _require(profile["shimProvider"] == OPEN_SHIM_PROVIDER and "chocolateyFiles" in profile,
                 "unknown or unbound Chocolatey shim provider")
    for field in ("url", "evidenceUrl", "manifestUrl"):
        _validate_source(field, profile[field])
    versions = profile.get("wineVersions")
    if runner_bound:
        suffix = " (Staging)" if target["family"] == "wine-staging" else ""
        _require(versions == [f"wine-{target['wineVersion']}{suffix}"],
                 "CFW runner profile observed Wine version does not match its target")
    else:
        _require(isinstance(versions, list) and len(versions) == 1 and isinstance(versions[0], str)
                 and re.fullmatch(r"wine-11\.(?:0|[1-9][0-9]*)", versions[0]) is not None,
                 "Chocolatey Phase 1 requires exactly one Wine 11 version")
    _require(profile.get("sessionContract") in (None, "cage.selkies-wayland/v1"),
             "chocolatey runtimeArtifact.sessionContract must be cage.selkies-wayland/v1")
    _require(profile.get("environment") == {"WINEDLLOVERRIDES": ""},
             "chocolatey runtimeArtifact.environment must be exactly {'WINEDLLOVERRIDES': ''} for Phase 1")


def validate_runner_target(profile: dict[str, Any], target: Any) -> None:
    digest = profile.get("runnerBindingSha256")
    _require(isinstance(digest, str) and SHA256_RE.fullmatch(digest), "missing pinned CFW runner binding digest")
    _require(isinstance(target, dict) and target.get("schemaVersion") == "cfw.runner-target/v1",
             "unexpected CFW runner target schema")
    family = target.get("family")
    _require(family in ("wine", "wine-development", "wine-staging", "soda", "soda-experimental"),
             "unknown CFW runner family")
    pattern = STAGING_IMAGE_RE if family == "wine-staging" else IMAGE_RE
    config_id = target.get("configId")
    _require(target.get("image") == profile["wineImage"] and pattern.fullmatch(profile["wineImage"])
             and isinstance(config_id, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", config_id),
             "CFW runner target has an unexpected OCI manifest or config")
    version = target.get("version")
    wine_version = target.get("wineVersion")
    soda = family in ("soda", "soda-experimental")
    version_pattern = r"[1-9][0-9]*\.(?:0|[1-9][0-9]*)" + (r"-[1-9][0-9]*" if soda else "")
    _require(isinstance(version, str) and re.fullmatch(version_pattern, version)
             and wine_version == version.split("-", 1)[0], "invalid CFW runner version")
    session = "cage.selkies-wayland/v1"
    _require(target.get("platform") == "linux/amd64" and target.get("prefixArchitecture") == "win64"
             and target.get("windowsArchitectures") == ["pe32", "amd64"]
             and target.get("loaderMode") in ("split-unix", "new-wow64")
             and target.get("sessionContract") == profile.get("sessionContract") == session,
             "CFW runner platform, loader, prefix or session contract mismatch")
    compatibility = "bottles" if soda else "winehq-staging" if family == "wine-staging" else "winehq"
    _require(target.get("profile") == compatibility, "CFW runner compatibility profile mismatch")
    candidate = target.get("candidateId")
    revision = target.get("sourceRevision")
    if soda or family == "wine-development" or candidate is not None:
        _require(isinstance(candidate, str) and SHA256_RE.fullmatch(candidate) and isinstance(revision, str)
                 and REVISION_RE.fullmatch(revision), "CFW runtime candidate and upstream revision are missing")
    else:
        _require(revision is None, "CFW upstream revision has no matching candidate")


def profile_identity(profile: dict[str, Any]) -> tuple[object, ...]:
    """Compare producer trust roots without resolving a new default for old bundles."""
    validate_profile(profile)
    return (profile["id"], profile["manifestSha256"], profile["wineImage"],
            tuple(profile["wineVersions"]), tuple(sorted(profile["environment"].items())),
            profile.get("sessionContract"), profile.get("runnerBindingSha256"), profile.get("constructionSha256"))


def matches_runner_target(target: dict[str, Any], provider: str, channel: str | None,
                          version: str, image: str | None) -> bool:
    if target["version"] != version or target["image"] != image:
        return False
    family = target["family"]
    if family == "wine-staging":
        return provider == "staging"
    if provider != "wine":
        return False
    if family == "wine":
        return channel not in ("development", "soda", "soda-experimental")
    expected_channel = "development" if family == "wine-development" else family
    return channel == expected_channel


def _validate_bound_fields(record: dict[str, Any], label: str, image_pattern=IMAGE_RE) -> None:
    revision = record.get("sourceRevision")
    contract_digest = record.get("contractSha256")
    installer = record.get("installerSha256")
    inputs = record.get("runtimeInputsSha256")
    wine = record.get("wine")
    _require(isinstance(revision, str) and REVISION_RE.fullmatch(revision) is not None,
             f"{label} sourceRevision is missing or invalid")
    _require(isinstance(contract_digest, str) and SHA256_RE.fullmatch(contract_digest) is not None,
             f"{label} contractSha256 is missing or invalid")
    _require(isinstance(installer, str) and SHA256_RE.fullmatch(installer) is not None,
             f"{label} installerSha256 is missing or invalid")
    _require(isinstance(inputs, str) and SHA256_RE.fullmatch(inputs) is not None,
             f"{label} runtimeInputsSha256 is missing or invalid")
    _require(isinstance(wine, dict), f"{label} wine binding is missing")
    _require(isinstance(wine.get("image"), str) and image_pattern.fullmatch(wine["image"]) is not None,
             f"{label} Wine image is missing or invalid")
    _require(isinstance(wine.get("version"), str) and wine["version"],
             f"{label} Wine version is missing")
    _require(wine.get("architecture") == "win64", f"{label} Wine architecture must be win64")


def validate_manifest(profile: dict[str, Any], manifest: dict[str, Any]) -> None:
    validate_profile(profile)
    runner_bound = "runnerTarget" in profile
    manifest_schema = "cfw.prepared-runtime-manifest/v2" if runner_bound else "cfw.prepared-runtime-manifest/v1"
    contract_schema = "cfw.compatibility-contract/v4" if runner_bound else "cfw.compatibility-contract/v3"
    mono = "chocolateyFiles" in profile
    open_shim = profile.get("shimProvider") == OPEN_SHIM_PROVIDER
    if mono:
        contract_schema = OPEN_MONO_CONTRACT if open_shim else MONO_CONTRACT
    _require(manifest.get("schemaVersion") == manifest_schema,
             "unexpected CFW runtime manifest schema")
    _require(manifest.get("contract") == contract_schema,
             "unexpected CFW runtime compatibility contract")
    _require(manifest.get("status") == "passed", "CFW runtime manifest status is not passed")
    _require(manifest.get("runtimeId") == profile["id"], "CFW runtime manifest identity mismatch")
    archive = manifest.get("archive")
    evidence = manifest.get("runtimeEvidence")
    _require(isinstance(archive, dict), "CFW runtime manifest archive binding is missing")
    _require(isinstance(evidence, dict), "CFW runtime manifest evidence binding is missing")
    for label, binding in (("archive", archive), ("evidence", evidence)):
        digest = binding.get("sha256")
        filename = binding.get("filename")
        _require(isinstance(digest, str) and SHA256_RE.fullmatch(digest) is not None,
                 f"CFW runtime manifest {label} digest is invalid")
        _require(isinstance(filename, str) and filename and Path(filename).name == filename,
                 f"CFW runtime manifest {label} filename is invalid")
    _require(isinstance(archive.get("bytes"), int) and archive["bytes"] > 0,
             "CFW runtime manifest archive size is invalid")
    proofs = manifest.get("requiredProofs")
    _require(
        isinstance(proofs, list) and bool(proofs)
        and all(isinstance(name, str) and name for name in proofs)
        and len(set(proofs)) == len(proofs),
        "CFW runtime manifest requiredProofs is missing or invalid",
    )
    if mono:
        proof_names = MONO_PROOFS | ({"sourceXdt"} if set(profile["chocolateyFiles"]) != MONO_CHOCOLATEY_FILES else set())
        _require(set(proofs) == proof_names, "Mono foundation omits required behavioral proofs")
    elif runner_bound:
        _require(RUNNER_PROOFS <= set(proofs), "CFW runner manifest omits a required behavioral proof")
    interfaces = manifest.get("interfaces")
    if not isinstance(interfaces, dict):
        raise ValueError("CFW runtime manifest interfaces are missing")
    chocolatey = interfaces.get(REQUIRED_INTERFACE)
    if not isinstance(chocolatey, dict):
        raise ValueError("CFW runtime manifest Chocolatey interface is missing")
    _require(chocolatey.get("files") == profile.get("chocolateyFiles"),
             "Chocolatey executable digests do not match the prepared manifest")
    _require(chocolatey.get("shimProvider") == profile.get("shimProvider"),
             "Chocolatey shim provider does not match the prepared manifest")
    windows_path = chocolatey.get("windowsPath")
    prefix_path = chocolatey.get("prefixRelativePath")
    query_launcher = chocolatey.get("queryLauncher")
    package_launcher = chocolatey.get("packageLauncher")
    if not isinstance(windows_path, str):
        raise ValueError("CFW runtime manifest Chocolatey Windows path is invalid")
    if not isinstance(prefix_path, str):
        raise ValueError("CFW runtime manifest Chocolatey prefix path is invalid")
    _require(windows_path.startswith("C:\\") and "\n" not in windows_path,
             "CFW runtime manifest Chocolatey Windows path is invalid")
    _require(bool(_member_parts(prefix_path)),
             "CFW runtime manifest Chocolatey prefix path is invalid")
    windows = PureWindowsPath(windows_path)
    _require(
        windows.drive == "C:" and windows.root == "\\"
        and all(part not in (".", "..") for part in windows.parts[1:]),
        "CFW runtime manifest Chocolatey Windows path is invalid",
    )
    expected_prefix = PurePosixPath("drive_c", *windows.parts[1:]).as_posix()
    _require(prefix_path == expected_prefix,
             "CFW runtime manifest Chocolatey interface representations do not match")
    _require(query_launcher == "wine",
             "CFW runtime manifest Chocolatey query launcher must be wine")
    _require(package_launcher == "wineconsole",
             "CFW runtime manifest Chocolatey package launcher must be wineconsole")
    _require(interfaces.get("environment") == profile["environment"],
             "CFW runtime manifest environment does not match profile")
    image_pattern = STAGING_IMAGE_RE if runner_bound and profile["runnerTarget"]["family"] == "wine-staging" else IMAGE_RE
    _validate_bound_fields(manifest, "manifest", image_pattern)
    if runner_bound:
        binding = manifest.get("runnerBinding")
        _require(isinstance(binding, dict) and binding.get("schemaVersion") == "cfw.runner-binding/v1",
                 "missing CFW runner binding")
        encoded = (json.dumps(binding, indent=2, sort_keys=True) + "\n").encode("utf-8")
        _require(hashlib.sha256(encoded).hexdigest() == profile["runnerBindingSha256"] == manifest.get("runnerBindingSha256"),
                 "CFW runner binding digest mismatch")
        observed = binding.get("observed")
        _require(binding.get("target") == profile["runnerTarget"]
                 and binding.get("cfwRevision") == manifest["sourceRevision"]
                 and binding.get("dependencyLockSha256") == manifest["runtimeInputsSha256"]
                 and manifest.get("sessionContract") == profile["sessionContract"]
                 and isinstance(observed, dict) and observed.get("wineVersion") == manifest["wine"]["version"]
                 and observed.get("loaderMode") == profile["runnerTarget"]["loaderMode"]
                 and observed.get("platform") == profile["runnerTarget"]["platform"],
                  "CFW foundation does not match its exact runner target and producer inputs")
    if "constructionSha256" in profile:
        construction = manifest.get("construction")
        _require(isinstance(construction, dict) and construction.get("schemaVersion") == "cage.cfw-construction/v1",
                 "missing Cage foundation construction identity")
        encoded = (json.dumps(construction, indent=2, sort_keys=True) + "\n").encode()
        _require(hashlib.sha256(encoded).hexdigest() == profile["constructionSha256"] == manifest.get("constructionSha256")
                 and construction.get("target") == profile["runnerTarget"]
                 and construction.get("sourceSha256") == manifest["installerSha256"]
                 and construction.get("dependencyLockSha256") == manifest["runtimeInputsSha256"]
                 and construction.get("contractSha256") == manifest["contractSha256"],
                 "Cage foundation construction does not bind its runner, source, contract and inputs")
        if mono:
            implementation = OPEN_MONO_IMPLEMENTATION if open_shim else MONO_IMPLEMENTATION
            _require(construction.get("implementation") == implementation,
                     "invalid Mono Chocolatey construction implementation")
            files = profile["chocolateyFiles"]
            if "sourceXdt" in construction:
                source_xdt = construction["sourceXdt"]
                _require(open_shim and isinstance(source_xdt, dict)
                         and set(source_xdt) == {"lockSha256", "assemblies"}
                         and isinstance(source_xdt["lockSha256"], str)
                         and SHA256_RE.fullmatch(source_xdt["lockSha256"])
                         and set(files) == MONO_CHOCOLATEY_FILES | XDT_ASSEMBLY_FILES
                         and source_xdt["assemblies"] == {name: files[name] for name in XDT_ASSEMBLY_FILES},
                         "source-XDT assembly digests do not match the construction")
            else:
                _require(set(files) == MONO_CHOCOLATEY_FILES, "historical Mono cannot carry a source-XDT interface")
        else:
            _require({"nativePe32", "nativeAmd64", "nativeFramework", "modernDotnet"} <= set(proofs),
                     "Cage foundation omits a required independent native or managed proof")


def validate_records(
    profile: dict[str, Any],
    manifest: dict[str, Any],
    evidence: dict[str, Any],
    observed_wine: str,
    actual_image: str,
) -> None:
    validate_manifest(profile, manifest)
    runner_bound = "runnerTarget" in profile
    evidence_schema = "cfw.runtime-build/v3" if runner_bound else "cfw.runtime-build/v2"
    _require(evidence.get("schemaVersion") == evidence_schema,
             "unexpected CFW runtime evidence schema")
    _require(evidence.get("contract") == manifest.get("contract"),
             "CFW runtime evidence contract does not match manifest")
    provider = "cfw-chocolatey-runtime"
    if "chocolateyFiles" in profile:
        provider = OPEN_MONO_IMPLEMENTATION if profile.get("shimProvider") == OPEN_SHIM_PROVIDER else MONO_IMPLEMENTATION
    _require(evidence.get("provider") == provider, "unexpected CFW runtime provider")
    _require(evidence.get("status") == "passed", "CFW runtime evidence status is not passed")
    _require(evidence.get("runtimeId") == profile["id"], "CFW runtime evidence identity mismatch")
    image_pattern = STAGING_IMAGE_RE if runner_bound and profile["runnerTarget"]["family"] == "wine-staging" else IMAGE_RE
    _validate_bound_fields(evidence, "evidence", image_pattern)
    fields = ("sourceRevision", "contractSha256", "installerSha256", "runtimeInputsSha256", "wine")
    if runner_bound:
        fields += ("sessionContract", "runnerBinding", "runnerBindingSha256")
    if "constructionSha256" in profile:
        fields += ("construction", "constructionSha256")
    for field in fields:
        _require(evidence[field] == manifest[field], f"CFW runtime evidence {field} does not match manifest")
    checks = evidence.get("checks")
    if not isinstance(checks, dict):
        raise ValueError("CFW runtime evidence checks are missing")
    required = manifest["requiredProofs"]
    _require(set(checks) == set(required), "CFW runtime evidence checks do not match manifest requiredProofs")
    missing = sorted(name for name in required if checks.get(name) is not True)
    _require(not missing, "CFW runtime evidence is missing required proofs: " + ", ".join(missing))
    _require(observed_wine == evidence["wine"]["version"],
             f"CFW runtime evidence does not declare compatibility with {observed_wine}")
    _require(observed_wine in profile["wineVersions"],
             f"CFW runtime profile does not declare compatibility with {observed_wine}")
    _require(manifest["wine"]["image"] == profile["wineImage"], "CFW runtime manifest Wine image mismatch")
    _require(actual_image == profile["wineImage"], "CFW runtime Wine image mismatch")


def _member_parts(name: str) -> tuple[str, ...]:
    path = PurePosixPath(name)
    _require(not path.is_absolute(), f"unsafe path in CFW runtime archive: {name}")
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if not parts:
        _require(path == PurePosixPath("."), f"unsafe path in CFW runtime archive: {name}")
        return ()
    _require(".." not in parts, f"unsafe path in CFW runtime archive: {name}")
    return parts


def _inside(root: Path, path: Path, message: str) -> None:
    try:
        path.resolve(strict=False).relative_to(root.resolve())
    except ValueError as exc:
        raise ValueError(message) from exc


def extract_prepared_prefix(
    archive_path: Path,
    prefix: Path,
    *,
    required_files: tuple[str, ...] = (),
    file_digests: dict[str, str] | None = None,
) -> None:
    archive_path = Path(archive_path)
    prefix = Path(prefix)
    prefix.parent.mkdir(parents=True, exist_ok=True)
    staging_parent = Path(tempfile.mkdtemp(prefix=".cage-cfw-", dir=prefix.parent))
    staging = staging_parent / "prefix"
    staging.mkdir()
    promotion_completed = False
    pending_symlinks: list[tuple[tarfile.TarInfo, Path]] = []
    directory_modes: list[tuple[Path, int]] = []
    seen: set[tuple[str, ...]] = set()
    member_count = 0
    total_size = 0
    try:
        with tarfile.open(archive_path, "r|gz") as archive:
            for member in archive:
                member_count += 1
                _require(member_count <= MAX_MEMBERS, "CFW runtime archive has too many members")
                parts = _member_parts(member.name)
                if not parts:
                    _require(member.isdir(), "CFW runtime archive root entry must be a directory")
                    continue
                if parts[0] == ".cfw":
                    allowed_metadata = parts == (".cfw",) and member.isdir()
                    allowed_evidence = parts == (".cfw", "runtime.json") and member.isfile()
                    _require(allowed_metadata or allowed_evidence,
                             f"reserved Cage metadata path in CFW runtime archive: {member.name}")
                _require(parts not in seen, f"duplicate path in CFW runtime archive: {member.name}")
                seen.add(parts)
                target = staging.joinpath(*parts)
                _inside(staging, target, f"unsafe path in CFW runtime archive: {member.name}")
                if member.islnk():
                    raise ValueError(f"hardlinks are not supported in CFW runtime archive: {member.name}")
                if member.issym():
                    link = PurePosixPath(member.linkname)
                    _require(bool(member.linkname) and not link.is_absolute(),
                             f"unsafe symlink in CFW runtime archive: {member.name} -> {member.linkname}")
                    resolved = target.parent.joinpath(*link.parts)
                    _inside(staging, resolved,
                            f"unsafe symlink in CFW runtime archive: {member.name} -> {member.linkname}")
                    pending_symlinks.append((member, target))
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    directory_modes.append((target, member.mode & 0o777))
                    continue
                _require(member.isfile(), f"unsupported archive member: {member.name}")
                total_size += member.size
                _require(total_size <= MAX_UNCOMPRESSED_BYTES, "CFW runtime archive is too large")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(member)
                if source is None:
                    raise ValueError(f"unable to read CFW runtime archive member: {member.name}")
                with source, target.open("xb") as output:
                    shutil.copyfileobj(source, output)
                target.chmod(member.mode & 0o777)

        for member, target in sorted(pending_symlinks, key=lambda item: len(item[1].parts)):
            _require(not target.exists() and not target.is_symlink(),
                     f"symlink path conflicts with extracted content: {member.name}")
            parent = target.parent
            while parent != staging:
                _require(not parent.is_symlink(), f"unsafe symlink ancestor in CFW runtime archive: {member.name}")
                parent = parent.parent
            target.parent.mkdir(parents=True, exist_ok=True)
            target.symlink_to(member.linkname)

        _require((staging / "drive_c").is_dir(), "CFW prepared prefix is missing drive_c")
        file_digests = file_digests or {}
        for relative in dict.fromkeys((*required_files, *file_digests)):
            parts = _member_parts(relative)
            required = staging.joinpath(*parts)
            current = staging
            for part in parts:
                current = current / part
                _require(not current.is_symlink(),
                         f"CFW prepared prefix interface path must not contain symlinks: {relative}")
            _require(required.is_file() and required.stat().st_size > 0,
                     f"CFW prepared prefix is missing required interface file: {relative}")
            if relative in file_digests:
                _require(_sha256(required) == file_digests[relative],
                         f"constructed Chocolatey digest mismatch: {relative}")
        for directory, mode in sorted(directory_modes, key=lambda item: len(item[0].parts), reverse=True):
            directory.chmod(mode)
        backup = staging_parent / "previous-prefix"
        had_previous = prefix.exists() or prefix.is_symlink()
        if had_previous:
            os.replace(prefix, backup)
        try:
            os.replace(staging, prefix)
            promotion_completed = True
        except Exception:
            if had_previous and backup.exists() and not prefix.exists() and not prefix.is_symlink():
                os.replace(backup, prefix)
            raise
    finally:
        backup = staging_parent / "previous-prefix"
        if promotion_completed or not backup.exists():
            shutil.rmtree(staging_parent, ignore_errors=True)


def _manifest_fields(profile_path: Path, manifest_path: Path) -> None:
    profile = _read_json(profile_path)
    manifest = _read_json(manifest_path)
    validate_manifest(profile, manifest)
    print(manifest["archive"]["sha256"])
    print(manifest["runtimeEvidence"]["sha256"])
    print(manifest["interfaces"][REQUIRED_INTERFACE]["windowsPath"])
    print(manifest["interfaces"][REQUIRED_INTERFACE]["prefixRelativePath"])
    print(manifest["interfaces"][REQUIRED_INTERFACE]["queryLauncher"])
    print(manifest["interfaces"][REQUIRED_INTERFACE]["packageLauncher"])


def _profile_fields(profile_path: Path) -> None:
    profile = _read_json(profile_path)
    validate_profile(profile)
    for field in ("id", "url", "evidenceUrl", "manifestUrl", "manifestSha256"):
        print(profile[field])


def _producer_image_identity(environment: dict[str, str]) -> str:
    """Return the producer image binding for prepared-prefix provenance.

    During explicit requalification the executing image is a separately
    inspected candidate, while the imported prefix remains bound to the
    published producer image recorded by CFW.
    """
    return environment.get("CAGE_CFW_PRODUCER_IMAGE") or environment.get(
        "CAGE_RUNTIME_IMAGE", ""
    )


def _verify_extract(profile_path: Path, manifest_path: Path, evidence_path: Path, archive_path: Path, prefix: Path) -> None:
    profile = _read_json(profile_path)
    manifest = _read_json(manifest_path)
    evidence = _read_json(evidence_path)
    _require(_sha256(manifest_path) == profile.get("manifestSha256"), "CFW runtime manifest checksum mismatch")
    archive_binding = manifest.get("archive") or {}
    evidence_binding = manifest.get("runtimeEvidence") or {}
    _require(_sha256(archive_path) == archive_binding.get("sha256") and archive_path.stat().st_size == archive_binding.get("bytes"),
             "CFW runtime archive does not match manifest")
    _require(_sha256(evidence_path) == evidence_binding.get("sha256"),
             "CFW runtime evidence does not match manifest")
    observed_wine = subprocess.run(["wine", "--version"], text=True, capture_output=True, check=True).stdout.strip()
    if "runnerTarget" in profile:
        validate_records(profile, manifest, evidence, observed_wine, os.environ.get("CAGE_RUNTIME_IMAGE", ""))
        programs = manifest["runnerBinding"]["observed"]["programs"]
        for name in ("wine", "wineboot", "wineconsole", "winepath", "wineserver"):
            path = shutil.which(name)
            _require(path is not None, f"CFW runner executable is missing: {name}")
            executable = Path(path).resolve(strict=True)
            _require(programs.get(name) == {"path": str(executable), "sha256": _sha256(executable)},
                     f"CFW runner executable differs from the bound producer: {name}")
        modules = manifest["runnerBinding"]["observed"]["loaderModules"]
        root = Path(programs["wine"]["path"]).parent.parent / "lib/wine"
        names = {"x86_64-unix/ntdll.so", "x86_64-windows/ntdll.dll", "i386-windows/ntdll.dll"}
        if profile["runnerTarget"]["loaderMode"] == "split-unix":
            names.add("i386-unix/ntdll.so")
        _require(set(modules) == names, "CFW runner module inventory differs from its loader mode")
        for name in sorted(names):
            _require(_sha256(root / name) == modules[name], f"CFW runner module differs from the bound producer: {name}")
    else:
        validate_records(profile, manifest, evidence, observed_wine, _producer_image_identity(os.environ))
    chocolatey_path = manifest["interfaces"][REQUIRED_INTERFACE]["prefixRelativePath"]
    files = profile.get("chocolateyFiles", {})
    parent = PurePosixPath(chocolatey_path).parent
    extract_prepared_prefix(archive_path, prefix, required_files=(chocolatey_path,),
                            file_digests={str(parent / name): expected for name, expected in files.items()})


def main(argv: list[str]) -> int:
    try:
        command = argv[1]
        if command == "profile-fields" and len(argv) == 3:
            _profile_fields(Path(argv[2]))
        elif command == "manifest-fields" and len(argv) == 4:
            _manifest_fields(Path(argv[2]), Path(argv[3]))
        elif command == "verify-extract" and len(argv) == 7:
            _verify_extract(*(Path(value) for value in argv[2:]))
        else:
            raise ValueError("invalid runtime-artifact helper invocation")
    except (KeyError, OSError, ValueError, json.JSONDecodeError, tarfile.TarError, subprocess.CalledProcessError) as exc:
        print(f"[cage] ERROR: {exc}", file=sys.stderr)
        return 66
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
