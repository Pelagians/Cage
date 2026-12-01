"""Validate the persisted registry of an owned Wine prefix before reuse."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import stat


WINE_PREFIX_PROVIDERS = frozenset({"wine", "staging", "wine-arm64ec"})


def registry_architecture(prefix: Path, expected: str | None = None) -> str:
    if any(path.is_symlink() for path in (prefix.absolute(), *prefix.absolute().parents)):
        raise ValueError("prefix registry root traverses a symlink")
    architectures = set()
    for name in ("system.reg", "user.reg", "userdef.reg"):
        try:
            descriptor = os.open(prefix / name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ValueError(f"Wine registry hive is not a regular file: {name}")
                header = stream.read(4096)
        except OSError as error:
            raise ValueError(f"Wine registry hive is missing or inaccessible: {name}") from error
        match = re.search(rb"^#arch=(win32|win64)\r?$", header, re.MULTILINE)
        if not header.startswith(b"WINE REGISTRY Version 2\n") or not match:
            raise ValueError(f"Wine registry hive has an invalid header: {name}")
        architectures.add(match[1].decode("ascii"))
    if len(architectures) != 1:
        raise ValueError("Wine registry hives disagree about prefix architecture")
    architecture = architectures.pop()
    if expected and architecture != ("win64" if expected == "wow64" else expected):
        raise ValueError(f"Wine prefix architecture is {architecture}, expected {expected}")
    return architecture


def _main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("prefix", type=Path)
    parser.add_argument("--arch")
    args = parser.parse_args()
    try:
        print(registry_architecture(args.prefix, args.arch))
    except ValueError as error:
        parser.exit(70, f"[cage] {error}\n")


if __name__ == "__main__":
    _main()
