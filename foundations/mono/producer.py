"""Build and qualify a clean external-only Chocolatey foundation."""
from __future__ import annotations

import hashlib
from importlib.resources import files
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

from artifact.storage import real_path
from core.chocolatey import asset_sha256
from core.chocolatey.assets.runtime_artifact import MONO_IMPLEMENTATION, OPEN_MONO_IMPLEMENTATION
from core.media import extract_archive
from foundations.cfw import identity
from foundations.cfw.producer import _podman, _run_owned, acquire, ensure_runner_image

HERE = Path(__file__).parent


def record(name: str) -> dict:
    return json.loads((HERE / name).read_bytes())


def require_shimgen_authorization(path: Path | None, construction_key: str, *, shimgen_sha256: str | None = None) -> None:
    """Record an existing written grant; Chocolatey's CLI flag does not grant these rights."""
    if path is None:
        raise ValueError("use of proprietary ShimGen with the unofficial Chocolatey build requires its own "
                         "written authorization; supply --foundation-authorization for this exact plan")
    approval = json.loads(real_path(path).read_bytes())
    expected = record("contract.json")["shimgenSha256"]
    if (not isinstance(approval, dict)
            or approval.get("schemaVersion") != "cage.mono-shimgen-authorization/v1"
            or approval.get("operation") != "use-shimgen-with-unofficial-chocolatey"
            or not re.fullmatch(r"[0-9a-f]{64}", construction_key)
            or approval.get("constructionSha256") != construction_key
            or approval.get("shimgenSha256") != expected
            or (shimgen_sha256 is not None and shimgen_sha256 != expected)
            or not isinstance(approval.get("reviewReference"), str) or not approval["reviewReference"].strip()):
        raise ValueError("ShimGen authorization must cover the exact construction and the unmodified ShimGen binary")


def verify_open_shim(digest: str) -> None:
    if digest != record("open-contract.json")["shimgenSha256"]:
        raise ValueError("unexpected executable for the Scoop shim provider")


def plan(definition: dict, *, legacy: bool = False, references: str = "none") -> dict:
    if references not in {"none", "matched"}:
        raise ValueError("unknown Wine Mono compiler reference profile")
    contract_name = "contract.json" if legacy else "open-contract.json"
    contract = record(contract_name)
    inputs = record("inputs.json")
    dependencies = dict(inputs["inputs"])
    if not legacy:
        overlay = record("open-inputs.json")
        dependencies.update(overlay["inputs"])
        from foundations.mono import source_xdt

        dependencies = {name: row for name, row in dependencies.items() if not name.startswith("nuget:")}
        dependencies.update(source_xdt.dependencies())
    sources = {p.name: identity.digest(p) for p in sorted(HERE.iterdir()) if p.is_file()}
    for name in ("identity.py", "cache.py", "producer.py"):
        sources["shared/" + name] = identity.digest(identity.ASSETS / name)
    for name in ("runtime_artifact.py", "seed-cfw-runtime.sh", "verify-chocolatey.sh",
                 "feature-policy.sh", "smoke-lifecycle.sh", "install-package.sh",
                 "package-evidence.py", "cage-chocolatey-smoke.0.1.0.nupkg"):
        sources["consumer/" + name] = asset_sha256(name)
    for package, members in {
        "artifact": ("storage.py",),
        "builder": ("chocolatey_inputs.py", "executor.py", "pipeline.py"),
        "core": ("media.py", "wine_prefix.py"),
        "core.modules": ("chocolatey.py",),
        "runtime": ("launcher.py", "providers.py", "receipts.py"),
    }.items():
        for member in members:
            source = files(package).joinpath(member)
            sources[f"{package}/{member}"] = hashlib.sha256(source.read_bytes()).hexdigest()
    construction = {
        "schemaVersion": "cage.cfw-construction/v1", **definition, "implementation": contract["implementation"],
        "sourceSha256": hashlib.sha256(identity.canonical(sources)).hexdigest(),
        "contractSha256": identity.digest(HERE / contract_name),
        "dependencyLockSha256": identity.digest(HERE / "inputs.json"),
    }
    if not legacy:
        construction["sourceXdt"] = source_xdt.identity()
        construction["monoReferences"] = references
        profiles = overlay["monoProfiles"]
        mono = dict(profiles.get(definition["target"]["family"], profiles["default"]))
        if mono["method"] == "standalone-msi":
            mono.update(path="/work/dependencies/" + dependencies["mono"]["filename"],
                        sha256=dependencies["mono"]["sha256"])
        else:
            del dependencies["mono"]
        construction["monoRuntime"] = mono
        construction["dependencyLockSha256"] = hashlib.sha256(
            identity.canonical({"dependencies": dependencies, "sdk": inputs["sdk"],
                                "sourceXdt": construction["sourceXdt"]})
        ).hexdigest()
    return {**construction, "constructionSha256": hashlib.sha256(identity.canonical(construction)).hexdigest(),
             "dependencies": dependencies, "requiredProofs": contract["requiredProofs"]}


def build_open_shim(stage: Path, definition: dict, *, timeout: int) -> Path:
    for name in ("scoop", "zig"):
        extract_archive(stage / "dependencies" / definition["dependencies"][name]["filename"], stage / name)
    toolchain, = (stage / "zig").iterdir()
    zig = toolchain / "zig"
    zig.chmod(0o755)
    lock = record("open-inputs.json")
    if subprocess.check_output([zig, "version"], text=True, timeout=30).strip() != lock["zigVersion"]:
        raise ValueError("unexpected Zig version")
    work = stage / "shim-build"
    work.mkdir()
    with (stage / "notices/shim-build.log").open("w") as log:
        environment = {**os.environ, "ZIG_GLOBAL_CACHE_DIR": str(stage / "zig-cache")}
        subprocess.run(["bash", HERE / "build-shim.sh", zig, stage / "scoop", HERE / "shim-adapter.c"],
                       cwd=work, env=environment,
                       check=True, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
        for arch, bits in (("x86", 32), ("x86_64", 64)):
            subprocess.run([zig, "cc", "-target", f"{arch}-windows-gnu", "-O2", "-s", "-municode",
                            HERE / "shim-probe.c", "-o", work / f"probe{bits}.exe"],
                           cwd=work, env=environment, check=True, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    verify_open_shim(identity.digest(work / "shimgen.exe"))
    for name, digest in record("open-contract.json")["launchers"].items():
        if identity.digest(work / name) != digest:
            raise ValueError(f"unexpected Scoop launcher build: {name}")
    for component, path in (("Scoop-LICENSE", stage / "scoop/LICENSE"),
                            ("Scoop-UNLICENSE", stage / "scoop/UNLICENSE"),
                            ("Zig-LICENSE", toolchain / "LICENSE")):
        shutil.copyfile(path, stage / "notices" / component)
    return work / "shimgen.exe"


def build_cli(stage: Path, *, offline: bool, timeout: int, shim: Path | None, metrics: dict) -> Path:
    sdk = record("inputs.json")["sdk"]
    image = sdk["image"]
    started = time.monotonic()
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
    metrics["sdkImageSeconds"] = round(time.monotonic() - started, 3)
    if shim is not None:
        from foundations.mono.source_xdt import build_chain

        work = stage / "source-xdt"
        output = build_chain(stage / "dependencies", shim, work, owner=stage, timeout=timeout, probes=True)
        source = work / "chocolatey"
        shutil.copytree(source / "cage-probes", stage / "mono-probes")
        for name in ("LICENSE", "NOTICE"):
            shutil.copyfile(source / name, stage / "notices" / ("Chocolatey-" + name))
        shutil.copyfile(work / "build.log", stage / "notices/chocolatey-build.log")
        shutil.copyfile(work / "build-identity.json", stage / "notices/source-xdt-build.json")
        from zipfile import ZipFile

        package, = work.glob("feed/cage.source.xdt.*.nupkg")
        with ZipFile(package) as archive:
            (stage / "notices/XDT-LICENSE").write_bytes(archive.read("LICENSE.txt"))
        return output
    source = stage / "source"
    if (source / "lib/PowerShell").exists():
        raise ValueError("Chocolatey source archive includes the excluded legacy runtime directory")
    subprocess.run(["git", "apply", str(HERE / "ExternalPowerShellOnly.patch")],
                   cwd=source, check=True, timeout=30)
    shutil.copyfile(HERE / "SolutionVersion.cs", source / "src/SolutionVersion.cs")
    for name in ("LICENSE", "NOTICE"):
        shutil.copyfile(source / name, stage / "notices" / ("Chocolatey-" + name))
    script = r'''
test "$(dotnet --version)" = "$1"
project=src/chocolatey.console/chocolatey.console.csproj
dotnet restore "$project" --source /inputs --packages /tmp/packages -p:NuGetAudit=false -p:ExternalPowerShellOnly=true
 dotnet build "$project" -c Release --no-restore -p:ExternalPowerShellOnly=true \
   -p:ContinuousIntegrationBuild=true -p:PathMap=/source=/_/chocolatey
'''
    options = (
        "--rm", "--pull=never", "--read-only", "--network=none", "--userns=keep-id",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--http-proxy=false", "--image-volume=ignore",
        "--tmpfs", "/tmp:rw,exec,mode=1777", "--env", "HOME=/tmp", "--env", "DOTNET_CLI_HOME=/tmp",
        "--env", "NUGET_PACKAGES=/tmp/packages", "--volume", f"{source}:/source:Z",
        "--volume", f"{stage / 'dependencies'}:/inputs:ro,z", "--workdir", "/source",
    )
    stdout = _run_owned(stage, options, image, "/bin/bash", "-ec", script, "compile", sdk["version"],
                        timeout=timeout, private_display=False, metrics=metrics.setdefault("sdkContainer", {}))
    (stage / "notices/chocolatey-build.log").write_text(stdout)
    expected = record("nuget-lock.json")
    for project, projectspec in expected.items():
        assets = json.loads((source / "src" / project / "obj/project.assets.json").read_bytes())
        packages = {k: val["sha512"] for k, val in assets["libraries"].items() if val["type"] == "package"}
        if set(assets["targets"]) != {"net48"} or packages != projectspec["packages"]:
            raise ValueError(f"Chocolatey dependency resolution changed: {project}")
    return source / "src/chocolatey.console/bin/Release/net48"


def build(stage: Path, definition: dict, *, inputs: Path | None, authorization: Path | None, offline: bool, timeout: int):
    implementation = definition["implementation"]
    if implementation not in (MONO_IMPLEMENTATION, OPEN_MONO_IMPLEMENTATION):
        raise ValueError("unknown Mono foundation implementation")
    legacy = implementation == MONO_IMPLEMENTATION
    if legacy:
        require_shimgen_authorization(authorization, definition["constructionSha256"])
    target = definition["target"]
    stages = {"runnerImage": ensure_runner_image(target, offline=offline)}
    (stage / "home").mkdir()
    (stage / "notices").mkdir()
    shutil.copyfile(identity.ASSETS / "identity.py", stage / "identity.py")
    common = (
        "--rm", "--pull=never", "--read-only", "--network=none", "--userns=keep-id",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--http-proxy=false", "--image-volume=ignore",
        "--tmpfs", "/tmp:rw,exec,mode=1777", "--env", "HOME=/work/home", "--workdir", "/work",
        "--volume", f"{stage}:/work:Z",
    )
    observed = json.loads(_run_owned(stage, common, target["image"], "/usr/bin/python3", "/work/identity.py",
                                     metrics=stages.setdefault("runnerPreflight", {})))
    identity.verify_observation(definition, observed)
    metrics = acquire(stage, definition, inputs, offline=offline)
    started = time.monotonic()
    for key, destination in (("source", "source"), ("powershell", "powershell"), ("chocolatey", "vendor-chocolatey")):
        extract_archive(stage / "dependencies" / definition["dependencies"][key]["filename"], stage / destination)
    stages["inputExtractionSeconds"] = round(time.monotonic() - started, 3)
    started = time.monotonic()
    if not legacy:
        for tree in ("source", "vendor-chocolatey"):
            if any(path.name.casefold() in {"shimgen.exe", "shimgen.license.txt"} for path in (stage / tree).rglob("*")):
                raise ValueError(f"{tree} contains an excluded ShimGen payload")
    shim = None if legacy else build_open_shim(stage, definition, timeout=timeout)
    stages["shimConstructionSeconds"] = round(time.monotonic() - started, 3)
    output = build_cli(stage, offline=offline, timeout=timeout, shim=shim, metrics=stages)
    generator_digest = identity.digest(output / "tools/shimgen.exe")
    if legacy:
        if generator_digest != record("contract.json")["shimgenSha256"]:
            raise ValueError("Chocolatey build produced an unexpected ShimGen binary")
        (stage / "vendor-chocolatey/tools/chocolateyInstall/tools/shimgen.exe").unlink()
    else:
        verify_open_shim(generator_digest)
    shutil.copytree(output, stage / "cli")
    metrics["compileSeconds"] = round(time.monotonic() - started, 3)
    for name in ("provision.sh", "qualify.sh", "fixture.py"):
        shutil.copyfile(HERE / name, stage / name)
    started = time.monotonic()
    if legacy:
        mono = {"method": "standalone-msi", "version": "10.4.1",
                "path": "/work/dependencies/" + definition["dependencies"]["mono"]["filename"],
                "sha256": definition["dependencies"]["mono"]["sha256"]}
    else:
        mono = definition["monoRuntime"]
    references = "matched" if legacy else definition["monoReferences"]
    _run_owned(stage, common, target["image"], "/bin/bash", "/work/provision.sh", references,
               mono["method"], mono["version"], mono["path"], mono["sha256"], timeout=timeout,
               metrics=stages.setdefault("provisioningContainer", {}))
    stages["prefixProvisioning"] = {
        name: {"wallSeconds": int(wall) / 1e9, "cpuMicros": int(cpu), "containerPeakBytes": int(peak)}
        for name, wall, cpu, peak in (line.split() for line in (stage / "provision-stages.tsv").read_text().splitlines())
    }
    _run_owned(stage, common, target["image"], "/bin/bash", "/work/qualify.sh",
               "legacy" if legacy else "scoop", *([] if legacy else ["2.7.4-cage-source-xdt"]),
               timeout=timeout, metrics=stages.setdefault("qualificationContainer", {}))
    for name in ("wineboot.log", "provision.log", "provision-stages.tsv", "wineserver-ready.log",
                 "qualification.log", "mono-payload.sha256", "mono-installed.txt"):
        shutil.copyfile(stage / name, stage / "proofs" / name)
    shutil.copyfile(stage / "notices/chocolatey-build.log", stage / "proofs/chocolatey-build.log")
    if not legacy:
        shutil.copyfile(stage / "notices/shim-build.log", stage / "proofs/shim-build.log")
        shutil.copyfile(stage / "notices/source-xdt-build.json", stage / "proofs/source-xdt-build.json")
    return observed, {**json.loads((stage / "proofs.json").read_bytes()), "wineIdentity": True}, {
        **metrics, "stages": stages, "workloadSeconds": round(time.monotonic() - started, 3),
    }
