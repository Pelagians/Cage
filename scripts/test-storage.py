#!/usr/bin/env python3
"""Verify staging cleanup and optionally preserve the original package sidecar."""
import json
from pathlib import Path
import sys

from qualification import prune_export, retire_stage

if __name__ == '__main__':
    match sys.argv[1:]:
        case ['--retire-stage', stage]:
            retire_stage(stage)
        case [context, receipt]:
            prune_export(context, Path(receipt), sidecar=True)
        case [context] if context != '--retire-stage':
            print(json.dumps(prune_export(context), indent=2))
        case _:
            sys.exit('Usage: test-storage.py CONTEXT [EVIDENCE.json] | --retire-stage PATH')
