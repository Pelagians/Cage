"""Validate and stage exact carrier bytes from a reviewed CFW qualification."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from runtime.release_candidate import write_json
from runtime.release_publish import CHANNELS, REPOSITORY, gate

RUN = "46625643730"
REVISION = "81b4ecca9b1f3f886d547c51bcfc39b0311bbc8b"
REVIEWED = {
    "wine-development": ("a6dbacb9e9833b0bcce702696536bf7cb9786022fe913c1f3be52c0b999c5882", 15479317094, 15481443281),
    "soda": ("cec15a850f8e3242d3418f6a2c7c8af8a9efaa3cbe554fab59e6e1ccf87243c5", 15476752982, 15480153161),
    "soda-experimental": ("4faca737bac7b46c22ef309a6b2b4934597c5f7475c40921abede0ae3e3edff2", 15479217908, 15479678710),
}


def stage(carrier: Path, evidence: Path, family: str) -> None:
    digest, _, _ = REVIEWED[family]
    report_path = carrier / "qualification.json"
    report_path.write_bytes((evidence / "qualification.json").read_bytes())
    definition, report = gate(carrier, REVISION)
    image = f"{REPOSITORY}@sha256:{digest}"
    profile = json.loads((evidence / "evidence/cfw-7zip.cage.json").read_bytes())["modules"][0]["install"]["runtimeArtifact"]
    target = profile["runnerTarget"]
    if (family != report["source"]["family"] or report["manifest"] != f"sha256:{digest}"
            or any(report["capabilities"][key]["status"] != "PASS" for key in ("cfw", "cfwApplication"))
            or profile["manifestSha256"] != report["cfwProducer"]["manifestSha256"]
            or target["image"] != image or target["configId"] != report["configId"]
            or target["candidateId"] != definition["id"]):
        raise ValueError("carrier does not bind the passing CFW foundation")
    report["publishedImage"] = image
    report["recipeRuntime"] = {"provider": "wine", "channel": CHANNELS[family], "image": image,
                               "version": report["source"]["version"]}
    write_json(carrier / "oci.json", report.pop("verifiedOCI"))
    write_json(report_path, report)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("inputs", "stage"))
    parser.add_argument("family", choices=REVIEWED)
    parser.add_argument("paths", nargs="*", type=Path)
    args = parser.parse_args()
    if args.operation == "inputs":
        digest, carrier, report = REVIEWED[args.family]
        print(f"{RUN} {REVISION} {digest} {carrier} {report}")
    else:
        stage(*args.paths, args.family)


if __name__ == "__main__":
    main()
