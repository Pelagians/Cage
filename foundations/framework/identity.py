"""Exact native .NET Framework construction definition."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from foundations import identity, synchro
from foundations.identity import canonical, digest

ASSETS = Path(__file__).resolve().parent


def record(name: str) -> dict:
    return json.loads((ASSETS / name).read_bytes())


def plan(definition: dict) -> dict:
    from core.chocolatey import asset_sha256

    sources = {
        name.name: digest(name) for name in sorted(ASSETS.iterdir())
        if name.is_file() and name.suffix in {".py", ".ps1", ".sh", ".cs"}
    }
    for name in ("cache.py", "identity.py", "producer.py", "service.py", "synchro.py"):
        sources["shared/" + name] = digest(identity.ASSETS / name)
    for name in ("runtime_artifact.py", "cage-chocolatey-smoke.0.1.0.nupkg", "fetch-verified.sh"):
        sources["consumer/" + name] = asset_sha256(name)
    lock = record("inputs.json")
    lock["inputs"].update(synchro.dependencies())
    construction = {
        "schemaVersion": "cage.foundation-construction/v1", **definition,
        "implementation": record("contract.json")["implementation"],
        "sourceSha256": hashlib.sha256(canonical(sources)).hexdigest(),
        "contractSha256": digest(ASSETS / "contract.json"),
        "dependencyLockSha256": hashlib.sha256(canonical(lock)).hexdigest(),
    }
    return {
        **construction, "constructionSha256": hashlib.sha256(canonical(construction)).hexdigest(),
        "requiredProofs": record("contract.json")["requiredProofs"],
        "dependencies": lock["inputs"],
    }
