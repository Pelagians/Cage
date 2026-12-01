"""Read the producer's release index and select a foundation for a resolved runner."""
from __future__ import annotations

import hashlib
import json
import re
from urllib.request import Request, urlopen

from core.chocolatey.assets.runtime_artifact import (
    REVISION_RE, SHA256_RE, matches_runner_target, validate_profile,
)

RELEASES = "https://api.github.com/repos/noahgiroux/CFW/releases"
DOWNLOADS = "https://github.com/noahgiroux/CFW/releases/download"
TAG_PREFIX = "cfw-foundation-v1-"
ENTRY_SCHEMA = "cfw.foundation-release/v1"
IMAGE_REF = re.compile(
    r"ghcr\.io/(?P<repository>pelagians/cage-wine(?:-staging)?)(?::(?P<tag>[a-zA-Z0-9_.-]+)|@sha256:[0-9a-f]{64})"
)
ASSETS = {
    "url": "cfw-runtime-prefix.tar.gz",
    "manifestUrl": "cfw-runtime-manifest.json",
    "evidenceUrl": "runtime.json",
}


def fetch(url: str, *, headers: dict[str, str] | None = None) -> bytes:
    with urlopen(Request(url, headers={"User-Agent": "Cage-CFW", **(headers or {})}), timeout=15) as response:
        data = response.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024:
        raise ValueError("CFW discovery response exceeds its size limit")
    return data


def pin_runner_image(image: str) -> str:
    """Resolve a known Cage GHCR ref to the Linux AMD64 image manifest digest."""
    match = IMAGE_REF.fullmatch(image)
    if not match:
        raise ValueError("CFW discovery needs an exact Cage Wine runtime image")
    tag = match["tag"]
    if not tag:
        return image
    repo = match["repository"]
    token = json.loads(fetch(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{repo}:pull"))["token"]
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": ", ".join((
            "application/vnd.oci.image.index.v1+json",
            "application/vnd.docker.distribution.manifest.list.v2+json",
            "application/vnd.oci.image.manifest.v1+json",
            "application/vnd.docker.distribution.manifest.v2+json",
        )),
    }
    endpoint = f"https://ghcr.io/v2/{repo}/manifests"
    raw = fetch(f"{endpoint}/{tag}", headers=headers)
    document = json.loads(raw)
    if "manifests" in document:
        matches = [
            descriptor["digest"] for descriptor in document["manifests"]
            if descriptor.get("platform", {}).get("os") == "linux"
            and descriptor.get("platform", {}).get("architecture") == "amd64"
        ]
        if len(matches) != 1 or not re.fullmatch(r"sha256:[0-9a-f]{64}", matches[0]):
            raise ValueError("Cage runtime tag has no unique Linux AMD64 image manifest")
        raw = fetch(f"{endpoint}/{matches[0]}", headers=headers)
        if "sha256:" + hashlib.sha256(raw).hexdigest() != matches[0]:
            raise ValueError("Cage runtime manifest differs from its index descriptor")
        document = json.loads(raw)
    if "config" not in document or "layers" not in document:
        raise ValueError("Cage runtime registry response is not an image manifest")
    return f"ghcr.io/{repo}@sha256:{hashlib.sha256(raw).hexdigest()}"


def _release_profile(release: dict, image: str, provider: str, channel: str | None,
                     version: str) -> dict | None:
    tag = release.get("tag_name", "")
    if release.get("draft") or not tag.startswith(TAG_PREFIX):
        return None
    entry = json.loads(release["body"])
    profile = entry["profile"]
    if profile["wineImage"] != image:
        return None
    validate_profile(profile)
    if not matches_runner_target(profile["runnerTarget"], provider, channel, version, image):
        return None
    base = f"{DOWNLOADS}/{tag}"
    if (release.get("immutable") is not True
            or entry["schemaVersion"] != ENTRY_SCHEMA or tag != TAG_PREFIX + profile["manifestSha256"]
            or entry["publication"]["releaseTag"] != tag
            or entry["qualification"] != {"producer": "PASS", "consumer": "PASS", "publication": "PASS"}
            or not REVISION_RE.fullmatch(entry["producerRevision"])
            or not all(SHA256_RE.fullmatch(entry[field]) for field in ("dependencyLockSha256", "archiveSha256"))
            or any(profile[field] != f"{base}/{name}" for field, name in ASSETS.items())):
        raise ValueError(f"Invalid CFW producer index entry: {tag}")
    return profile


def discover_foundation(image: str, provider: str, channel: str | None, version: str) -> dict | None:
    """Prefer the most recently published exact match; older matches remain pinnable."""
    matches = []
    page = 1
    while True:
        releases = json.loads(fetch(f"{RELEASES}?per_page=100&page={page}"))
        if not isinstance(releases, list):
            raise ValueError("Invalid CFW release index response")
        for release in releases:
            profile = _release_profile(release, image, provider, channel, version)
            if profile is not None:
                matches.append((release["published_at"], release["tag_name"], profile))
        if len(releases) < 100:
            break
        page += 1
    return max(matches, key=lambda match: match[:2])[2] if matches else None
