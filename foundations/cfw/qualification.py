"""Emit permissible construction definitions without downloading or running inputs."""
from __future__ import annotations

import argparse
import json

from foundations.cfw.identity import definitions, plan, record


def construction_index(*, include_experimental: bool = False) -> dict:
    runners = record("runners.json")
    selected = [
        plan(definition) for definition in definitions()
        if include_experimental or definition["target"]["family"] != "soda-experimental"
    ]
    return {
        "schemaVersion": "cage.cfw-construction-index/v1",
        "foundations": [{
            **entry,
            "carrierArchiveSha256": runners[entry["target"]["family"]].get("carrierArchiveSha256"),
            "qualification": {"producer": "NOT TESTED", "consumer": "NOT TESTED", "publication": "LOCAL ONLY"},
        } for entry in selected],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-experimental", action="store_true")
    args = parser.parse_args()
    print(json.dumps(construction_index(include_experimental=args.include_experimental), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
