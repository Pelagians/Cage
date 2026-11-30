"""Verify the published artifact and compare release qualification without executing it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from container.oci_transport import verify_archive
from runtime.release_candidate import LOCK_SCHEMA, identity, write_json
from runtime.release_report import CFW, REQUIRED, SCHEMA


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+(?:[.-][0-9]+)+", version):
        raise ValueError("invalid numeric upstream version")
    return tuple(int(part) for part in re.split(r"[.-]", version))


def compare(current: dict, previous: dict | None) -> dict:
    if previous is None:
        return {"previousCandidate": None, "regressions": [], "cfwRegressions": [], "olderVersion": False}
    if previous["schemaVersion"] != SCHEMA or current["source"]["family"] != previous["source"]["family"]:
        raise ValueError("previous qualification record belongs to another channel")
    return {
        "previousCandidate": previous["candidateId"],
        "olderVersion": version_key(current["source"]["version"]) < version_key(previous["source"]["version"]),
        "regressions": [key for key in REQUIRED
                        if previous["capabilities"][key]["status"] == "PASS"
                        and current["capabilities"][key]["status"] != "PASS"],
        "cfwRegressions": [key for key in CFW if previous["capabilities"].get(key, {}).get("status") == "PASS"
                           and current["capabilities"][key]["status"] != "PASS"],
    }


def gate(directory: Path, revision: str) -> tuple[dict, dict]:
    definition = json.loads((directory / "candidate.json").read_text())
    report = json.loads((directory / "qualification.json").read_text())
    candidate_id = definition.pop("id")
    if (definition.get("schemaVersion") != LOCK_SCHEMA or identity(definition) != candidate_id
            or candidate_id != report["candidateId"]
            or definition["cageRevision"] != revision or report["cageRevision"] != revision
            or definition["source"] != report["source"] or definition.get("selectionKey") != report["selectionKey"]
            or report["schemaVersion"] != SCHEMA):
        raise ValueError("qualification record is not bound to this definition and checkout")
    if not eligible(report):
        raise ValueError("required runtime capabilities have not all passed")
    artifact = verify_archive(directory / "runtime.oci.tar", expected_config=report["configId"],
                              expected_sha256=report["archiveSha256"], architecture="amd64")
    if artifact["transportManifest"] != report["manifest"]:
        raise ValueError("qualification bound to a different OCI manifest")
    return {**definition, "id": candidate_id}, report


def eligible(report: dict) -> bool:
    return report["schemaVersion"] == SCHEMA and all(
        report["capabilities"][key]["status"] == "PASS" for key in REQUIRED)


def registry_manifest(reference: str) -> tuple[str, dict] | None:
    result = subprocess.run(["skopeo", "inspect", "--raw", "docker://" + reference],
                            capture_output=True, timeout=60)
    if result.returncode:
        if b"manifest unknown" in result.stderr.lower():
            return None
        raise RuntimeError(result.stderr.decode(errors="replace").strip())
    return "sha256:" + hashlib.sha256(result.stdout).hexdigest(), json.loads(result.stdout)


def publish(directory: Path, revision: str, workflow_run: str) -> None:
    definition, report = gate(directory, revision)
    source = definition["source"]
    channel_name = {"wine-development": "development", "soda": "soda"}[source["family"]]
    repository = "ghcr.io/pelagians/cage-wine"
    digest = report["manifest"]
    exact = f"{repository}@{digest}"
    candidate = f"{repository}:candidate-{definition['id']}"
    channel = f"{repository}:qualified-{channel_name}"
    old = registry_manifest(channel)
    previous = None
    if old:
        archived = directory / "previous.json"
        subprocess.run(["gh", "release", "download", "wine-oci-" + old[0].removeprefix("sha256:"),
                        "--pattern", "qualification.json", "--output", str(archived)],
                       check=True, timeout=60)
        previous = json.loads(archived.read_text())
        if previous["manifest"] != old[0]:
            raise ValueError("current channel manifest differs from previous qualification record")
    report["regressionComparison"] = comparison = compare(report, previous)
    report["publishedImage"] = exact
    report["recipeRuntime"] = {"provider": "wine", "channel": channel_name,
                               "version": source["version"], "image": exact}
    if not workflow_run.isdecimal():
        raise ValueError("invalid workflow run identifier")
    report["workflowRun"] = "https://github.com/Pelagians/Cage/actions/runs/" + workflow_run
    existing = registry_manifest(candidate)
    if existing and existing[0] != digest:
        raise ValueError("immutable candidate tag already binds another manifest")
    if existing is None:
        subprocess.run(["skopeo", "copy", "--preserve-digests", "oci-archive:" + str(directory / "runtime.oci.tar"),
                        "docker://" + candidate], check=True, timeout=900)
    installed = registry_manifest(exact)
    if not installed or installed[0] != digest or installed[1]["config"]["digest"] != report["configId"]:
        raise ValueError("registry does not serve the exact qualified config and manifest")
    write_json(directory / "qualification.json", report)
    tag = "wine-oci-" + digest.removeprefix("sha256:")
    released = subprocess.run(["gh", "release", "view", tag], capture_output=True, text=True, timeout=60)
    if released.returncode:
        if "release not found" not in released.stderr.lower():
            raise RuntimeError(released.stderr.strip())
        subprocess.run(["gh", "release", "create", tag, str(directory / "candidate.json"),
                        str(directory / "qualification.json"), "--target", revision,
                        "--title", f"{source['family']} {source['version']} qualification",
                        "--notes", f"Qualified plain Wine carrier: `{exact}`", "--latest=false", "--prerelease"],
                       check=True, timeout=120)
    if not comparison["olderVersion"] and not comparison["regressions"] and (not old or old[0] != digest):
        subprocess.run(["skopeo", "copy", "--preserve-digests", "docker://" + exact, "docker://" + channel],
                       check=True, timeout=900)
        promoted = registry_manifest(channel)
        if not promoted or promoted[0] != digest:
            raise ValueError("qualified channel did not resolve to the verified digest")


if __name__ == "__main__":
    if sys.argv[1] == "eligible":
        raise SystemExit(0 if eligible(json.loads(Path(sys.argv[2]).read_text())) else 1)
    if sys.argv[1] != "publish":
        raise SystemExit("expected publish or eligible")
    publish(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
