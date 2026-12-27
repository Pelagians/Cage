"""Verify identity-preserving, single-platform OCI runtime archives."""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile


_SHA256 = re.compile(r"sha256:[0-9a-f]{64}\Z")
_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
_CONFIG = "application/vnd.oci.image.config.v1+json"
_LAYER = "application/vnd.oci.image.layer.v1.tar"


def digest(stream):
    return "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()


def _object(pairs):
    record = {}
    for key, value in pairs:
        if key in record:
            raise ValueError(f"duplicate OCI JSON key: {key}")
        record[key] = value
    return record


def _verify_layout(archive, expected_config, architecture):
    members = {}
    for member in archive:
        name = PurePosixPath(member.name)
        if (name.is_absolute() or ".." in name.parts or "\\" in member.name
                or name.as_posix() != member.name or name == PurePosixPath(".")
                or member.name in members or not (member.isfile() or member.isdir())):
            raise ValueError("unsafe or duplicate OCI archive member")
        members[member.name] = member
        if len(members) > 8192:
            raise ValueError("OCI archive has too many members")

    def read_json(member):
        if not member or not member.isfile() or member.size > 16 * 1024**2:
            raise ValueError("missing or oversized OCI JSON object")
        with archive.extractfile(member) as stream:
            result = json.load(stream, object_pairs_hook=_object)
        if not isinstance(result, dict):
            raise ValueError("OCI JSON object must be a mapping")
        return result

    def blob(descriptor, media_type):
        value = descriptor["digest"]
        if not _SHA256.fullmatch(value) or descriptor["mediaType"] != media_type:
            raise ValueError("OCI descriptor has an invalid digest or media type")
        member = members.get("blobs/sha256/" + value[7:])
        if not member or not member.isfile() or member.size != descriptor["size"]:
            raise ValueError("missing OCI blob or descriptor size mismatch: " + value)
        with archive.extractfile(member) as stream:
            if digest(stream) != value:
                raise ValueError("OCI blob checksum mismatch: " + value)
        return member

    if read_json(members.get("oci-layout"))["imageLayoutVersion"] != "1.0.0":
        raise ValueError("unsupported OCI layout version")
    index = read_json(members.get("index.json"))
    if index["schemaVersion"] != 2 or len(index["manifests"]) != 1:
        raise ValueError("expected one exact OCI platform manifest")
    descriptor, = index["manifests"]
    annotations = descriptor.get("annotations", {})
    name = annotations.get("org.opencontainers.image.ref.name", "")
    if "@sha256:" in name and name.rsplit("@", 1)[1] != descriptor["digest"]:
        raise ValueError("OCI digest-name annotation disagrees with the transport manifest")
    manifest = read_json(blob(descriptor, _MANIFEST))
    if manifest["schemaVersion"] != 2:
        raise ValueError("unsupported OCI manifest version")
    config = read_json(blob(manifest["config"], _CONFIG))
    if manifest["config"]["digest"] != expected_config:
        raise ValueError("OCI transport config differs from the pinned runtime config")
    if config["os"] != "linux" or config["architecture"] != architecture:
        raise ValueError("wrong OCI runtime platform")
    rootfs = config["rootfs"]
    diff_ids = rootfs["diff_ids"]
    if rootfs["type"] != "layers" or len(diff_ids) != len(manifest["layers"]):
        raise ValueError("incomplete OCI rootfs layer closure")
    layers = []
    for layer, expected_diff in zip(manifest["layers"], diff_ids, strict=True):
        media_type = layer["mediaType"]
        if media_type not in {_LAYER, _LAYER + "+gzip"}:
            raise ValueError("unsupported OCI layer media type")
        member = blob(layer, media_type)
        # For plain tar, blob() already hashed the uncompressed bytes.
        actual_diff = layer["digest"]
        if media_type.endswith("+gzip"):
            with archive.extractfile(member) as stream, gzip.GzipFile(fileobj=stream) as decoded:
                actual_diff = digest(decoded)
        if actual_diff != expected_diff:
            raise ValueError("OCI uncompressed rootfs diff-id mismatch")
        layers.append({"digest": layer["digest"], "diffId": actual_diff, "bytes": member.size})
    return descriptor["digest"], layers, name


def verify_archive(path: Path, *, expected_config: str, architecture: str, expected_sha256: str | None = None) -> dict:
    """Hash an archive, manifest, config, layer blobs and uncompressed diff-IDs."""
    if not _SHA256.fullmatch(expected_config):
        raise ValueError("OCI verification requires a complete config digest")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError("OCI archive must be a regular unlinked file")
        archive_hash = digest(stream)[7:]
        if expected_sha256 and archive_hash != expected_sha256:
            raise ValueError("OCI archive checksum mismatch")
        stream.seek(0)
        try:
            with tarfile.open(fileobj=stream, mode="r:") as archive:
                manifest, layers, reference = _verify_layout(archive, expected_config, architecture)
        except (KeyError, TypeError, AttributeError, EOFError, tarfile.TarError) as error:
            raise ValueError(f"invalid OCI archive: {error}") from error
        after = os.fstat(stream.fileno())
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            raise ValueError("OCI archive changed during verification")
    return {"schemaVersion": "cage.oci-transport-verification/v1", "archiveSha256": archive_hash,
            "archiveBytes": before.st_size, "transportManifest": manifest, "configId": expected_config,
            "platform": "linux/" + architecture, "layers": layers, "referenceAnnotation": reference or None}


def _inspect_image(engine: str, image: str, expected_config: str, architecture: str) -> dict:
    records = json.loads(subprocess.check_output([engine, "image", "inspect", "--", image], text=True, timeout=30))
    if len(records) != 1:
        raise ValueError("expected one runtime image")
    record, = records
    if ("sha256:" + record["Id"].removeprefix("sha256:") != expected_config
            or record.get("Os") != "linux" or record.get("Architecture") != architecture):
        raise ValueError("image differs from pinned config identity or platform")
    return record


def export_image(engine: str, image: str, destination: Path, *, expected_config: str, architecture: str) -> dict:
    """Export using the config ID so the old manifest name cannot poison import."""
    if destination.exists() or destination.is_symlink():
        raise ValueError("OCI export output must be new")
    image_record = _inspect_image(engine, image, expected_config, architecture)
    with tempfile.TemporaryDirectory(prefix=".cage-oci-", dir=destination.parent) as scratch:
        archive = Path(scratch) / "image.tar"
        subprocess.run([engine, "save", "--format=oci-archive", "--output", str(archive), expected_config],
                       check=True, capture_output=True, text=True, timeout=400)
        result = verify_archive(archive, expected_config=expected_config, architecture=architecture)
        os.link(archive, destination)  # Publish atomically without replacing a competing output.
    result["sourceManifest"] = image_record.get("Digest") or None
    return result


def import_image(engine: str, source: Path, *, expected_config: str, architecture: str, expected_sha256: str) -> dict:
    """Load a verified config-addressed OCI archive into the selected store."""
    if not _SHA256.fullmatch("sha256:" + expected_sha256):
        raise ValueError("OCI import requires the expected archive SHA256")
    with tempfile.TemporaryDirectory(prefix="cage-oci-") as scratch:
        archive = Path(scratch) / "image.tar"
        descriptor = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ValueError("OCI import source must be a regular unlinked file")
            if info.st_size > shutil.disk_usage(scratch).free:
                raise ValueError("not enough space to stage the OCI runtime archive")
            with archive.open("xb") as destination:
                remaining = info.st_size
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise ValueError("OCI source shrank during staging")
                    destination.write(chunk)
                    remaining -= len(chunk)
                if stream.read(1):
                    raise ValueError("OCI source grew during staging")
        result = verify_archive(archive, expected_config=expected_config, architecture=architecture,
                                expected_sha256=expected_sha256)
        if result["referenceAnnotation"] not in {None, expected_config}:
            raise ValueError("OCI runtime import requires an archive exported by config ID, without mutable tags")
        subprocess.run([engine, "load", "--input", str(archive)], check=True, capture_output=True, text=True, timeout=400)
        record = _inspect_image(engine, expected_config, expected_config, architecture)
    expected_layers = [layer["diffId"] for layer in result["layers"]]
    if record.get("RootFS", {}).get("Layers", []) != expected_layers:
        raise ValueError("imported runtime rootfs differs from verified OCI archive")
    result["installedConfigId"] = expected_config
    result["installedManifest"] = record.get("Digest") or None
    return result
