"""Build a conservative, capability-level result from executable release evidence."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

from runtime.release_candidate import digest, write_json
from runtime.release_discovery import CAPABILITIES


SCHEMA = "cage.runtime-qualification/v1"
CORE = ("coreExecution", "pe32", "amd64", "filesystem", "persistence", "receipts", "isolation", "lifecycle")
CFW = ("cfw", "cfwPowerShell", "cfwSynchroX86", "cfwSynchroX64", "cfwChocolatey",
       "cfwFoundation", "cfwApplication")
GRAPHICS = {
    "graphicsStartup": "Shell sockets and decoded viewer frames",
    "graphicsReadiness": "Live Notepad view and strict Shell geometry check",
    "graphicsInteraction": "Streamed Ctrl+O and Escape open and dismiss Notepad's file dialog",
    "graphicsShutdown": "Bounded engine stop and clean Shell shutdown evidence",
}
REQUIRED = ("build", "oci", *CORE, "mono")


def markdown(report: dict) -> str:
    def cell(value: object) -> str:
        return re.sub(r"\s+", " ", str(value)).replace("|", "\\|").replace("<", "&lt;").replace(">", "&gt;")

    source = report["source"]
    title = f"# {cell(source['family'])} {cell(source.get('version', ''))} qualification"
    lines = [title.rstrip(), "", "| Capability | Status | Owner | Evidence |", "|---|---|---|---|"]
    for name, result in sorted(report["capabilities"].items()):
        lines.append("| " + " | ".join(cell(value) for value in
                                       (name, result["status"], result["owner"], result["detail"])) + " |")
    for field in ("cageRevision", "candidateId", "manifest", "configId", "archiveSha256", "publishedImage"):
        if report.get(field):
            lines.extend(("", f"**{field}:** `{cell(report[field])}`"))
    comparison = report.get("regressionComparison")
    if comparison and "regressions" in comparison:
        lines.extend(("", "Required regressions: " + (", ".join(comparison["regressions"]) or "none"),
                      "CFW regressions: " + (", ".join(comparison["cfwRegressions"]) or "none")))
    return "\n".join(lines) + "\n"


def outcome(status: str, owner: str, detail: str) -> dict:
    return {"status": status, "owner": owner, "detail": detail}


def empty_capabilities() -> dict:
    capabilities = {key: outcome("NOT TESTED", "Cage", "No independent evidence in this run")
                    for key in (*CAPABILITIES, *REQUIRED, *CFW, *GRAPHICS)}
    for key in CFW:
        capabilities[key] = outcome("NOT TESTED", "CFW", "Requires separate producer qualification")
    for key, detail in GRAPHICS.items():
        capabilities[key] = outcome("NOT TESTED", "Pelagian Shell / Cage", detail)
    return capabilities


def build_failure(directory: Path, family: str, revision: str, stage: str) -> dict:
    capabilities = empty_capabilities()
    definition = directory / "candidate.json"
    inputs = json.loads(definition.read_text()) if definition.is_file() else {}
    if stage == "qualification-worker" and (directory / "oci.json").is_file():
        capabilities["build"] = outcome("PASS", "Cage", "Carrier built and exported before qualification")
        capabilities["coreExecution"] = outcome("INFRASTRUCTURE FAILURE", "Cage", "Qualification worker produced no result")
    else:
        status = "INFRASTRUCTURE FAILURE" if stage != "build-carrier" else "FAIL"
        capabilities["build"] = outcome(status, "Cage", f"Stopped in {stage}; see this workflow's build evidence")
    return {"schemaVersion": SCHEMA, "cageRevision": revision, "candidateId": inputs.get("id"),
            "source": inputs.get("source", {"family": family}), "capabilities": capabilities}


def report(directory: Path, oci_code: int, core_code: int, mono_code: int) -> dict:
    definition = json.loads((directory / "candidate.json").read_text())
    transport = json.loads((directory / "oci.json").read_text())
    capabilities = empty_capabilities()
    capabilities["build"] = outcome("PASS", "Cage", "Offline closure installed and carrier exported")
    if oci_code == 0:
        capabilities["oci"] = outcome("PASS", "Cage", "Exact config, manifest and layers loaded in an empty store")
        if core_code == 0:
            for key in CORE:
                capabilities[key] = outcome("PASS", "Cage", "Public smoke-core-runtime fixture")
        else:
            capabilities["coreExecution"] = outcome("FAIL", "Cage", f"Core fixture exit {core_code}; see core.log")
        if mono_code == 127:
            capabilities["mono"] = outcome("INFRASTRUCTURE FAILURE", "Cage", "Managed fixture compiler unavailable")
        elif mono_code == 0:
            capabilities["mono"] = outcome("PASS", "Wine", "Offline Wineboot installed Mono and executed managed code")
        else:
            capabilities["mono"] = outcome("FAIL", "Wine", f"Mono fixture exit {mono_code}; see mono.log")
    else:
        status = "FAIL" if oci_code == 65 else "INFRASTRUCTURE FAILURE"
        capabilities["oci"] = outcome(status, "Cage", f"Clean-store transport failed ({oci_code})")
    result = {
        "schemaVersion": SCHEMA, "candidateId": definition["id"], "source": definition["source"],
        "cageRevision": definition["cageRevision"], "selectionKey": definition.get("selectionKey"),
        "configId": transport["configId"],
        "manifest": transport["transportManifest"], "archiveSha256": transport["archiveSha256"],
        "capabilities": capabilities,
    }
    if mono_code == 0:
        result["managedReceiptSha256"] = digest(directory / "evidence/mono/managed.txt")
    return result


if __name__ == "__main__":
    if sys.argv[1] == "markdown":
        print(markdown(json.loads(Path(sys.argv[2]).read_text())), end="")
        raise SystemExit(0)
    if sys.argv[1] == "graphics":
        path = Path(sys.argv[2])
        result = json.loads(path.read_text())
        evidence = Path(sys.argv[3])
        if evidence.is_file():
            for phase, status in (line.split("\t") for line in evidence.read_text().splitlines()):
                if phase not in GRAPHICS or status not in {"PASS", "FAIL"}:
                    raise ValueError("unrecognized graphics observation")
                result["capabilities"][phase] = outcome(status, "Pelagian Shell / Cage", GRAPHICS[phase])
        write_json(path, result)
        raise SystemExit(0)
    if sys.argv[1] == "failure":
        directory = Path(sys.argv[2])
        result = build_failure(directory, *sys.argv[3:])
    else:
        directory = Path(sys.argv[1])
        result = report(directory, *(int(code) for code in sys.argv[2:]))
    write_json(directory / "qualification.json", result)
