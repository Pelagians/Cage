#!/usr/bin/env python3
"""Build Chocolatey's pinned source-XDT closure in an offline SDK."""
import json
from pathlib import Path
import shutil
import subprocess
from xml.etree import ElementTree
from zipfile import ZipFile

from core.media import extract_archive
from foundations.identity import digest
from foundations.producer import _podman, _run_owned
from runtime.desktop_launch import digest_json


RECIPE = Path(__file__).with_name("source-xdt-chain-lock.json")
PROJECT = "src/NuGet.Core/NuGet.PackageManagement/NuGet.PackageManagement.csproj"
VERSION = "3.0.0-source.d4d088b"
PROJECT_REFERENCE = f'<ProjectReference Include="/nuget/{PROJECT}" />'
VENDOR_XDT = '<PackageReference Include="Microsoft.Web.Xdt" />'
VENDOR_NUGET = '<PackageReference Include="Chocolatey.NuGet.PackageManagement" Version="3.5.0" />'
SOURCE_XDT = f'<PackageReference Include="Cage.Source.Xdt" Version="[{VERSION}]" />'
ASSEMBLIES = {
    "Microsoft.Web.XmlTransform.dll": "1b7f3668874d2dbbea34b42b6544a45ab0a8f26db748ce0fe88952c8507ca189",
    "Chocolatey.NuGet.PackageManagement.dll": "02e2bb84b7a8e5735c778dc6c3ace969036f2947c5d45b3c2a95ab2ad4e53bc4",
    "chocolatey.dll": "148a9a08e2d111373b4dc4b5c1b72b74f3f160dbe8b3c4f96fb99348bd0135e4",
}


def identity():
    return {"lockSha256": digest(RECIPE), "assemblies": dict(ASSEMBLIES)}


def dependencies():
    lock = json.loads(RECIPE.read_bytes())
    supplied = {"nuget": lock["sources"]["nuget"], **lock["submodules"]}
    return {
        **{f"xdt:{name}": {"filename": row["file"], "sha256": row["sha256"], "acquisition": "supplied"}
           for name, row in supplied.items()},
        **{f"xdt-feed:{name}": {"filename": name, "sha256": sha256, "acquisition": "supplied"}
           for name, sha256 in lock["packages"].items()},
    }


def checked(path, sha256):
    if not path.is_file() or path.is_symlink() or digest(path) != sha256:
        raise ValueError(f"locked input mismatch: {path}")
    return path


def replace(path, original, replacement):
    value = path.read_text(encoding="utf-8-sig")
    if value.count(original) != 1:
        raise ValueError(f"unexpected source: {path}")
    path.write_text(value.replace(original, replacement), encoding="utf-8")


def configure_feed(inputs, feed, record, config):
    mappings = ElementTree.Element("configuration")
    sources = ElementTree.SubElement(mappings, "packageSources")
    ElementTree.SubElement(sources, "clear")
    ElementTree.SubElement(sources, "add", key="locked", value="/feed")
    mapping = ElementTree.SubElement(ElementTree.SubElement(mappings, "packageSourceMapping"),
                                     "packageSource", key="locked")
    feed.mkdir(mode=0o700)
    seen = set()
    for filename, sha256 in record.items():
        source = checked(inputs / filename, sha256)
        shutil.copyfile(source, feed / filename)
        with ZipFile(source) as archive:
            nuspec, = (name for name in archive.namelist() if name.lower().endswith(".nuspec"))
            package_id, = (item.text for item in ElementTree.fromstring(archive.read(nuspec)).iter()
                           if item.tag.split("}")[-1] == "id")
        lower = package_id.lower()
        if lower.startswith(("microsoft.web.xdt", "chocolatey.nuget.")):
            raise ValueError(f"published XDT/NuGet dependency is not permitted: {package_id}")
        if lower not in seen:
            ElementTree.SubElement(mapping, "package", pattern=package_id)
            seen.add(lower)
    ElementTree.ElementTree(mappings).write(config, encoding="utf-8")


def prepare(inputs, work, lock, shim):
    from foundations.mono import producer

    nuget, chocolatey = work / "nuget", work / "chocolatey"
    for name, destination in (("nuget", nuget), ("chocolatey", chocolatey)):
        spec = lock["sources"][name]
        extract_archive(checked(inputs / spec["file"], spec["sha256"]), destination)
        if name == "nuget":
            nuget = destination / f'NuGet.Client-{spec["revision"]}'
            if not (nuget / "NuGet.sln").is_file():
                (nuget,) = (path for path in destination.iterdir() if (path / "NuGet.sln").is_file())
        else:
            producer.reject_shimgen(chocolatey)
    for name, spec in lock["submodules"].items():
        unpacked = work / ("submodule-" + name)
        extract_archive(checked(inputs / spec["file"], spec["sha256"]), unpacked)
        (submodule,) = unpacked.iterdir()
        shutil.copytree(submodule, nuget / "submodules" / name, dirs_exist_ok=True)
    replace(nuget / PROJECT, VENDOR_XDT, SOURCE_XDT)
    for baseline in sorted(nuget.glob("src/NuGet.Core/*/PublicAPI/net472")):
        shutil.copytree(baseline, baseline.with_name("net48"))

    subprocess.run(["git", "apply", str(producer.HERE / "ExternalPowerShellOnly.patch")],
                   cwd=chocolatey, check=True, timeout=30)
    shutil.copyfile(producer.HERE / "SolutionVersion.cs", chocolatey / "src/SolutionVersion.cs")
    replace(chocolatey / "src/SolutionVersion.cs", "2.7.4-research", "2.7.4-cage-source-xdt")
    replace(chocolatey / "src/chocolatey/chocolatey.csproj", VENDOR_NUGET,
            PROJECT_REFERENCE + "\n    " + SOURCE_XDT +
            '\n    <Reference Include="System.IO.Compression" />'
            '\n    <Reference Include="System.Net.Http" />'
            '\n    <Reference Include="System.Security" />')
    resources = chocolatey / "src/chocolatey.resources"
    shutil.copyfile(checked(shim, lock["openShimSha256"]), resources / "tools/shimgen.exe")
    spec = lock["sources"]["scoop"]
    scoop = work / "scoop"
    extract_archive(checked(inputs / spec["file"], spec["sha256"]), scoop)
    shutil.copyfile(scoop / "LICENSE", resources / "tools/shimgen.license.txt")
    helper = resources / "helpers/functions/Install-BinFile.ps1"
    original = helper.read_text(encoding="utf-8-sig")
    first = original.index("    $originalPath = $path")
    end = original.index("\n}\n", first)
    helper.write_text(original[:first] + (producer.HERE / "Install-BinFile.open.ps1").read_text() + original[end:])
    return chocolatey, nuget


def ensure_sdk(sdk, *, offline=True, timeout=600):
    if _podman("info", "--format", "{{.Host.Security.Rootless}}").strip() != "true":
        raise ValueError("source-chain research requires rootless Podman")
    image = sdk["image"]
    try:
        inspected = _podman("image", "inspect", image)
    except ValueError:
        if offline:
            raise
        _podman("pull", "--platform=linux/amd64", image, timeout=timeout)
        inspected = _podman("image", "inspect", image)
    item, = json.loads(inspected)
    if (item["Digest"] != image.split("@")[1] or item["Id"].removeprefix("sha256:") != sdk["config"]
            or (item["Os"], item["Architecture"]) != ("linux", "amd64")):
        raise ValueError("Chocolatey SDK does not match its immutable manifest and config")


def sdk_command(lock, chocolatey, nuget, feed, work, owner, stage, timeout):
    sdk = lock["sdk"]
    ensure_sdk(sdk)
    options = (
            "--rm", "--pull=never", "--read-only", "--network=none",
            "--userns=keep-id", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--http-proxy=false", "--image-volume=ignore", "--tmpfs", "/tmp:rw,exec,mode=1777",
            "--env", "HOME=/tmp", "--env", "DOTNET_CLI_HOME=/tmp", "--env", "NUGET_PACKAGES=/tmp/packages",
            "--volume", f"{chocolatey}:/source:Z", "--volume", f"{nuget}:/nuget:Z",
            "--volume", f"{feed}:/feed:ro,Z", "--workdir", "/source",
    )
    output = _run_owned(owner, options, sdk["image"], "/bin/bash", "-ec", r'''
test "$(dotnet --version)" = "$1"
project=src/chocolatey.console/chocolatey.console.csproj
common=(-m:1 -p:ExternalPowerShellOnly=true -p:NuGetAudit=false -p:TargetFrameworks=net48
        -p:TargetFrameworksLibrary=net48 -p:NETFXTargetFramework=net48
        -p:NETFXTargetFrameworkVersion=v4.8 -p:SignAssembly=false)
if [[ "$2" == restore ]]; then
    dotnet restore "$project" --configfile /source/Cage.NuGet.Config --use-lock-file "${common[@]}"
else
    dotnet restore "$project" --configfile /source/Cage.NuGet.Config --locked-mode --force "${common[@]}"
    dotnet build "$project" -c Release --no-restore "${common[@]}" -p:ContinuousIntegrationBuild=true \
        "-p:PathMap=/source=/_/chocolatey%2C/nuget=/_/nuget"
    if [[ -f cage-probes/MonoReceipt.cs ]]; then
        reference=/tmp/packages/microsoft.netframework.referenceassemblies.net48/1.0.3/build/.NETFramework/v4.8/mscorlib.dll
        for arch in x86 x64; do
            dotnet "/usr/share/dotnet/sdk/$1/Roslyn/bincore/csc.dll" -nologo -nostdlib -deterministic \
                -platform:"$arch" -reference:"$reference" -out:"cage-probes/mono-$arch.exe" cage-probes/MonoReceipt.cs
        done
    fi
fi
''', "source-xdt-chain", sdk["version"], stage, timeout=timeout, private_display=False)
    (work / f"{stage}.log").write_text(output)


def restore_identities(chocolatey, nuget):
    return {f"{label}/{path.relative_to(root).as_posix()}": digest_json(json.loads(path.read_bytes()))
            for label, root in (("chocolatey", chocolatey), ("nuget", nuget))
            for path in sorted(root.glob("src/**/packages.lock.json"))}


def build_chain(inputs, shim, work, *, owner=None, timeout=600, probes=False):
    lock = json.loads(RECIPE.read_bytes())
    ensure_sdk(lock["sdk"])
    work.mkdir(mode=0o700)
    chocolatey, nuget = prepare(inputs, work, lock, shim)
    if probes:
        folder = chocolatey / "cage-probes"
        folder.mkdir()
        shutil.copyfile(Path(__file__).with_name("MonoReceipt.cs"), folder / "MonoReceipt.cs")
    feed = work / "feed"
    configure_feed(inputs, feed, lock["packages"], chocolatey / "Cage.NuGet.Config")
    sdk_command(lock, chocolatey, nuget, feed, work, owner or work, "restore", timeout)
    if restore_identities(chocolatey, nuget) != lock["projectLocks"]:
        raise ValueError("resolved offline project lock differs from the reviewed closure")
    sdk_command(lock, chocolatey, nuget, feed, work, owner or work, "build", timeout)
    console = chocolatey / "src/chocolatey.console/bin/Release/net48"
    confirmed = {path.name: digest(path) for path in sorted(console.iterdir())
                 if path.suffix.lower() in (".exe", ".dll")}
    if any(confirmed.get(name) != sha256 for name, sha256 in ASSEMBLIES.items()):
        raise ValueError("unexpected source-XDT output assembly")
    build_record = {
        "dependencyLockSha256": digest(RECIPE), "buildRecipeSha256": digest(Path(__file__)),
        "sdk": lock["sdk"], "assemblies": confirmed,
        "scope": "offline research compilation; no foundation or consumer qualification",
    }
    (work / "build-identity.json").write_text(json.dumps(build_record, indent=2, sort_keys=True) + "\n")
    return console
