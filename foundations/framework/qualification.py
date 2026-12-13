"""Emit permissible construction definitions without downloading or running inputs."""
from __future__ import annotations

from foundations.framework.identity import plan
from foundations.identity import definitions, runners


def construction_index(*, include_experimental: bool = False) -> dict:
    runner_records = runners()
    selected = [
        plan(definition) for definition in definitions()
        if include_experimental or definition["target"]["family"] != "soda-experimental"
    ]
    return {
        "schemaVersion": "cage.framework-construction-index/v1",
        "foundations": [{
            **entry,
            "carrierArchiveSha256": runner_records[entry["target"]["family"]].get("carrierArchiveSha256"),
            "qualification": {"producer": "NOT TESTED", "consumer": "NOT TESTED", "publication": "LOCAL ONLY"},
        } for entry in selected],
    }
