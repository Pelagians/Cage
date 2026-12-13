"""Verify the published artifact and compare release qualification without executing it."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

from container.oci_transport import verify_archive
from runtime.catalog import CANDIDATE_CHANNELS, published_repository
from runtime.release_candidate import LOCK_SCHEMA, identity, write_json
from runtime.release_report import REQUIRED, SCHEMA, markdown


def version_key(version: str) -> tuple[int, ...]:
    if not re.fullmatch(r"[0-9]+(?:[.-][0-9]+)+", version):
        raise ValueError("invalid numeric upstream version")
    return tuple(int(part) for part in re.split(r"[.-]", version))


def compare(current: dict, previous: dict | None) -> dict:
    if previous is None:
        return {"previousCandidate": None, "regressions": [], "olderVersion": False}
    if previous["schemaVersion"] != SCHEMA or current["source"]["family"] != previous["source"]["family"]:
        raise ValueError("previous qualification record belongs to another channel")
    return {
        "previousCandidate": previous["candidateId"],
        "olderVersion": ("version" in current["source"] and
                         version_key(current["source"]["version"]) < version_key(previous["source"]["version"])),
        "regressions": [key for key in REQUIRED
                        if previous["capabilities"][key]["status"] == "PASS"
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
    report["verifiedOCI"] = artifact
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


def published_report(manifest: str) -> dict:
    archived = subprocess.check_output(
        ["gh", "release", "download", "wine-oci-" + manifest.removeprefix("sha256:"),
         "--pattern", "qualification.json", "--output", "-"], timeout=60,
    )
    return json.loads(archived)


def channel_baseline(family: str) -> tuple[str | None, dict | None]:
    old = registry_manifest(f"{published_repository(family)}:qualified-{CANDIDATE_CHANNELS[family]}")
    if not old:
        return None, None
    previous = published_report(old[0])
    if (previous["manifest"] != old[0] or previous["configId"] != old[1]["config"]["digest"]
            or previous["source"]["family"] != family or not eligible(previous)):
        raise ValueError("current channel manifest differs from previous qualification record")
    return old[0], previous


def publish(directory: Path, revision: str, workflow_run: str) -> None:
    definition, report = gate(directory, revision)
    source = definition["source"]
    family = source["family"]
    channel_name = CANDIDATE_CHANNELS[family]
    repository = published_repository(family)
    digest = report["manifest"]
    exact = f"{repository}@{digest}"
    candidate = f"{repository}:candidate-{definition['id'][:24]}-{digest.removeprefix('sha256:')}"
    _, previous = channel_baseline(family)
    report["regressionComparison"] = compare(report, previous)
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
    if (not installed or installed[0] != digest or installed[1]["config"]["digest"] != report["configId"]
            or [(layer["digest"], layer["size"]) for layer in installed[1]["layers"]]
            != [(layer["digest"], layer["bytes"]) for layer in report["verifiedOCI"]["layers"]]):
        raise ValueError("registry does not serve the exact qualified manifest, config and layers")
    write_json(directory / "oci.json", report.pop("verifiedOCI"))
    write_json(directory / "qualification.json", report)
    (directory / "qualification.md").write_text(markdown(report), encoding="utf-8")
    tag = "wine-oci-" + digest.removeprefix("sha256:")
    released = subprocess.run(["gh", "release", "view", tag], capture_output=True, text=True, timeout=60)
    if released.returncode:
        if "release not found" not in released.stderr.lower():
            raise RuntimeError(released.stderr.strip())
        subprocess.run(["gh", "release", "create", tag, str(directory / "candidate.json"),
                        str(directory / "qualification.json"), str(directory / "qualification.md"),
                        str(directory / "oci.json"), "--target", revision,
                        "--title", f"{source['family']} {source['version']} qualification",
                        "--notes", f"Qualified plain Wine carrier: `{exact}`", "--latest=false", "--prerelease"],
                       check=True, timeout=120)
    else:
        prior_record = published_report(digest)
        # Existing records describe their original publication location.
        if not eligible(prior_record) or any(
                prior_record[key] != report[key] for key in ("manifest", "configId", "candidateId", "source")):
            raise ValueError("published qualification record does not bind the candidate")


def promote(directory: Path, revision: str) -> None:
    report = json.loads((directory / "qualification.json").read_text())
    receipt = json.loads((directory / "acquisition.json").read_text())
    if (not eligible(report) or report["cageRevision"] != revision
            or receipt != {"candidateId": report["candidateId"], "manifest": report["manifest"],
                           "configId": report["configId"], "status": "PASS"}):
        raise ValueError("publication lacks an exact clean-store acquisition receipt")
    digest = report["manifest"]
    family = report["source"]["family"]
    repository = published_repository(family)
    exact = f"{repository}@{digest}"
    if report["publishedImage"] != exact:
        raise ValueError("qualification report does not bind the public image")
    live = registry_manifest(exact)
    if not live or live[0] != digest or live[1]["config"]["digest"] != report["configId"]:
        raise ValueError("exact candidate no longer resolves in the registry")
    old, previous = channel_baseline(family)
    comparison = compare(report, previous)
    if not comparison["olderVersion"] and not comparison["regressions"] and old != digest:
        channel = f"{repository}:qualified-{CANDIDATE_CHANNELS[family]}"
        subprocess.run(["skopeo", "copy", "--preserve-digests", "docker://" + exact, "docker://" + channel],
                       check=True, timeout=900)
        promoted = registry_manifest(channel)
        if not promoted or promoted[0] != digest:
            raise ValueError("qualified channel did not resolve to the verified digest")
    tag = "wine-oci-" + digest.removeprefix("sha256:")
    release = json.loads(subprocess.check_output(
        ["gh", "release", "view", tag, "--json", "assets"], timeout=60,
    ))
    if not any(asset["name"] == "acquisition.json" for asset in release["assets"]):
        subprocess.run(["gh", "release", "upload", tag, str(directory / "acquisition.json")],
                       check=True, timeout=120)


if __name__ == "__main__":
    if sys.argv[1] == "eligible":
        raise SystemExit(0 if eligible(json.loads(Path(sys.argv[2]).read_text())) else 1)
    if sys.argv[1] == "compare":
        path = Path(sys.argv[2])
        record = json.loads(path.read_text())
        try:
            _, baseline = channel_baseline(record["source"]["family"])
            record["regressionComparison"] = compare(record, baseline)
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
            print(f"Could not read previous qualified channel record: {error}", file=sys.stderr)
            record["regressionComparison"] = {"status": "INFRASTRUCTURE FAILURE"}
        write_json(path, record)
        raise SystemExit(0)
    if sys.argv[1] == "promote":
        promote(Path(sys.argv[2]), sys.argv[3])
        raise SystemExit(0)
    if sys.argv[1] != "publish":
        raise SystemExit("expected publish or eligible")
    publish(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
