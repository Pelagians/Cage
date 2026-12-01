"""Offline construction plans and observation of the installed runner."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import platform
import shutil
import subprocess


ASSETS = Path(__file__).resolve().parent
SESSION = "cage.selkies-wayland/v1"


def canonical(value: dict) -> bytes:
    return (json.dumps(value, indent=2, sort_keys=True) + "\n").encode()


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(name: str) -> dict:
    return json.loads((ASSETS / name).read_bytes())


def definitions() -> list[dict]:
    targets = []
    for family, runner in record("runners.json").items():
        repository = "ghcr.io/pelagians/cage-wine"
        if family == "wine-staging":
            repository += "-staging"
        target = {
            "schemaVersion": "cfw.runner-target/v1", "family": family, "version": runner["version"],
            "wineVersion": runner["version"].split("-")[0],
            "image": f"{repository}@sha256:{runner['manifest']}", "configId": f"sha256:{runner['config']}",
            "candidateId": runner.get("candidateId"), "sourceRevision": runner.get("sourceRevision"),
            "profile": runner["profile"], "platform": "linux/amd64", "windowsArchitectures": ["pe32", "amd64"],
            "prefixArchitecture": "win64", "loaderMode": "split-unix", "sessionContract": SESSION,
        }
        targets.append({"target": target, "runnerFilesSha256": runner["filesSha256"]})
    return targets


def plan(definition: dict) -> dict:
    from core.chocolatey import asset_sha256

    sources = {
        name.name: digest(name) for name in sorted(ASSETS.iterdir())
        if name.is_file() and name.suffix in {".py", ".ps1", ".sh", ".cs"}
    }
    for name in ("runtime_artifact.py", "cage-chocolatey-smoke.0.1.0.nupkg", "fetch-verified.sh"):
        sources["consumer/" + name] = asset_sha256(name)
    construction = {
        "schemaVersion": "cage.cfw-construction/v1", **definition,
        "implementation": record("contract.json")["implementation"],
        "sourceSha256": hashlib.sha256(canonical(sources)).hexdigest(),
        "contractSha256": digest(ASSETS / "contract.json"),
        "dependencyLockSha256": digest(ASSETS / "inputs.json"),
    }
    return {
        **construction, "constructionSha256": hashlib.sha256(canonical(construction)).hexdigest(),
        "requiredProofs": record("contract.json")["requiredProofs"],
        "dependencies": record("inputs.json")["inputs"],
    }


def observe_runner() -> dict:
    programs = {}
    for name in ("wine", "wineboot", "winepath", "wineserver", "wineconsole"):
        resolved = shutil.which(name)
        if not resolved:
            raise ValueError(f"runner command is missing: {name}")
        path = Path(resolved).resolve(strict=True)
        programs[name] = {"path": str(path), "sha256": digest(path)}
    library = Path(programs["wine"]["path"]).parent.parent / "lib" / "wine"
    modules = {
        name: digest(library / name) for name in (
            "i386-unix/ntdll.so", "i386-windows/ntdll.dll", "x86_64-unix/ntdll.so", "x86_64-windows/ntdll.dll",
        ) if (library / name).is_file()
    }
    machine = platform.machine()
    wine = subprocess.run(["wine", "--version"], capture_output=True, text=True, timeout=15, check=True)
    server = subprocess.run(["wineserver", "--version"], capture_output=True, text=True, timeout=15, check=True)
    return {
        "platform": f"{platform.system().lower()}/{'amd64' if machine == 'x86_64' else machine}",
        "loaderMode": "split-unix" if "i386-unix/ntdll.so" in modules else "new-wow64",
        "wineVersion": wine.stdout.strip(), "wineserverVersion": server.stderr.strip(),
        "programs": programs, "loaderModules": modules,
    }


def verify_observation(construction: dict, observed: dict) -> None:
    target = construction["target"]
    suffix = " (Staging)" if target["family"] == "wine-staging" else ""
    server = f"Wine {target['wineVersion']}"
    actual = {key: observed[key] for key in ("programs", "loaderModules")}
    files = hashlib.sha256(json.dumps(actual, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    if (files != construction["runnerFilesSha256"] or observed["platform"] != target["platform"]
            or observed["loaderMode"] != target["loaderMode"]
            or observed["wineVersion"] != f"wine-{target['wineVersion']}{suffix}"
            or observed["wineserverVersion"] not in (server, server + suffix)):
        raise ValueError("runner executable/loader inventory differs from the exact construction definition")


if __name__ == "__main__":
    print(canonical(observe_runner()).decode(), end="")
