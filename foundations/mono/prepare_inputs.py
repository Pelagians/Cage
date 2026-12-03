"""Prepare the three filtered source inputs for an installed Cage producer."""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from zipfile import ZIP_STORED, ZipFile

from foundations.cfw.identity import digest
from foundations.mono.producer import record


def export_revision(work: Path, origin: str, revision: str, output: Path, paths: list[str]) -> None:
    work.mkdir()
    subprocess.run(["git", "init", "--quiet", work], check=True, timeout=30)
    subprocess.run(["git", "-C", work, "-c", "core.hooksPath=/dev/null", "fetch", "--quiet",
                    "--depth=1", "--no-tags", origin, revision], check=True, timeout=300)
    actual = subprocess.check_output(["git", "-C", work, "rev-parse", "FETCH_HEAD"], text=True, timeout=30).strip()
    if actual != revision:
        raise ValueError("source revision does not match the lock")
    with TemporaryDirectory(dir=work, prefix="archive-") as directory:
        intermediate = Path(directory) / "export.tar"
        subprocess.run(["git", "-C", work, "-c", "tar.umask=0002", "archive", "--format=tar",
                        "-o", intermediate, revision, "--", *paths], check=True, timeout=90)
        with intermediate.open("rb") as source, output.open("xb") as raw:
            subprocess.run(["gzip", "-n", "-6"], stdin=source, stdout=raw, check=True, timeout=90)


def prepare(destination: Path, work: Path, vendor_package: Path | None) -> None:
    base = record("inputs.json")
    open_lock = record("open-inputs.json")
    inputs = open_lock["inputs"]
    for name in ("source", "scoop"):
        dependency = inputs[name]
        filenames = ([".", ":(exclude)lib/PowerShell",
                      ":(exclude)src/chocolatey.resources/tools/shimgen.exe",
                      ":(exclude)src/chocolatey.resources/tools/shimgen.license.txt"] if name == "source"
                     else ["zig/shim.zig", "zig/version", "LICENSE", "UNLICENSE", "SPEC.md"])
        export_revision(work / name, dependency["origin"],
                        base["sourceRevision"] if name == "source" else open_lock["scoopRevision"],
                        work / dependency["filename"], filenames)
    original = base["inputs"]["chocolatey"]
    if vendor_package is None:
        vendor_package = work / original["filename"]
        subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
                        "--proto-redir", "=https", "--max-time", "120", "--output", vendor_package,
                        original["origin"]], check=True, timeout=130)
    if digest(vendor_package) != original["sha256"]:
        raise ValueError("official Chocolatey helper package does not match its input digest")
    filtered = work / inputs["chocolatey"]["filename"]
    # Stored members avoid different zlib implementations producing different
    # locked bytes for identical helper contents.
    with ZipFile(vendor_package) as source, ZipFile(filtered, "w") as output:
        for member in source.infolist():
            if (member.filename.startswith("tools/chocolateyInstall/")
                    and not member.filename.casefold().endswith(("/shimgen.exe", "/shimgen.license.txt"))):
                output.writestr(member, source.read(member), compress_type=ZIP_STORED)
    for name in ("source", "scoop", "chocolatey"):
        dependency = inputs[name]
        filename = dependency["filename"]
        if digest(work / filename) != dependency["sha256"]:
            raise ValueError(f"prepared {filename} failed its lock; use the pinned archive tool format")
        destination_file = destination / filename
        if destination_file.exists() and digest(destination_file) != dependency["sha256"]:
            raise ValueError(f"refusing to replace a different existing input: {destination_file}")
    for name in ("source", "scoop", "chocolatey"):
        filename = inputs[name]["filename"]
        if not (destination / filename).exists():
            (work / filename).replace(destination / filename)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--vendor-package", type=Path, help="Use a previously obtained official 2.7.4 nupkg")
    args = parser.parse_args()
    output = args.destination.resolve()
    output.mkdir(mode=0o700, parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output, prefix=".prepare-inputs-") as directory:
        prepare(output, Path(directory), args.vendor_package)


if __name__ == "__main__":
    main()
