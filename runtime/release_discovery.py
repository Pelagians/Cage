"""Discover immutable source identities without making a runtime selectable."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess

from runtime.catalog import load_catalog


SCHEMA = "cage.runtime-discovery/v1"
CAPABILITIES = ("coreExecution", "installers", "hostedGraphics", "nativeGraphics", "oci",
                "flatpak", "appimage", "macosApp", "pe32", "amd64", "persistence", "migrations")
_IDENTITY = re.compile(r"[0-9a-f]{40}\Z")


def _tags(output: str) -> dict[str, tuple[str, str]]:
    refs = {}
    for line in output.splitlines():
        digest, sep, ref = line.partition("\t")
        if not sep or not _IDENTITY.fullmatch(digest) or not ref.startswith("refs/tags/"):
            raise ValueError("invalid upstream git tag listing")
        if ref in refs and refs[ref] != digest:
            raise ValueError("upstream tag listing contains conflicting object identities")
        refs[ref] = digest
    return {ref[10:]: (identity, refs.get(ref + "^{}", identity))
            for ref, identity in refs.items() if not ref.endswith("^{}")}


def discover(*, family: str | None = None, previous: Path | None = None, limit: int = 3,
             paired_platform: str | None = None) -> dict:
    if not 1 <= limit <= 20:
        raise ValueError("release discovery limit must be between 1 and 20 per family")
    catalog = load_catalog()
    sources = catalog["releaseSources"]
    if family and family not in sources:
        raise ValueError(f"unknown monitored runtime family: {family}")
    if paired_platform is not None and (family != "soda" or paired_platform not in sources["soda"]["paired"]["assets"]):
        raise ValueError("unsupported paired release platform")
    known = {}
    if previous:
        if previous.stat().st_size > 8 * 1024**2:
            raise ValueError("previous discovery record is oversized")
        existing = json.loads(previous.read_text(encoding="utf-8"))
        if existing["schemaVersion"] != SCHEMA:
            raise ValueError("unsupported previous runtime discovery schema")
        known = existing["observedTags"]
    observed = dict(known)
    candidates = []
    listings = {}
    for name, policy in sources.items():
        if family and name != family:
            continue
        repository = policy["repository"]
        if repository not in listings:
            output = subprocess.check_output(["git", "ls-remote", "--tags", "--", repository],
                                             text=True, timeout=50)
            listings[repository] = _tags(output)
        missing = [key for key in known if key.startswith(name + "/")
                   and key.split("/", 1)[1] not in listings[repository]]
        if missing:
            raise ValueError(f"previously observed upstream tag disappeared: {sorted(missing)[0]}")
        versions = []
        excluded = catalog["providers"].get(policy.get("excludeProviderVersions"), {}).get("versions", {})
        for tag, (tag_object, revision) in listings[repository].items():
            match = re.fullmatch(policy["tags"], tag, flags=re.ASCII)
            if not match:
                continue
            if paired_platform is not None:
                pin = policy["paired"]
                if tag != pin["tag"]:
                    continue
                if tag_object != pin["revision"] or revision != pin["revision"]:
                    raise ValueError("paired Soda tag moved")
            version = match[1]
            key = f"{name}/{tag}"
            identity = {"repository": repository, "tagObject": tag_object, "sourceRevision": revision}
            if key in known and known[key] != identity:
                raise ValueError(f"upstream tag identity changed: {key}")
            observed[key] = identity
            if version not in excluded:
                versions.append((tuple(int(part) for part in re.split(r"[.-]", version)), tag, version, identity))
        if not versions:
            raise ValueError(f"upstream returned no uncatalogued releases for {name}")
        for _, tag, version, identity in sorted(versions, reverse=True)[:limit]:
            key = [name, version, identity]
            if paired_platform is not None:
                key.append(paired_platform)
            digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
            candidates.append({
                "id": f"{name}-{version}-{digest[:20]}",
                "family": name, "version": version, "tag": tag, **identity,
                "platform": paired_platform or policy["platform"], "backend": policy["backend"],
                "identityLevel": "observed-git-object",
                "capabilities": dict.fromkeys(CAPABILITIES, "NOT TESTED"),
            })
    return {"schemaVersion": SCHEMA, "observedTags": observed, "candidates": candidates}
