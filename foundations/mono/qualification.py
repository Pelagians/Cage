"""Report independently keyed Mono construction candidates, without producing or publishing them."""
from __future__ import annotations

import argparse
import json

from foundations.identity import definitions
from foundations.mono.producer import plan
from foundations.runner_contracts import current_definitions, promoted_definitions


def construction_index(*, include_experimental: bool = False, exact_image: str | None = None) -> dict:
    if exact_image is None:
        candidates = current_definitions()
    else:
        candidates = [row for row in definitions() + promoted_definitions()
                      if row["target"]["image"] == exact_image]
    return {
        "schemaVersion": "cage.mono-chocolatey-construction-index/v1",
        "foundations": [plan(item) for item in candidates
                        if include_experimental or item["target"]["family"] != "soda-experimental"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-experimental", action="store_true")
    args = parser.parse_args()
    print(json.dumps(construction_index(include_experimental=args.include_experimental), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
