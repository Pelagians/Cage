"""Desktop adapter for the ordered Chocolatey consumer operations."""
from contextlib import ExitStack
from dataclasses import replace
import hashlib
import os
import shlex
import shutil
import stat
from pathlib import Path
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from builder.chocolatey_inputs import MAX_NUPKG_BYTES, _nuspec, requests_for
from builder.pipeline import build_plan
from core.build_step import BuildStep
from runtime.desktop_launch import DesktopError, verify_inventory


def validate_requests(manifest):
    modules = [module for module in manifest.modules if module.type == "chocolatey"]
    if len(modules) != 1 or modules[0]._runtime_artifact() is not None:
        raise DesktopError("native Mono requires one Chocolatey module without an OCI foundation profile")
    try:
        source, _, requests = requests_for(manifest)
    except ValueError as exc:
        raise DesktopError(str(exc)) from exc
    if any(checksum is None for _, _, checksum in requests):
        raise DesktopError("native Mono requires a recipe SHA-512 for every offline package")
    return source, requests


def stage_feed(manifest, supplied, feed):
    """Snapshot mutable inputs. Only Flatpak's read-only extra-data uses feed=None."""
    source, requests = validate_requests(manifest)
    if feed is not None:
        feed.mkdir(mode=0o700)
    packages = {}
    available = {package.casefold() for package, _, _ in requests}
    for package, version, checksum in requests:
        filename = f"{package.casefold()}.{version}.nupkg"
        try:
            with ExitStack() as files:
                fd = os.open(Path(supplied) / filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                stream = files.enter_context(os.fdopen(fd, "rb"))
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_NUPKG_BYTES:
                    raise DesktopError(f"{package}: expected a bounded regular package")
                if feed is not None:
                    output = files.enter_context((feed / filename).open("x+b"))
                    shutil.copyfileobj(stream, output)
                    output.seek(0)
                    if not 0 < os.fstat(output.fileno()).st_size <= MAX_NUPKG_BYTES:
                        raise DesktopError(f"{package}: copied package exceeds the size bound")
                    stream = output
                if hashlib.file_digest(stream, "sha512").hexdigest() != checksum:
                    raise DesktopError(f"{package}: offline package SHA-512 mismatch")
                dependencies = _nuspec(stream, package, version)
                if feed is not None:
                    os.fchmod(stream.fileno(), 0o444)
        except (OSError, ValueError, BadZipFile, ParseError, KeyError) as exc:
            raise DesktopError(f"{filename}: {exc}") from exc
        missing = {item["id"] for item in dependencies if item["id"].casefold() not in available}
        if missing:
            raise DesktopError(f"{package}: missing exact offline dependencies: {', '.join(sorted(missing))}")
        packages[package] = {
            "authority": "recipe-pinned-sha512",
            "receipt": {"version": version, "packageHashAlgorithm": "SHA512", "packageHash": checksum},
            "dependencies": dependencies, "filename": filename,
        }
    return {"schemaVersion": "cage.chocolatey-verified-inputs/v1", "source": source,
            "installerPayloads": "outside-nupkg-verification", "packages": packages}


def native_plan(manifest, *, files=None, seed=None, feed=None):
    """Use the same readiness, install and export steps as the OCI consumer."""
    if files is not None:
        manifest = replace(manifest, modules=[
            replace(m, _native_files=files) if m.type == "chocolatey" else m for m in manifest.modules
        ])
    adoption = BuildStep([
        f'cp -a {shlex.quote(str(seed or "/native-seed"))}/. "$WINEPREFIX/"',
        # The shared smoke step uses winepath to reach its generated
        # feed. This is the offline sandbox root; export strips Z:.
        'ln -s / "$WINEPREFIX/dosdevices/z:"',
        'export CAGE_CHOCOLATEY_PREFIX_PATH="$WINEPREFIX/drive_c/ProgramData/chocolatey/choco.exe"',
        r"export CAGE_CHOCOLATEY_WINDOWS_PATH='C:\ProgramData\chocolatey\choco.exe'",
        'export CAGE_CHOCOLATEY_QUERY_LAUNCHER=wine CAGE_CHOCOLATEY_PACKAGE_LAUNCHER=wineconsole',
        f"export CAGE_CHOCOLATEY_VERIFIED_FEED={shlex.quote(str(feed or '/native-feed'))}",
        'touch "$WINEPREFIX/.cage-prefix-seeded"',
    ], "Adopt verified native Mono prefix once", kind="prefix-adopt")
    return build_plan(manifest, native_adoption=adoption)


def render(plan):
    lines = ["#!/bin/bash", "set -euo pipefail"]
    for op in plan:
        lines.append(f"printf '[cage] Operation %s\\n' {shlex.quote(op['id'])}")
        step = BuildStep(commands=op["commands"], description=op["description"],
                         environment=op.get("environment") or {}, working_dir=op.get("workingDir"),
                         timeout=op.get("timeout"), metadata=op.get("metadata") or {})
        lines.extend(step.to_shell_lines())
    return "\n".join(lines) + "\n"


def stage_seed(prefix, receipt, destination):
    from runtime.desktop_launch import copy_file
    shutil.copytree(prefix, destination, symlinks=True, copy_function=copy_file)
    verify_inventory(destination, receipt["inventory"])
    directory = "drive_c/ProgramData/chocolatey/"
    files = {entry["path"].removeprefix(directory): entry["sha256"]
             for entry in receipt["inventory"]
             if entry["type"] == "file" and entry["path"].startswith(directory)
             and entry["path"].lower().endswith((".exe", ".dll"))}
    if "choco.exe" not in files or "chocolatey.dll" not in files:
        raise DesktopError("native Mono seed is missing Chocolatey executables")
    # Match the existing interface's checksum syntax without accepting paths
    # whose literal spelling could change a sha256sum record.
    if any("\n" in name or "\\" in name for name in files):
        raise DesktopError("invalid Chocolatey binary path in native seed")
    return files
