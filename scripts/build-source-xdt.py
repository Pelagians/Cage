#!/usr/bin/env python3
"""Build the isolated source-derived XDT dependency with installed Cage."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile, ZipInfo

from core.media import extract_archive
from foundations.identity import digest
from foundations.mono.source_xdt import RECIPE, VERSION, ensure_sdk


LOCK = json.loads(RECIPE.read_bytes())
REVISION = LOCK["xdtSourceRevision"]
PACKAGE = "Cage.Source.Xdt"
SOURCE = LOCK["xdtSourceArchiveSha256"]
REFERENCES = {name: pin for name, pin in LOCK["packages"].items()
              if name.startswith("microsoft.netframework.referenceassemblies.")}


def build(archive, references, output):
    sdk = LOCK["sdk"]
    ensure_sdk(sdk)
    output.mkdir(mode=0o700)
    source = output / "source.tar.gz"
    shutil.copyfile(archive, source)
    if digest(source) != SOURCE:
        raise ValueError("XDT source archive digest mismatch")
    feed = output / "feed"
    feed.mkdir(mode=0o700)
    for name, sha in REFERENCES.items():
        shutil.copyfile(references / name, feed / name)
        if digest(feed / name) != sha:
            raise ValueError(f"XDT reference archive digest mismatch: {name}")
    extract_archive(source, output / "src")
    tree = output / "src" / f"xdt-{REVISION}"
    with (output / "build.log").open("w") as log:
        subprocess.run([
            "podman", "run", "--rm", "--pull=never", "--read-only", "--network=none",
            "--userns=keep-id", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--http-proxy=false", "--image-volume=ignore", "--tmpfs", "/tmp:rw,exec,mode=1777",
            "--env", "HOME=/tmp", "--env", "DOTNET_CLI_HOME=/tmp",
            "--env", "NUGET_PACKAGES=/tmp/packages", "--env", f"COMMIT_HASH={REVISION}",
            "--env", "COMMIT_COUNT=0", "--volume", f"{tree}:/source:Z",
            "--volume", f"{feed}:/feed:ro,z", "--workdir", "/source", "--entrypoint", "/bin/bash",
            sdk["image"], "-ec", '''
test "$(dotnet --version)" = "$1"
dotnet build src/Microsoft.Web.XmlTransform/Microsoft.Web.XmlTransform.csproj \
  --source /feed --configuration Release -m:1 -p:TargetFrameworks=net48 -p:PB_IsStable=true \
  -p:SignAssembly=false -p:DelaySign=false -p:NuGetAudit=false \
  -p:ContinuousIntegrationBuild=true -p:PathMap=/source=/_/xdt
''', "build-xdt", sdk["version"],
        ], check=True, stdout=log, stderr=subprocess.STDOUT, timeout=300)
    assembly = tree / "bin/Release/net48/Microsoft.Web.XmlTransform.dll"
    package = output / f"{PACKAGE.lower()}.{VERSION}.nupkg"
    nuspec = f"""<package><metadata><id>{PACKAGE}</id><version>{VERSION}</version>
<authors>Microsoft; source packaging experiment by Cage contributors</authors>
<description>Research build of upstream Apache-2.0 XML Document Transformation</description>
<license type="file">LICENSE.txt</license>
<repository type="git" url="https://github.com/dotnet/xdt" commit="{REVISION}"/>
</metadata></package>"""
    with ZipFile(package, "x") as archive:
        archive.writestr(ZipInfo(f"{PACKAGE}.nuspec"), nuspec)
        archive.writestr(ZipInfo("[Content_Types].xml"), """\
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="nuspec" ContentType="application/octet-stream"/>
<Default Extension="dll" ContentType="application/octet-stream"/>
<Default Extension="txt" ContentType="text/plain"/></Types>""")
        archive.writestr(ZipInfo("LICENSE.txt"), (tree / "LICENSE.txt").read_bytes())
        archive.writestr(ZipInfo("lib/net48/Microsoft.Web.XmlTransform.dll"), assembly.read_bytes())
    assembly_sha256, package_sha256 = digest(assembly), digest(package)
    if assembly_sha256 != LOCK["xdtAssemblySha256"] or package_sha256 != LOCK["packages"][package.name]:
        raise ValueError("rebuilt XDT package differs from the source-chain lock")
    identity = {"revision": REVISION, "sourceSha256": SOURCE, "sdk": sdk, "referenceInputs": REFERENCES,
                "packageId": PACKAGE, "version": VERSION, "assemblySha256": assembly_sha256,
                "packageSha256": package_sha256, "recipeSha256": digest(Path(__file__))}
    (output / "identity.json").write_text(json.dumps(identity, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("references", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.source, args.references, args.output.resolve())
