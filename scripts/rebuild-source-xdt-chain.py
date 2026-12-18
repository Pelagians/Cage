#!/usr/bin/env python3
"""Reproduce the maintained source-XDT Chocolatey build offline."""
import argparse
from pathlib import Path

from foundations.mono.source_xdt import build_chain


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("inputs", "open_shim", "output"):
        parser.add_argument(argument, type=lambda value: Path(value).resolve())
    args = parser.parse_args()
    build_chain(args.inputs, args.open_shim, args.output)
