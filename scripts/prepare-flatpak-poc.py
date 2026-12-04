#!/usr/bin/env python3
"""Acquire the pinned POC source, then reuse Cage's safe media staging."""
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.manifest import load_manifest
from core.sources import prepare_portable_source


def main():
    manifest = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml")
    result = prepare_portable_source(manifest, workspace=ROOT, stage_name="notepadplusplus-portable")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
