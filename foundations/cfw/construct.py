"""Windows setup and proof commands, run only in the isolated producer container."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import uuid


WORK = Path("/work")
PREFIX = WORK / "prefix"
SETUP = r"C:\CageSetup"
CHOCOLATEY = r"C:\ProgramData\chocolatey\choco.exe"
POWERSHELL = r"C:\Program Files\PowerShell\7\pwsh.exe"
REGISTRY = r"HKCU\Software\Wine\DllOverrides"
APP_REGISTRY = r"HKCU\Software\Wine\AppDefaults\pwsh.exe\DllOverrides"


def run(*args: str, status: int = 0, timeout: int = 120) -> str:
    result = subprocess.run(args, cwd=PREFIX if PREFIX.is_dir() else WORK, capture_output=True, text=True,
                            errors="replace", timeout=timeout)
    if result.returncode != status:
        details = (result.stdout + "\n" + result.stderr)[-1800:]
        raise RuntimeError(f"{args[0]} {args[1:3]} exited {result.returncode}; expected {status}: {details}")
    if args[0] in ("wine", "wineboot", "winecfg", "wineconsole", "winepath"):
        subprocess.run(["wineserver", "-w"], timeout=120, check=True)
    return result.stdout


def require(value: bool, message: str) -> None:
    if not value:
        raise RuntimeError(message)


def registry(key: str, name: str, value: str) -> None:
    run("wine", "reg.exe", "add", key, "/v", name, "/t", "REG_SZ", "/d", value, "/f")
    output = run("wine", "reg.exe", "query", key, "/v", name)
    require(any(line.split(None, 2) == [name, "REG_SZ", value] or (
        not value and line.split() == [name, "REG_SZ"]
    ) for line in output.splitlines()), f"registry policy did not persist: {name}")


def pe_machine(path: Path) -> int:
    with path.open("rb") as stream:
        header = stream.read(64)
        require(header.startswith(b"MZ"), f"missing DOS header in {path.name}")
        stream.seek(struct.unpack_from("<I", header, 60)[0])
        signature, machine = struct.unpack("<4sH", stream.read(6))
        require(signature == b"PE\0\0", f"missing PE signature in {path.name}")
    return machine


def receipt(path: Path, expected: str) -> None:
    require(path.read_bytes() == expected.encode(), f"unexpected receipt: {path.name}")


def managed(setup: Path, versions: dict, nonce: str) -> None:
    source = SETUP + r"\ManagedReceipt.cs"
    for bits, path in ((4, "Framework"), (8, "Framework64")):
        compiler = rf"C:\windows\Microsoft.NET\{path}\v4.0.30319\csc.exe"
        output = f"framework-{bits}.exe"
        run("wine", compiler, "/nologo", f"/platform:{'x86' if bits == 4 else 'x64'}",
            f"/out:{SETUP}\\{output}", source)
        release = str(versions["frameworkRelease"])
        run("wine", f"{SETUP}\\{output}", "framework", release, f"{SETUP}\\framework-{bits}.txt", nonce, status=37)
        receipt(setup / f"framework-{bits}.txt", f"framework:{release}:{bits}:{nonce}")

    compiler = r"C:\windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    run("wine", compiler, "/nologo", "/platform:x64", f"/out:{SETUP}\\core.exe", source)
    version = versions["dotnet"]
    (setup / "core.runtimeconfig.json").write_text(json.dumps({
        "runtimeOptions": {"tfm": "net10.0", "rollForward": "Disable",
                           "framework": {"name": "Microsoft.NETCore.App", "version": version}},
    }))
    run("wine", r"C:\Program Files\dotnet\dotnet.exe", f"{SETUP}\\core.exe", "core", version,
        f"{SETUP}\\core.txt", nonce, status=37)
    receipt(setup / "core.txt", f"core:{version}:8:{nonce}")


def powershell(setup: Path, version: str, nonce: str) -> None:
    script = setup / "probe.ps1"
    script.write_text(
        "param([string]$Receipt)\n$ErrorActionPreference = 'Stop'\n"
        f"if ($Host.Name -ne 'ConsoleHost' -or $PSVersionTable.PSVersion.ToString() -ne '{version}') {{ exit 18 }}\n"
        f"[IO.File]::WriteAllText($Receipt, '{nonce}:{version}')\nexit 37\n"
    )
    destinations = (
        ("pwsh", POWERSHELL),
        ("synchro32", r"C:\windows\syswow64\WindowsPowerShell\v1.0\powershell.exe"),
        ("synchro64", r"C:\windows\system32\WindowsPowerShell\v1.0\powershell.exe"),
    )
    for name, executable in destinations:
        run("wineconsole", "--backend=user", executable, "-NoLogo", "-NoProfile", "-NonInteractive",
            "-ExecutionPolicy", "Bypass", "-File", f"{SETUP}\\probe.ps1", f"{SETUP}\\{name}.txt", status=37)
        receipt(setup / f"{name}.txt", f"{nonce}:{version}")


def chocolatey(files: dict, setup: Path, version: str, nonce: str) -> None:
    bootstrap = setup / "chocolatey" / "tools" / "chocolateyInstall.ps1"
    require(bootstrap.is_file(), "Chocolatey package is missing its vendor install script")
    run("wineconsole", "--backend=user", POWERSHELL, "-NoLogo", "-NoProfile", "-NonInteractive",
        "-ExecutionPolicy", "Bypass", "-File", f"{SETUP}\\chocolatey\\tools\\chocolateyInstall.ps1", timeout=300)
    expected = PREFIX / "drive_c/ProgramData/chocolatey/choco.exe"
    require(expected.is_file() and expected.stat().st_size > 0, "canonical Chocolatey executable is missing")
    for feature in ("powershellHost", "allowGlobalConfirmation"):
        run("wine", CHOCOLATEY, "feature", "disable", f"--name={feature}")
    features = run("wine", CHOCOLATEY, "feature", "list", "--limit-output").lower().splitlines()
    for feature in ("powershellHost", "allowGlobalConfirmation"):
        require(any(re.match(rf"^{feature.lower()}\|(disabled|false)(\||$)", line) for line in features),
                f"Chocolatey feature is not disabled: {feature}")
    require(run("wine", CHOCOLATEY, "--version").strip() == version, "unexpected Chocolatey version")
    feed = setup / "feed"
    feed.mkdir()
    shutil.copyfile(files["smoke"], feed / "cage-chocolatey-smoke.0.1.0.nupkg")
    os.environ["CAGE_CHOCOLATEY_SMOKE_RUN_ID"] = nonce
    flags = ("cage-chocolatey-smoke", "--source", f"{SETUP}\\feed", "--limit-output",
             "--no-progress", "--use-system-powershell", "-y")
    proof = PREFIX / "drive_c/ProgramData/Cage"
    names = ("chocolatey-smoke.sentinel", "chocolatey-smoke-install.json", "chocolatey-smoke-uninstall-proof.json")
    require(not any((proof / name).exists() for name in names), "local package proof did not start clean")
    require("cage-chocolatey-smoke" not in run("wine", CHOCOLATEY, "list", "--exact",
                                            "cage-chocolatey-smoke", "--limit-output").lower(),
            "local package was present before installation")
    run("wineconsole", "--backend=user", CHOCOLATEY, "install", *flags, "--version", "0.1.0", timeout=600)
    require((proof / names[0]).is_file(), "local package did not create its sentinel")
    marker = run("wine", "reg.exe", "query", r"HKCU\Environment", "/v", "CAGE_CHOCOLATEY_SMOKE")
    require(nonce in marker, "local package did not persist the current registry marker")
    installed = json.loads((proof / names[1]).read_bytes())
    require(all(installed.get(key) not in (None, "") for key in
                ("PSVersion", "ProcessPath", "Is64BitProcess", "helperCommand")), "package PowerShell evidence is incomplete")
    output = run("wine", CHOCOLATEY, "list", "--exact", "cage-chocolatey-smoke", "--limit-output")
    require("cage-chocolatey-smoke|0.1.0" in output.splitlines(), "local package installation was not observed")
    run("wineconsole", "--backend=user", CHOCOLATEY, "uninstall", *flags, timeout=600)
    removed = json.loads((proof / names[2]).read_bytes())
    require(installed.get("RunId") == removed.get("RunId") == nonce and removed.get("markerRemoved") is True,
            "Chocolatey uninstall receipt did not attest marker removal for this run")
    require(not (proof / names[0]).exists(), "local package sentinel remained after uninstall")
    output = run("wine", CHOCOLATEY, "list", "--exact", "cage-chocolatey-smoke", "--limit-output")
    require("cage-chocolatey-smoke" not in output.lower(), "local package remained installed")
    require(run("wine", CHOCOLATEY, "--version").strip() == version, "Chocolatey did not survive uninstall")
    for name in names[1:]:
        (proof / name).unlink(missing_ok=True)


def construct() -> None:
    inputs = json.loads((WORK / "inputs.json").read_bytes())
    versions = inputs["versions"]
    files = {name: WORK / "dependencies" / entry["filename"] for name, entry in inputs["inputs"].items()}
    files["smoke"] = WORK / "smoke.nupkg"
    os.environ.update(WINEPREFIX=str(PREFIX), WINEARCH="win64", WINEDLLOVERRIDES="mscoree,mshtml=")
    run("wineboot", "--init", timeout=180)
    os.environ.pop("WINEDLLOVERRIDES")
    setup = PREFIX / "drive_c/CageSetup"
    setup.mkdir()
    for name in ("framework", "powershell"):
        shutil.copyfile(files[name], setup / files[name].name)
    shutil.copyfile(WORK / "ManagedReceipt.cs", setup / "ManagedReceipt.cs")
    shutil.copytree(WORK / "chocolatey", setup / "chocolatey")
    shutil.copytree(WORK / "dotnet", PREFIX / "drive_c/Program Files/dotnet")
    converted = run("winepath", "-w", str(setup)).strip()
    require(converted.casefold() == SETUP.casefold(), "winepath did not resolve the owned setup directory")

    print("Installing the native .NET Framework", flush=True)
    run("wine", f"{SETUP}\\{files['framework'].name}", "/q", "/norestart", timeout=1200)
    registry(REGISTRY, "mscoree", "native")
    print("Installing PowerShell and checking its per-executable policy", flush=True)
    run("wine", "msiexec.exe", "/i", f"{SETUP}\\{files['powershell'].name}", "/qn", "/norestart",
        "USE_MU=0", "ENABLE_MU=0", "ENABLE_PSREMOTING=0", "REGISTER_MANIFEST=0",
        "ADD_PATH=1", "DISABLE_TELEMETRY=1", timeout=600)
    for name, value in (("amsi", ""), ("dwmapi", ""), ("mscoree", "builtin"), ("rpcrt4", "native,builtin")):
        registry(APP_REGISTRY, name, value)
    for name, arch, machine in (("synchro32", "syswow64", 0x14C), ("synchro64", "system32", 0x8664)):
        require(pe_machine(files[name]) == machine, "Synchro wrapper has the wrong PE machine")
        destination = PREFIX / "drive_c/windows" / arch / "WindowsPowerShell/v1.0/powershell.exe"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(files[name], destination)
        require(pe_machine(PREFIX / "drive_c/windows" / arch / "cmd.exe") == machine, "cmd.exe machine mismatch")
        marker = f"CAGE-NATIVE-{arch}"
        output = run("wine", rf"C:\windows\{arch}\cmd.exe", "/d", "/c", f"echo {marker} & exit /b 37", status=37)
        require(output.strip() == marker, f"native {arch} process did not enter the probe")
    nonce = uuid.uuid4().hex
    print("Proving managed and console behavior", flush=True)
    managed(setup, versions, nonce)
    powershell(setup, versions["powershell"], nonce)
    print("Proving Chocolatey bootstrap and offline package lifecycle", flush=True)
    chocolatey(files, setup, versions["chocolatey"], nonce)
    run("wineserver", "-w")
    shutil.rmtree(setup)
    persisted = run("wine", "reg.exe", "query", REGISTRY, "/v", "mscoree")
    require(any(line.split() == ["mscoree", "REG_SZ", "native"] for line in persisted.splitlines()),
            "stopped prefix did not retain the native CLR policy")
    (WORK / "workload-completed.json").write_text(json.dumps({
        "receiptToken": nonce, "checks": {
            "installer": True, "prePwshPolicy": True, "pathConversions": True,
            "nativePe32": True, "nativeAmd64": True, "nativeFramework": True, "modernDotnet": True,
            "pwsh": True, "synchroX86": True, "synchroX64": True, "featurePolicy": True,
            "chocolatey": True, "chocolateyLifecycle": True, "preparedFinalizer": True,
        },
    }))


if __name__ == "__main__":
    construct()
