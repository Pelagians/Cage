"""Select an exact reviewed construction from a current read-only registry audit."""
import argparse
import json
from pathlib import Path

from foundations.mono.producer import plan
from foundations.mono.qualification import construction_index
from foundations.runner_contracts import promoted_definitions


def select(family, audit=None, *, experimental=False):
    if family == "soda-experimental" and not experimental:
        raise ValueError("Experimental requires explicit opt-in")
    historical = construction_index(include_experimental=experimental)["foundations"]
    if audit is None:
        candidates = [row for row in historical if row["target"]["family"] == family]
    else:
        current, = [row for row in audit["carriers"] if row["family"] == family]
        reviewed = historical + [plan(row) for row in promoted_definitions()
                                 if row["target"]["family"] == family]
        pinned_fields = {"image", "configId", "version", "sessionContract", "platform"}
        candidates = [row for row in reviewed if row["target"]["family"] == family
                      and all(row["target"][field] == current[field] for field in pinned_fields)]
        if (len(candidates) != 1 or current["mono"]["status"] != "exact-definition-matched"
                or candidates[0]["constructionSha256"] != current["mono"]["constructionSha256"]):
            raise ValueError(f"current promoted carrier has no reviewed exact maintenance definition: {current['image']}")
    selected, = candidates
    return {"mode": "historical" if audit is None else "current-promoted",
            "family": family, "image": selected["target"]["image"],
            "configId": selected["target"]["configId"], "constructionSha256": selected["constructionSha256"],
            "qualification": "requires-private-proof-verification"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--audit", type=Path)
    mode.add_argument("--historical", action="store_true")
    parser.add_argument("--include-experimental", action="store_true")
    args = parser.parse_args()
    try:
        print(json.dumps(select(args.family, json.loads(args.audit.read_bytes()) if args.audit else None,
                                experimental=args.include_experimental), sort_keys=True))
    except (ValueError, KeyError, OSError) as exc:
        parser.exit(1, f"Mono maintenance blocked: {exc}\n")
