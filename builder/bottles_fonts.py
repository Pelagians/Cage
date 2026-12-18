# SPDX-License-Identifier: GPL-3.0-only
# Copyright 2025 mirkobrombin <brombin94@gmail.com>
# Adapted from bottles/backend/managers/dependency.py at
# bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8.
# Cage modifications (2026): express installation and registration as existing
# ordered files/registry modules, with a local SHA-256 and no bottle state.

from pathlib import PurePosixPath
import re

from core.manifest import ManifestError


def font_operations(operation):
    if set(operation) != {'type', 'source', 'sha256', 'name'}:
        raise ManifestError('font requires source, sha256 and a registration name')
    source, digest, name = (operation[key] for key in ('source', 'sha256', 'name'))
    if (not isinstance(source, str) or not isinstance(digest, str)
            or not re.fullmatch(r'[a-f0-9]{64}', digest)
            or not isinstance(name, str) or not name.strip() or len(name) > 160):
        raise ManifestError('invalid font path, digest or registration name')
    basename = PurePosixPath(source).name
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._ -]{0,127}\.(?i:ttf|otf|ttc)', basename):
        raise ManifestError('font requires a named TTF, OTF or TTC file')
    return [
        {'type': 'files', 'mappings': [
            {'source': source, 'target': f'C:/windows/Fonts/{basename}', 'sha256': digest}]},
        {'type': 'registry', 'changes': [{'action': 'set', 'type': 'string',
            'key': r'HKLM\Software\Microsoft\Windows NT\CurrentVersion\Fonts', 'name': name, 'value': basename}]},
    ]
