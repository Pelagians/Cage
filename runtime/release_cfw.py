"""Verify CFW's producer records and create the Cage consumer fixture."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

from core.chocolatey.assets.runtime_artifact import validate_records
from core.manifest import Manifest
from runtime.release_candidate import ROOT, digest, identity, write_json
from runtime.release_report import CFW, SCHEMA, empty_capabilities, outcome


PROOFS = {
    "cfwPowerShell": ("pwsh", "prePwshPolicy"),
    "cfwSynchroX86": ("synchroX86",),
    "cfwSynchroX64": ("synchroX64",),
    "cfwChocolatey": ("chocolatey", "chocolateyLifecycle"),
    "cfwFoundation": ("preparedFinalizer", "featurePolicy", "installer", "wineIdentity", "pathConversions"),
}


def write_target(candidate: Path) -> None:
    report = json.loads((candidate / "qualification.json").read_text())
    source = report["source"]
    version = source["version"]
    family = source["family"]
    compatibility = {"wine-development": "winehq", "soda": "bottles", "soda-experimental": "bottles"}[family]
    write_json(candidate / "evidence/cfw-runner-target.json", {
        "schemaVersion": "cfw.runner-target/v1", "family": family, "version": version,
        "wineVersion": version.split("-", 1)[0], "sourceRevision": source["sourceRevision"],
        "candidateId": report["candidateId"], "image": "ghcr.io/pelagians/cage-wine@" + report["manifest"],
        "configId": report["configId"], "platform": source["platform"], "windowsArchitectures": ["pe32", "amd64"],
        "prefixArchitecture": "win64", "loaderMode": "split-unix", "sessionContract": "cage.selkies-wayland/v1",
        "profile": compatibility,
    })


def stage_baseline(candidate: Path, target_path: Path, cage_revision: str, key: str | None = None) -> None:
    target = json.loads(target_path.read_text())
    source = {key: target[key] for key in ("family", "version", "platform", "sourceRevision")}
    report = {
        "schemaVersion": SCHEMA, "source": source, "cageRevision": cage_revision,
        "candidateId": target["candidateId"], "manifest": target["image"].split("@")[1],
        "configId": target["configId"], "capabilities": empty_capabilities(),
    }
    if key:
        report["cfwQualificationKey"] = key
    write_json(candidate / "qualification.json", report)
    write_json(candidate / "evidence/cfw-runner-target.json", target)


def maintenance_key(target_path: Path, cfw: Path, cage_revision: str) -> str:
    target = json.loads(target_path.read_text())
    cfw_revision = subprocess.check_output(["git", "-C", str(cfw), "rev-parse", "HEAD"],
                                           text=True, timeout=10).strip()
    paths = (
        "core", "artifact", "builder", "runtime", "cage", "pyproject.toml",
        "tests/fixtures/cage-cfw-7zip.cage.json", "container/runtimes/candidate/qualify-cfw.sh",
        ".github/workflows/qualify-cfw-foundation.yml",
    )
    tree = subprocess.check_output(["git", "-C", str(ROOT), "ls-tree", "-r", cage_revision, "--", *paths],
                                   text=True, timeout=10)
    return identity({"target": target, "producerRevision": cfw_revision, "consumerInputs": tree,
                     "contractSha256": digest(cfw / "compat/contract.json"),
                     "dependencyLockSha256": digest(cfw / "compat/runtime-inputs.json")})


def fixture(candidate: Path, producer: Path, revision: str) -> None:
    report = json.loads((candidate / "qualification.json").read_text())
    produced_manifest = producer / "cfw-runtime-manifest.json"
    produced_evidence = producer / "runtime.json"
    manifest = json.loads(produced_manifest.read_text())
    evidence = json.loads(produced_evidence.read_text())
    family = report["source"]["family"]
    version = report["source"]["version"]
    staging = family == "wine-staging"
    repository = "ghcr.io/pelagians/cage-wine-staging" if staging else "ghcr.io/pelagians/cage-wine"
    image = f"{repository}@{report['manifest']}"
    wine_version = f"wine-{version}"
    runner_profile = {}
    if manifest["schemaVersion"] == "cfw.prepared-runtime-manifest/v2":
        target = manifest["runnerBinding"]["target"]
        if (target["family"] != family or target["version"] != version or target["image"] != image
                or target["configId"] != report["configId"]
                or target["sourceRevision"] != report["source"].get("sourceRevision")
                or target["candidateId"] != report.get("candidateId")):
            raise ValueError("CFW runner binding does not match this Cage qualification")
        wine_version = manifest["runnerBinding"]["observed"]["wineVersion"]
        runner_profile = {"runnerTarget": target, "runnerBindingSha256": manifest["runnerBindingSha256"]}
    cache = candidate / "evidence/cfw-module-cache"
    cache.mkdir()
    names = {
        "url": "cfw-runtime-prefix.tar.gz",
        "evidenceUrl": produced_evidence.name,
        "manifestUrl": produced_manifest.name,
    }
    profile = {
        "id": manifest["runtimeId"], "manifestSha256": digest(produced_manifest),
        "wineImage": image, "wineVersions": [wine_version], "environment": {"WINEDLLOVERRIDES": ""},
        "sessionContract": "cage.selkies-wayland/v1",
        **runner_profile,
        **{key: f"file:///opt/cage-module-cache/{value}" for key, value in names.items()},
    }
    validate_records(profile, manifest, evidence, wine_version, image)
    required = {proof for names in PROOFS.values() for proof in names}
    if not required <= set(manifest["requiredProofs"]) or manifest["sourceRevision"] != revision:
        raise ValueError("CFW did not provide all expected proofs from the selected producer revision")
    archive = producer / "cfw-runtime-prefix.tar.gz"
    archive_binding = manifest["archive"]
    evidence_binding = manifest["runtimeEvidence"]
    if (archive.name != archive_binding["filename"] or archive.stat().st_size != archive_binding["bytes"]
            or digest(archive) != archive_binding["sha256"] or digest(produced_evidence) != evidence_binding["sha256"]
            or produced_evidence.name != evidence_binding["filename"]):
        raise ValueError("CFW artifacts differ from the prepared foundation manifest")
    for filename in names.values():
        os.link(producer / filename, cache / filename)
    recipe = json.loads((ROOT / "tests/fixtures/cage-cfw-7zip.cage.json").read_text())
    channel = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}.get(family)
    recipe["runtime"] = {"provider": "staging" if staging else "wine", "version": version, "image": image}
    if channel:
        recipe["runtime"]["channel"] = channel
    recipe["modules"][0]["install"]["runtimeArtifact"] = profile
    if runner_profile:
        # Query the producer's persisted policy from the application. CFW
        # recipes intentionally cannot overlay registry modules on a foundation.
        key = r"HKCU\Software\Wine\DllOverrides"
        script = recipe["modules"][1]["mappings"][0]
        command = (
            f'reg query "{key}" /v mscoree | '
            'findstr /r /c:"mscoree *REG_SZ *native *$" >NUL || exit /b 53\r\n'
        )
        script["content"] = script["content"].replace("@echo off\r\n", "@echo off\r\n" + command, 1)
    Manifest.from_dict(recipe)
    write_json(candidate / "evidence/cfw-7zip.cage.json", recipe)
    for capability, proofs in PROOFS.items():
        report["capabilities"][capability] = outcome("PASS", "CFW", "Verified " + ", ".join(proofs))
    report["cfwProducer"] = {"revision": revision, "archiveSha256": archive_binding["sha256"],
                             "manifestSha256": profile["manifestSha256"], "evidenceSha256": evidence_binding["sha256"]}
    managed = candidate / "evidence/cfw-managed/observations/observations.json"
    if managed.is_file():
        report["cfwManagedProofs"] = json.loads(managed.read_text())
    write_json(candidate / "qualification.json", report)


def record(candidate: Path, stage: str, status: str, detail: str, revision: str | None = None) -> None:
    path = candidate / "qualification.json"
    report = json.loads(path.read_text())
    report["capabilities"]["cfw"] = outcome(status, "CFW", detail)
    if status == "UNSUPPORTED":
        for capability in CFW:
            report["capabilities"][capability] = outcome(status, "CFW", detail)
    if stage == "application":
        report["capabilities"]["cfwApplication"] = outcome(status, "Cage", detail)
    if stage == "producer" and revision:
        stages = candidate / "evidence/cfw-producer/logs/build-stages.log"
        if (status == "FAIL" and stages.is_file() and stages.stat().st_size <= 65_536
                and any(line.startswith("[cfw] ERROR stage=package-runtime ") for line in stages.read_text().splitlines())):
            report["capabilities"]["cfwFoundation"] = outcome("FAIL", "CFW", "Producer failed to package the prepared prefix")
        proof_path = candidate / "evidence/cfw-producer/runtime.json"
        if proof_path.is_file() and proof_path.stat().st_size <= 1024**2:
            evidence = json.loads(proof_path.read_text())
            wine = evidence.get("wine", {})
            if (evidence.get("schemaVersion") == "cfw.runtime-build/v2"
                    and evidence.get("sourceRevision") == revision
                    and wine.get("image") == "ghcr.io/pelagians/cage-wine@" + report["manifest"]
                    and wine.get("version") == "wine-" + report["source"]["version"]):
                checks = evidence.get("checks", {})
                for capability, keys in PROOFS.items():
                    if all(type(checks.get(key)) is bool for key in keys):
                        passed = all(checks[key] for key in keys)
                        # A finalizer alone does not prove a packaged, verified foundation.
                        if capability != "cfwFoundation" or not passed:
                            report["capabilities"][capability] = outcome(
                                "PASS" if passed else "FAIL", "CFW", "Producer observations: " + ", ".join(keys))
    write_json(path, report)


if __name__ == "__main__":
    directory = Path(sys.argv[2])
    if sys.argv[1] == "fixture":
        fixture(directory, Path(sys.argv[3]), sys.argv[4])
    elif sys.argv[1] == "target":
        write_target(directory)
    elif sys.argv[1] == "baseline":
        stage_baseline(directory, Path(sys.argv[3]), sys.argv[4], os.environ.get("CFW_QUALIFICATION_KEY"))
    elif sys.argv[1] == "maintenance-key":
        print(maintenance_key(directory, Path(sys.argv[3]), sys.argv[4]))
    else:
        record(directory, *sys.argv[3:])
