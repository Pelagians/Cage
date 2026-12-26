"""Discover and qualify Direct3D releases without executing publisher setup scripts."""
from __future__ import annotations

import argparse
from dataclasses import asdict, replace
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from builder.direct3d import dlls
from core.modules.direct3d import CATALOG, RELEASES, Release
from runtime.release_candidate import fetch, identity, uploaded_asset, write_json
from runtime.release_discovery import _tags

REPOSITORY = "Pelagians/Cage"
SOURCES = {
    "dxvk": ("doitsujin/dxvk", "tar.gz"),
    "vkd3d-proton": ("HansKristian-Work/vkd3d-proton", "tar.zst"),
}
MAX_ARCHIVE = 64 * 1024**2


def api(endpoint, **body):
    args = ["gh", "api", endpoint]
    if body:
        args += ["--method", "POST", "--input", "-"]
    return json.loads(subprocess.check_output(args, input=json.dumps(body) if body else None,
                                              text=True, timeout=60))


def version_key(version):
    if not re.fullmatch(r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){1,2}", version):
        raise ValueError("expected a stable numeric release version")
    major, minor, *patch = map(int, version.split("."))
    return major, minor, patch[0] if patch else 0


def latest(project):
    repository, suffix = SOURCES[project]
    release = api(f"repos/{repository}/releases/latest")
    tag = release["tag_name"]
    if release["draft"] is not False or release["prerelease"] is not False or not tag.startswith("v"):
        raise ValueError(f"unexpected {project} release channel")
    version = tag[1:]
    current = RELEASES[project]
    if version != current.version and version_key(version) <= version_key(current.version):
        raise ValueError(f"refusing ambiguous or older {project} release")
    asset = uploaded_asset(release, repository, tag, f"{project}-{version}.{suffix}")
    if type(asset["size"]) is not int or not 0 < asset["size"] <= MAX_ARCHIVE:
        raise ValueError("invalid release archive size")
    tags = subprocess.check_output(["git", "ls-remote", "--tags", "--", f"https://github.com/{repository}.git",
                                    f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], text=True, timeout=60)
    tag_object, revision = _tags(tags)[tag]
    result = Release(version, asset["browser_download_url"], asset["size"], asset["digest"][7:],
                     {}, tag_object, revision)
    if version == current.version and result != replace(current, files={}):
        raise ValueError(f"upstream {project} tag or archive changed under the same version")
    return result


def inspect(project, release):
    with tempfile.TemporaryDirectory() as root:
        archive = Path(root) / "release"
        fetch(release.url, archive, limit=MAX_ARCHIVE, size=release.size, sha256=release.sha256)
        members = RELEASES[project].files
        hashes = {name: hashlib.sha256(data).hexdigest()
                  for name, data in dlls(archive.read_bytes(), project, release, members)}
    return replace(release, files=hashes)


def branch_for(pair):
    return "automation/direct3d-" + identity(pair)[:24]


def already_proposed(pair):
    branch = branch_for(pair)
    return bool(api(f"repos/{REPOSITORY}/pulls?state=all&head=Pelagians:{branch}&base=main"))


def discover(*, rehearsal=False):
    pair = {}
    changed = False
    for project, current in RELEASES.items():
        source = latest(project)
        print(f"{project} {current.version} -> {source.version} at {source.revision} ({source.sha256})")
        new = source.version != current.version
        candidate = inspect(project, source) if new or rehearsal else current
        if not new and candidate != current:
            raise ValueError(f"installed {project} catalog differs from upstream DLLs")
        changed |= new
        pair[project] = asdict(candidate)
    if not rehearsal and (not changed or already_proposed(pair)):
        print("No new release pair to propose.")
        return None
    return pair


def catalog_for(pair, *, recheck=False):
    """Only allow new rows with the same DLL layout. Never replace a reviewed pin."""
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    if pair.keys() != SOURCES.keys():
        raise ValueError("incomplete release pair")
    for project, row in pair.items():
        candidate = Release(**row)
        if recheck and latest(project) != replace(candidate, files={}):
            raise ValueError(f"{project} release changed during qualification")
        current = RELEASES[project]
        if current == candidate:
            continue
        repository, suffix = SOURCES[project]
        url = (f"https://github.com/{repository}/releases/download/v{candidate.version}/"
               f"{project}-{candidate.version}.{suffix}")
        if (candidate.url != url or not re.fullmatch("[a-f0-9]{64}", candidate.sha256)
                or type(candidate.size) is not int or not 0 < candidate.size <= MAX_ARCHIVE
                or version_key(candidate.version) <= version_key(current.version)
                or candidate.files.keys() != current.files.keys()
                or not all(re.fullmatch("[a-f0-9]{64}", sha) for sha in candidate.files.values())):
            raise ValueError(f"invalid {project} update")
        catalog[project].append(row)
    return catalog


def propose(pair):
    """Recheck only metadata on the fresh writer. No carrier files cross this boundary."""
    if (os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_REF"], os.environ["GITHUB_EVENT_NAME"]) != (
            REPOSITORY, "refs/heads/main", "schedule"):
        raise ValueError("only the scheduled upstream main workflow may propose releases")
    repo = f"repos/{REPOSITORY}"
    base = os.environ["GITHUB_SHA"]
    catalog = catalog_for(pair, recheck=True)
    changes = [f"{project} {row['version']}" for project, row in pair.items()
               if row["version"] != RELEASES[project].version]
    if not changes or already_proposed(pair):
        return
    branch = branch_for(pair)
    title = "Update " + " and ".join(changes)
    head = api(f"{repo}/git/ref/heads/main")["object"]["sha"]
    if base != head:
        raise ValueError("main changed during qualification")
    # Use the Git data API to create one file on one new branch. Never push
    # a checkout, force-update a branch or trust a tree supplied by a probe.
    base_tree = api(f"{repo}/git/commits/{base}")["tree"]["sha"]
    tree = api(f"{repo}/git/trees", base_tree=base_tree, tree=[dict(
        path="core/modules/direct3d.json", type="blob", mode="100644",
        content=json.dumps(catalog, sort_keys=True, indent=2) + "\n")])["sha"]
    ref = "refs/heads/" + branch
    existing = [r for r in api(f"{repo}/git/matching-refs/heads/{branch}") if r["ref"] == ref]
    if existing:
        # A previous run may have lost the response between branch and PR creation.
        commit = api(f"{repo}/git/commits/{existing[0]['object']['sha']}")
        if commit["tree"]["sha"] != tree or [p["sha"] for p in commit["parents"]] != [base]:
            raise ValueError("existing update branch diverged")
    else:
        commit = api(f"{repo}/git/commits", message=title, tree=tree, parents=[base])
        api(f"{repo}/git/refs", ref=ref, sha=commit["sha"])
    run = f"https://github.com/{REPOSITORY}/actions/runs/{os.environ['GITHUB_RUN_ID']}"
    details = "\n".join(f"- [{name} {r['version']}](https://github.com/{SOURCES[name][0]}/releases/tag/v{r['version']}) "
                        f"SHA-256 `{r['sha256']}`" for name, r in pair.items())
    body = (f"Verified on [run {os.environ['GITHUB_RUN_ID']}]({run}) at {base}.\n\n{details}\n\n"
            "OCI, Flatpak and AppImage passed the D3D11 and D3D12 pixel and presentation probes "
            "on x86-64 and ARM64EC with software Vulkan. Hardware and app compatibility are untested. "
            "Review the upstream changes before merging. Previous pins remain available.")
    if (api(f"{repo}/git/ref/heads/{branch}")["object"]["sha"] != commit["sha"]
            or api(f"{repo}/git/ref/heads/main")["object"]["sha"] != base):
        raise ValueError("branch changed before PR creation")
    print(api(f"{repo}/pulls", title=title, body=body, base="main", head=branch)["html_url"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("discover", "rehearse", "pinned", "stage", "propose"))
    mode = parser.parse_args().mode
    if mode in ("stage", "propose"):
        pair = json.loads(os.environ["DIRECT3D_PAIR"])
        if identity(pair) != os.environ["DIRECT3D_ID"]:
            raise ValueError("release pair identity mismatch")
        if mode == "stage":
            write_json(CATALOG, catalog_for(pair))
        else:
            propose(pair)
        return
    if mode == "pinned":
        pair = {name: asdict(r) for name, r in RELEASES.items()}
    else:
        pair = discover(rehearsal=mode == "rehearse")
    if pair:
        print("Release pair", identity(pair))
        if "GITHUB_OUTPUT" in os.environ:
            with Path(os.environ["GITHUB_OUTPUT"]).open("a") as out:
                print("pair=" + json.dumps(pair, separators=(",", ":"), sort_keys=True), file=out)
                print("id=" + identity(pair), file=out)


if __name__ == "__main__":
    main()
