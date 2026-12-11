#!/usr/bin/env python3
"""Build the isolated source-derived XDT dependency with installed Cage."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
from zipfile import ZipFile, ZipInfo

from core.media import extract_archive
from foundations.cfw.identity import digest
from foundations.mono.producer import record


REVISION = "d4d088b6a9c793525b1a27a119cb66ba4587bb39"
PACKAGE = "Cage.Source.Xdt"
VERSION = "3.0.0-source.d4d088b"
SOURCE = "1ff994e39b73cb22e4ee1ebb39a5deab3a812cb6f7a97c37510e637a053a0059"
REFERENCES = {
    "microsoft.netframework.referenceassemblies.1.0.3.nupkg":
        "141a093f90c7645d101ccd312e6f727781c965540eb92a52280f95411a698441",
    "microsoft.netframework.referenceassemblies.net48.1.0.3.nupkg":
        "8a7e348538e7eb91351696911689f49e3d4f63f8bab517432bbe159b8b1104a2",
}


def build(archive, references, output):
    sdk = record("inputs.json")["sdk"]
    image, = json.loads(subprocess.check_output(["podman", "image", "inspect", sdk["image"]], timeout=45))
    if (image["Digest"], image["Id"].removeprefix("sha256:"), image["Os"], image["Architecture"]) != (
        sdk["image"].split("@")[1], sdk["config"], "linux", "amd64",
    ):
        raise ValueError("XDT build SDK does not match the locked OCI manifest/config")
    if subprocess.check_output(["podman", "info", "--format", "{{.Host.Security.Rootless}}"],
                               text=True, timeout=45).strip() != "true":
        raise ValueError("XDT research requires rootless Podman")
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
    identity = {"revision": REVISION, "sourceSha256": SOURCE, "sdk": sdk, "referenceInputs": REFERENCES,
                "packageId": PACKAGE, "version": VERSION, "assemblySha256": digest(assembly),
                "packageSha256": digest(package), "recipeSha256": digest(Path(__file__))}
    (output / "identity.json").write_text(json.dumps(identity, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("references", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.source, args.references, args.output.resolve())
