#!/usr/bin/env python3
"""Compile a private research variant and retain its actual restore closure."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

from foundations.cfw.identity import digest
from foundations.mono.producer import record
from runtime.desktop_launch import digest_json


def rebuild(source, supplied, package, work):
    sdk = record("inputs.json")["sdk"]
    identity = json.loads((package.parent / "identity.json").read_bytes())
    if identity["packageId"] != "Cage.Source.Xdt" or digest(package) != identity["packageSha256"]:
        raise ValueError("research XDT package does not match its source-build receipt")
    work.mkdir(mode=0o700)
    tree = work / "chocolatey"
    shutil.copytree(source, tree, ignore=shutil.ignore_patterns("bin", "obj", ".git"))
    feed = work / "feed"
    feed.mkdir()
    for key, spec in record("inputs.json")["inputs"].items():
        if not key.startswith("nuget:"):
            continue
        filename = spec["filename"]
        shutil.copyfile(supplied / filename, feed / filename)
        if digest(feed / filename) != spec["sha256"]:
            raise ValueError(f"research dependency hash mismatch: {filename}")
    shutil.copyfile(package, feed / package.name)
    for project in ("chocolatey", "chocolatey.console"):
        path = tree / "src" / project / f"{project}.csproj"
        content = path.read_text()
        if not content.rstrip().endswith("</Project>") or "Cage.Source.Xdt" in content:
            raise ValueError(f"unexpected prepared source project: {project}")
        path.write_text(content.rsplit("</Project>", 1)[0] + f"""
  <ItemGroup>
    <PackageReference Include="Microsoft.Web.Xdt" Version="3.0.0" ExcludeAssets="all" />
    <PackageReference Include="Cage.Source.Xdt" Version="{identity['version']}" />
  </ItemGroup>
</Project>\n""")
    with (work / "compile.log").open("w") as log:
        subprocess.run([
            "podman", "run", "--rm", "--pull=never", "--read-only", "--network=none",
            "--userns=keep-id", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--http-proxy=false", "--image-volume=ignore", "--tmpfs", "/tmp:rw,exec,mode=1777",
            "--env", "HOME=/tmp", "--env", "DOTNET_CLI_HOME=/tmp", "--env", "NUGET_PACKAGES=/tmp/packages",
            "--volume", f"{tree}:/source:Z", "--volume", f"{feed}:/feed:ro,z",
            "--entrypoint", "/bin/bash", "--workdir", "/source", sdk["image"], "-ec", '''
test "$(dotnet --version)" = "$1"
project=src/chocolatey.console/chocolatey.console.csproj
dotnet restore "$project" --source /feed --packages /tmp/packages -p:NuGetAudit=false -p:ExternalPowerShellOnly=true
dotnet build "$project" -c Release --no-restore -p:ExternalPowerShellOnly=true \
  -p:ContinuousIntegrationBuild=true -p:PathMap=/source=/_/chocolatey
''', "compile", sdk["version"],
        ], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=450)
    projects = {}
    for project in ("chocolatey", "chocolatey.console", "chocolatey.resources"):
        assets = json.loads((tree / "src" / project / "obj/project.assets.json").read_bytes())
        projects[project] = {"packages": {name: entry["sha512"] for name, entry in assets["libraries"].items()
                                          if entry["type"] == "package"},
                             "xdtAssets": {name: entry for name, entry in assets["targets"]["net48"].items()
                                           if "xdt/" in name.lower()}}
    result = {"schemaVersion": "cage.chocolatey-source-xdt-research/v1", "upstreamSourceArchive":
              record("inputs.json")["inputs"]["source"], "sdk": sdk, "xdt": identity, "projects": projects,
              "recipeSha256": digest(Path(__file__)), "restoreStillRequiresVendorPackage": any(
                  "Microsoft.Web.Xdt/3.0.0" in project["packages"] for project in projects.values()
              )}
    (work / "research-lock.json").write_text(json.dumps(
        {**result, "researchSha256": digest_json(result)}, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prepared_chocolatey_source", type=Path)
    parser.add_argument("locked_packages", type=Path)
    parser.add_argument("research_xdt_package", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    rebuild(args.prepared_chocolatey_source, args.locked_packages, args.research_xdt_package, args.output.resolve())
