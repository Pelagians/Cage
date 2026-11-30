"""Build a conservative, capability-level result from executable release evidence."""
from __future__ import annotations

import json
from pathlib import Path
import sys

from runtime.release_candidate import write_json
from runtime.release_discovery import CAPABILITIES


SCHEMA = "cage.runtime-qualification/v1"
CORE = ("coreExecution", "pe32", "amd64", "filesystem", "persistence", "receipts", "isolation", "lifecycle")
CFW = ("cfw", "cfwPowerShell", "cfwSynchroX86", "cfwSynchroX64", "cfwChocolatey",
       "cfwFoundation", "cfwApplication")
REQUIRED = ("build", "oci", *CORE, "mono")


def outcome(status: str, owner: str, detail: str) -> dict:
    return {"status": status, "owner": owner, "detail": detail}


def report(directory: Path, oci_code: int, core_code: int, mono_code: int) -> dict:
    definition = json.loads((directory / "candidate.json").read_text())
    transport = json.loads((directory / "oci.json").read_text())
    capabilities = {key: outcome("NOT TESTED", "Cage", "No independent evidence in this run")
                    for key in (*CAPABILITIES, *REQUIRED, *CFW)}
    for key in CFW:
        capabilities[key] = outcome("NOT TESTED", "CFW", "Requires separate producer qualification")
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
        capabilities["oci"] = outcome("INFRASTRUCTURE FAILURE", "Cage", f"Clean-store transport failed ({oci_code})")
    return {
        "schemaVersion": SCHEMA, "candidateId": definition["id"], "source": definition["source"],
        "cageRevision": definition["cageRevision"], "selectionKey": definition.get("selectionKey"),
        "configId": transport["configId"],
        "manifest": transport["transportManifest"], "archiveSha256": transport["archiveSha256"],
        "capabilities": capabilities,
    }


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    write_json(directory / "qualification.json", report(directory, *(int(code) for code in sys.argv[2:])))
