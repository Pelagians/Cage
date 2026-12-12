"""Publish completed local foundations atomically and verify them before reuse."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import time

from artifact.storage import build_lock, real_path
from core.chocolatey.assets.runtime_artifact import (
    MONO_CHOCOLATEY_FILES, MONO_IMPLEMENTATION, OPEN_MONO_IMPLEMENTATION, XDT_ASSEMBLY_FILES, validate_records,
)
from core.wine_prefix import registry_architecture
from foundations.framework.identity import record
from foundations.identity import canonical, digest, verify_observation


ARCHIVE = "cfw-runtime-prefix.tar.gz"
MANIFEST = "cfw-runtime-manifest.json"
EVIDENCE = "runtime.json"
MOUNT = "/opt/cage-foundation"
SHA256 = re.compile(r"[0-9a-f]{64}")
READY_RECEIPTS = {"status.txt", "mono-installed.txt", "mono-payload.sha256", "shim-build.log",
                  "shim-headless.log", "shim-uninstall.log"}


def root_path(root: Path | str | None = None) -> Path:
    default = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "cage" / "foundations"
    path = real_path(Path(root or default).expanduser())
    if path.exists():
        info = path.stat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("foundation cache must be an owned directory without group/other write access")
    return path


def asset(directory: Path, name: str) -> Path:
    path = real_path(directory / name)
    info = path.stat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.getuid()
            or info.st_mode & 0o022):
        raise ValueError(f"foundation asset is not a private regular file: {name}")
    return path


def profile_for(directory: Path, manifest: dict) -> dict:
    binding = manifest["runnerBinding"]
    profile = {
        "id": manifest["runtimeId"], "manifestSha256": digest(asset(directory, MANIFEST)),
        "wineImage": binding["target"]["image"], "wineVersions": [binding["observed"]["wineVersion"]],
        "sessionContract": binding["target"]["sessionContract"], "environment": manifest["interfaces"]["environment"],
        "runnerTarget": binding["target"], "runnerBindingSha256": manifest["runnerBindingSha256"],
        "constructionSha256": manifest["constructionSha256"],
        "url": f"file://{MOUNT}/{ARCHIVE}", "manifestUrl": f"file://{MOUNT}/{MANIFEST}",
        "evidenceUrl": f"file://{MOUNT}/{EVIDENCE}",
    }
    files = manifest["interfaces"]["chocolatey"].get("files")
    if files is not None:
        profile["chocolateyFiles"] = files
    shim_provider = manifest["interfaces"]["chocolatey"].get("shimProvider")
    if shim_provider is not None:
        profile["shimProvider"] = shim_provider
    return profile


def read_verified(directory: Path, *, construction: dict | None = None, expected_profile: dict | None = None) -> dict:
    manifest = json.loads(asset(directory, MANIFEST).read_bytes())
    path = asset(directory, EVIDENCE)
    evidence = json.loads(path.read_bytes())
    profile = profile_for(directory, manifest)
    if expected_profile is not None and profile != expected_profile:
        raise ValueError("cached foundation does not match the pinned application profile")
    if directory.name != manifest["constructionSha256"]:
        raise ValueError("cached foundation directory does not bind its construction identity")
    if construction is not None:
        if manifest["construction"] != construction:
            raise ValueError("cached foundation does not match the requested construction plan")
        verify_observation(construction, manifest["runnerBinding"]["observed"])
    validate_records(profile, manifest, evidence, profile["wineVersions"][0], profile["wineImage"])
    archive = asset(directory, ARCHIVE)
    if (digest(path) != manifest["runtimeEvidence"]["sha256"] or archive.stat().st_size != manifest["archive"]["bytes"]
            or digest(archive) != manifest["archive"]["sha256"]):
        raise ValueError("cached foundation archive or evidence failed its checksum")
    receipts = evidence.get("producerReceipts", {})
    if not isinstance(receipts, dict) or (profile.get("shimProvider") and not READY_RECEIPTS <= receipts.keys()):
        raise ValueError("foundation producer receipts are incomplete")
    for name, expected in receipts.items():
        if Path(name).name != name or digest(asset(directory / "receipts", name)) != expected:
            raise ValueError(f"foundation producer receipt failed its checksum: {name}")
    return profile


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sync_stage(output: Path) -> None:
    for directory, _, names in os.walk(output, topdown=False):
        for name in names:
            with (Path(directory) / name).open("rb") as stream:
                os.fsync(stream.fileno())
        _sync_directory(Path(directory))


def _portable_members(prefix: Path, node: tarfile.TarInfo) -> tarfile.TarInfo | None:
    if node.name == "./dosdevices/z:" and node.issym() and node.linkname == "/":
        return None
    if node.issym():
        link = prefix / node.name
        if Path(node.linkname).is_absolute():
            # Wine creates these host-profile shortcuts on a new prefix.
            owned = (len(Path(node.name).parts) == 4 and Path(node.name).parts[:2] == ("drive_c", "users")
                     and Path(node.name).name in {"Desktop", "Documents", "Downloads", "Music", "Pictures", "Videos"})
            if owned and Path(node.linkname).is_relative_to("/work/home"):
                return None
            raise ValueError(f"unexpected absolute symlink in foundation: {node.name}")
        if not (link.parent / node.linkname).resolve().is_relative_to(prefix):
            raise ValueError(f"nonportable foundation symlink: {node.name}")
    if not (node.isdir() or node.isfile() or node.issym()):
        raise ValueError(f"unsupported foundation member: {node.name}")
    node.uid = node.gid = 0
    node.uname = node.gname = ""
    node.mode &= 0o777
    return node


def seal(output: Path, prefix: Path, construction: dict, observed: dict, proofs: dict, metrics: dict,
         contract: dict | None = None) -> dict:
    contract = contract if contract is not None else record("contract.json")
    required = contract["requiredProofs"]
    if set(proofs) != set(required) or any(value is not True for value in proofs.values()):
        raise ValueError("cannot seal a foundation without all required producer proofs")
    verify_observation(construction, observed)
    registry_architecture(prefix, "win64")
    interface = {**contract["interfaces"], "chocolatey": dict(contract["interfaces"]["chocolatey"])}
    executable = prefix / interface["chocolatey"]["prefixRelativePath"]
    if not executable.is_file():
        raise ValueError("constructed foundation lacks the Chocolatey interface")
    implementation = construction.get("implementation")
    mono = implementation in (MONO_IMPLEMENTATION, OPEN_MONO_IMPLEMENTATION)
    if mono:
        names = MONO_CHOCOLATEY_FILES | XDT_ASSEMBLY_FILES if "sourceXdt" in construction else MONO_CHOCOLATEY_FILES
        files = {name: digest(asset(executable.parent, name)) for name in sorted(names)}
        if "sourceXdt" in construction and construction["sourceXdt"]["assemblies"] != {
                name: files[name] for name in XDT_ASSEMBLY_FILES}:
            raise ValueError("constructed source-XDT assemblies do not match their input lock")
        if files["tools/shimgen.exe"] != contract["shimgenSha256"]:
            raise ValueError("constructed shim generator does not match its contract")
        interface["chocolatey"]["files"] = files
    key = hashlib.sha256(canonical(construction)).hexdigest()
    source = construction["sourceSha256"][:40]  # legacy revision field; full content identity below
    binding = {"schemaVersion": "cfw.runner-binding/v1", "target": construction["target"], "observed": observed,
               "cfwRevision": source, "dependencyLockSha256": construction["dependencyLockSha256"]}
    common = {
        "contract": contract["schemaVersion"], "contractSha256": construction["contractSha256"],
        "status": "passed", "runtimeId": f"cage-local-{key}", "sourceRevision": source,
        "installerSha256": construction["sourceSha256"], "runtimeInputsSha256": construction["dependencyLockSha256"],
        "wine": {"image": binding["target"]["image"], "version": observed["wineVersion"], "architecture": "win64"},
        "sessionContract": binding["target"]["sessionContract"], "runnerBinding": binding,
        "runnerBindingSha256": hashlib.sha256(canonical(binding)).hexdigest(),
        "construction": construction, "constructionSha256": key,
    }
    output.mkdir(mode=0o700)
    provider = implementation if mono else "cfw-chocolatey-runtime"
    evidence = {"schemaVersion": "cfw.runtime-build/v3", "provider": provider, **common, "checks": proofs}
    if mono:
        receipts = output / "receipts"
        shutil.copytree(prefix.parent / "proofs", receipts)
        evidence["producerReceipts"] = {path.name: digest(asset(receipts, path.name))
                                        for path in sorted(receipts.iterdir())}
    (output / EVIDENCE).write_bytes(canonical(evidence))
    metadata = prefix / ".cfw"
    metadata.mkdir(mode=0o700)
    (metadata / EVIDENCE).write_bytes(canonical(evidence))
    archive = output / ARCHIVE
    with tarfile.open(archive, "w:gz", dereference=True, compresslevel=1 if mono else 9) as tar:
        def add(node: Path) -> None:
            name = "./" + node.relative_to(prefix).as_posix()
            tar.dereference = not node.is_symlink()
            tar.add(node, arcname=name, recursive=False, filter=lambda item: _portable_members(prefix, item))
            if node.is_dir() and not node.is_symlink():
                for child in sorted(node.iterdir()):
                    add(child)
        for child in sorted(prefix.iterdir()):
            add(child)
    manifest = {
        "schemaVersion": "cfw.prepared-runtime-manifest/v2", **common, "requiredProofs": required, "interfaces": interface,
        "archive": {"filename": ARCHIVE, "sha256": digest(archive), "bytes": archive.stat().st_size},
        "runtimeEvidence": {"filename": EVIDENCE, "sha256": digest(output / EVIDENCE)},
    }
    (output / MANIFEST).write_bytes(canonical(manifest))
    (output / "metrics.json").write_bytes(canonical({
        **metrics, "archiveBytes": archive.stat().st_size, "archiveAllocatedBytes": archive.stat().st_blocks * 512,
    }))
    return read_verified(output, construction=construction)


def ensure(plan: dict, root: Path, *, build, recover=None, contract: dict | None = None,
           lock_timeout: float = 0) -> tuple[dict, dict]:
    key = plan["constructionSha256"]
    if not SHA256.fullmatch(key):
        raise ValueError("invalid foundation construction key")
    construction = {key: value for key, value in plan.items() if key not in ("constructionSha256", "requiredProofs", "dependencies")}
    if hashlib.sha256(canonical(construction)).hexdigest() != key:
        raise ValueError("foundation construction plan does not match its key")
    destination = real_path(root / key)
    stage = real_path(root / f".pending-{key}")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    started = time.monotonic()
    # Published entries are immutable; never serialize independent readers or
    # permit a writer to replace a sealed (including a suspect) entry.
    if destination.exists():
        profile = read_verified(destination, construction=construction)
        return profile, {"status": "cache-hit", "verificationSeconds": round(time.monotonic() - started, 3)}
    with build_lock(destination, wait_seconds=lock_timeout):
        lock_seconds = round(time.monotonic() - started, 3)
        if destination.exists():
            verification = time.monotonic()
            profile = read_verified(destination, construction=construction)
            return profile, {"status": "cache-hit", "cacheLockSeconds": lock_seconds,
                             "verificationSeconds": round(time.monotonic() - verification, 3)}
        if stage.exists():
            # This name is reserved to a prior interrupted build under the same adjacent lock.
            if not stage.is_dir() or stage.stat().st_uid != os.getuid():
                raise ValueError("unexpected foundation working directory; retained")
            if recover:
                recover(stage)
            shutil.rmtree(stage)
        stage.mkdir(mode=0o700)
        try:
            observed, proofs, metrics = build(stage)
            output = stage / key
            sealing = time.monotonic()
            profile = seal(output, stage / "prefix", construction, observed, proofs, metrics, contract)
            _sync_stage(output)
            os.replace(output, destination)
            _sync_directory(root)
            promotion_seconds = round(time.monotonic() - sealing, 3)
        finally:
            if not (stage / "producer-container").exists():
                shutil.rmtree(stage)
        return profile, {"status": "constructed", "constructionSeconds": round(time.monotonic() - started, 3),
                         "cacheLockSeconds": lock_seconds, "sealAndPromoteSeconds": promotion_seconds,
                         **json.loads(asset(destination, "metrics.json").read_bytes())}


def bound_directory(profile: dict, root: Path | str | None) -> Path:
    key = profile["constructionSha256"]
    if not SHA256.fullmatch(key):
        raise ValueError("invalid foundation construction key")
    path = root_path(root) / key
    read_verified(path, expected_profile=profile)
    return path
