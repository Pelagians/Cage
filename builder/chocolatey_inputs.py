"""Acquire an explicit Chocolatey package closure before running the builder."""
from __future__ import annotations

import hashlib
from pathlib import Path
import subprocess
from typing import BinaryIO
from urllib.parse import quote, urlsplit
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile

from core.modules.chocolatey import DEFAULT_CHOCOLATEY_PACKAGE_SOURCE


MOUNT = "/opt/cage-chocolatey-feed"
MAX_NUPKG_BYTES = 512 * 1024 * 1024
MAX_NUSPEC_BYTES = 1024 * 1024


def requests_for(manifest):
    modules = [module for module in manifest.modules if module.type == "chocolatey"]
    sources = {module.package_source or DEFAULT_CHOCOLATEY_PACKAGE_SOURCE for module in modules}
    requests = [item for module in modules for item in module.package_requests()]
    if len(sources) != 1 or not requests or any(version is None for _, version, _ in requests):
        raise ValueError("verified Chocolatey inputs require one source and exact versions for every package")
    if len({package.casefold() for package, _, _ in requests}) != len(requests):
        raise ValueError("verified Chocolatey inputs require each package ID to be declared once")
    source, = sources
    parsed = urlsplit(source)
    if parsed.scheme != "https" or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("verified Chocolatey source must be an HTTPS v2 feed base without query or fragment")
    public = source.rstrip("/") == DEFAULT_CHOCOLATEY_PACKAGE_SOURCE.rstrip("/")
    if not public and any(checksum is None for _, _, checksum in requests):
        raise ValueError("verified Chocolatey inputs from a custom feed require a recipe SHA-512 for every package")
    return source, public, requests


def _nuspec(path: Path | BinaryIO, package: str, version: str) -> list[dict]:
    def local_name(element):
        return element.tag.rsplit("}", 1)[-1]

    with ZipFile(path) as archive:
        specs = [member for member in archive.infolist()
                 if "/" not in member.filename and "\\" not in member.filename
                 and member.filename.casefold().endswith(".nuspec")]
        if len(specs) != 1 or specs[0].file_size > MAX_NUSPEC_BYTES:
            raise ValueError(f"{package}: expected one bounded root nuspec")
        root = ElementTree.fromstring(archive.read(specs[0]))
        sections = [item for item in root if local_name(item) == "metadata"]
        if local_name(root) != "package" or len(sections) != 1:
            raise ValueError(f"{package}: expected one nuspec package metadata section")
        metadata = sections[0]
    for name, expected in (("id", package), ("version", version)):
        values = [(item.text or "").strip() for item in metadata if local_name(item) == name]
        if name == "id":
            values, expected = [value.casefold() for value in values], expected.casefold()
        if values != [expected]:
            raise ValueError(f"{package}: nupkg identity differs from the verified request ({name})")

    dependencies = []
    for item in metadata:
        if local_name(item) != "dependencies":
            continue
        for entry in item:
            group = local_name(entry) == "group"
            for dependency in entry if group else (entry,):
                if local_name(dependency) == "dependency":
                    dependencies.append({"id": dependency.attrib["id"], "versionRange": dependency.get("version"),
                                         "targetFramework": entry.get("targetFramework") if group else None})
    return dependencies


def _curl(timeout: int, maximum: int) -> list[str]:
    return ["curl", "--disable", "--globoff", "--fail", "--silent", "--show-error", "--location",
            "--proto", "=https", "--proto-redir", "=https", "--max-redirs", "5",
            "--max-time", str(timeout), "--max-filesize", str(maximum)]


def _download(url: str, destination: Path, timeout: int) -> None:
    subprocess.run([*_curl(timeout, MAX_NUPKG_BYTES), "--output", destination, url],
                   check=True, timeout=timeout + 5, capture_output=True)


def acquire(manifest, feed: Path, resolve_public_receipt, *, timeout: int) -> dict:
    source, public, requests = requests_for(manifest)
    feed.mkdir(mode=0o700)

    def metadata_bytes(request):
        return subprocess.check_output(
            [*_curl(timeout, 2_000_000), "--header", "Accept: application/atom+xml,application/xml", request.full_url],
            timeout=timeout + 5, stderr=subprocess.PIPE,
        )

    packages = {}
    for package, version, pinned in requests:
        receipt = (resolve_public_receipt(DEFAULT_CHOCOLATEY_PACKAGE_SOURCE, package, version,
                                          fetch_bytes=metadata_bytes) if public
                   else {"version": version, "packageHashAlgorithm": "SHA512", "packageHash": pinned})
        if (not receipt or receipt["version"] != version or receipt["packageHashAlgorithm"] != "SHA512"
                or (pinned is not None and receipt["packageHash"] != pinned)):
            raise ValueError(f"{package} {version}: feed metadata does not match the requested identity or SHA-512")
        filename = f"{package.casefold()}.{version}.nupkg"
        destination = feed / filename
        url = f"{source.rstrip('/')}/package/{quote(package, safe='')}/{quote(version, safe='')}"
        try:
            _download(url, destination, timeout)
            if not 0 < destination.stat().st_size <= MAX_NUPKG_BYTES:
                raise ValueError(f"{package}: nupkg exceeds the download bounds")
            with destination.open("rb") as stream:
                if hashlib.file_digest(stream, "sha512").hexdigest() != receipt["packageHash"]:
                    raise ValueError(f"{package} {version}: acquired package SHA-512 mismatch")
            dependencies = _nuspec(destination, package, version)
        except (OSError, subprocess.SubprocessError, BadZipFile, ElementTree.ParseError, KeyError,
                NotImplementedError, RuntimeError) as exc:
            raise ValueError(f"{package} {version}: could not acquire a valid nupkg: {exc}") from exc
        destination.chmod(0o444)
        authority = "host-resolved-public-feed-receipt" if public else "recipe-pinned-sha512"
        packages[package] = {"receipt": receipt, "authority": authority,
                             "filename": filename, "url": url, "dependencies": dependencies}
    available = {package.casefold() for package in packages}
    for package, entry in packages.items():
        missing = {dependency["id"] for dependency in entry["dependencies"]
                   if dependency["id"].casefold() not in available}
        if missing:
            raise ValueError(f"{package}: declare exact dependencies for the verified feed: {', '.join(sorted(missing))}")
    # The parent is private; the staged feed itself must be traversable under
    # the container UID, and is exposed through a read-only bind mount.
    feed.chmod(0o755)
    return {"schemaVersion": "cage.chocolatey-verified-inputs/v1", "source": source,
            "installerPayloads": "outside-nupkg-verification", "packages": packages}
