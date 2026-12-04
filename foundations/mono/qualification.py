"""Report independently keyed Mono construction candidates, without producing or publishing them."""
from __future__ import annotations

import argparse
import json

from foundations.cfw.identity import definitions
from foundations.mono.producer import plan


def construction_index(*, include_experimental: bool = False) -> dict:
    return {
        "schemaVersion": "cage.mono-chocolatey-construction-index/v1",
        "foundations": [plan(item) for item in definitions()
                        if include_experimental or item["target"]["family"] != "soda-experimental"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-experimental", action="store_true")
    args = parser.parse_args()
    print(json.dumps(construction_index(include_experimental=args.include_experimental), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
