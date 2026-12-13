#!/usr/bin/env python3
"""Compare promoted OCI identities with installed Mono construction definitions."""
from __future__ import annotations

import argparse
import json
import os
import subprocess

from foundations.mono.qualification import construction_index
from foundations.mono.producer import plan
from foundations.runner_contracts import promoted_definitions
from runtime.catalog import CANDIDATE_CHANNELS, load_catalog, published_repository
from runtime.release_publish import channel_baseline, eligible, registry_manifest


def amd64_manifest(reference):
    resolved = registry_manifest(reference)
    if resolved is None:
        raise ValueError(f"promoted reference is missing: {reference}")
    index, raw = resolved
    repository = reference.rsplit(":", 1)[0]
    manifest = index
    if "manifests" in raw:
        children = [row["digest"] for row in raw["manifests"]
                    if row.get("platform", {}).get("os") == "linux"
                    and row.get("platform", {}).get("architecture") == "amd64"]
        if len(children) != 1:
            raise ValueError(f"{reference} does not identify exactly one Linux amd64 image")
        manifest = children[0]
        child = registry_manifest(f"{repository}@{manifest}")
        if child is None or child[0] != manifest:
            raise ValueError(f"{reference} resolved to the wrong child manifest")
        raw = child[1]
    config = raw["config"]["digest"]
    exact = f"{repository}@{manifest}"
    metadata = json.loads(subprocess.check_output(
        ["skopeo", "inspect", "--config", "docker://" + exact], timeout=60
    ))
    if (metadata["os"], metadata["architecture"]) != ("linux", "amd64"):
        raise ValueError(f"{exact} is not Linux amd64")
    labels = metadata["config"]["Labels"]
    return index, exact, config, labels


def classify(constructions, family, exact, config, version, session):
    matches = [row for row in constructions
               if row["target"]["family"] == family and row["target"]["image"] == exact
               and row["target"]["configId"] == config and row["target"]["version"] == version
               and row["target"]["sessionContract"] == session]
    if len(matches) > 1:
        raise ValueError(f"ambiguous Mono construction definition for {exact}")
    if not matches:
        return {"status": "no-exact-construction-definition"}
    # A definition is not workload evidence. The producer and lifecycle
    # receipt verifiers independently validate the corresponding private proof.
    construction = matches[0]
    return {"status": "exact-definition-matched", "constructionSha256": construction["constructionSha256"],
            "monoRuntime": construction["monoRuntime"], "runnerFilesSha256": construction["runnerFilesSha256"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--include-experimental", action="store_true")
    parser.add_argument("--family", choices=("wine", "wine-staging", *CANDIDATE_CHANNELS),
                        help="Audit a single family without depending on other channels")
    args = parser.parse_args()
    os.environ["GH_REPO"] = "Pelagians/Cage"
    providers = load_catalog()["providers"]
    baseline = construction_index(include_experimental=args.include_experimental)["foundations"]
    baseline += [plan(row) for row in promoted_definitions()
                 if args.include_experimental or row["target"]["family"] != "soda-experimental"]
    refs = [
        ("wine", f"{published_repository('wine')}:stable", providers["wine"]["versionAliases"]["stable"]),
        ("wine-staging", f"{published_repository('wine-staging')}:staging-latest",
         providers["staging"]["versionAliases"]["staging-latest"]),
        *((family, f"{published_repository(family)}:qualified-{channel}", None)
          for family, channel in CANDIDATE_CHANNELS.items()
          if args.include_experimental or family != "soda-experimental"),
    ]
    rows = []
    for family, reference, version in refs:
        if args.family and family != args.family:
            continue
        index, exact, config, labels = amd64_manifest(reference)
        source = None
        if family in CANDIDATE_CHANNELS:
            manifest, report = channel_baseline(family)
            if (report is None or exact.rsplit("@", 1)[1] != manifest or report["configId"] != config
                    or report["source"]["family"] != family or not eligible(report)):
                raise ValueError(f"{reference} disagrees with its passing plain carrier report")
            source = report["source"]
            version = source["version"]
        session = labels.get("org.pelagian.cage.session-contract")
        rows.append({"family": family, "alias": reference, "aliasManifest": index, "image": exact,
                     "configId": config, "platform": "linux/amd64", "version": version, "source": source,
                     "carrierCandidateId": labels.get("io.cage.runtime.candidate"), "sessionContract": session,
                     "mono": classify(baseline, family, exact, config, version, session)})
    if args.family and not rows:
        parser.error("Experimental requires --include-experimental")
    print(json.dumps({"carriers": rows}, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
