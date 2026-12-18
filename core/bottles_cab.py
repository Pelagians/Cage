# SPDX-License-Identifier: GPL-3.0-only
# Copyright 2025 mirkobrombin <brombin94@gmail.com>
# Adapted from bottles/backend/cabextract.py at
# bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8.
# Cage modifications (2026): exact selectors and content pins, stdout-only
# extraction, bounded nesting, and atomic delivery into a caller-resolved path.
# The GNU GPL version 3 text is in COPYING.
"""Extract an explicitly selected chain of CAB members."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import tempfile


def cab_members(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 4:
        raise ValueError('CAB extraction requires 1 to 4 pinned members')
    for item in value:
        if not isinstance(item, dict) or set(item) != {'path', 'sha256'}:
            raise ValueError('each CAB member requires path and sha256')
        name, digest = item['path'], item['sha256']
        if (not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9_][a-zA-Z0-9_. /-]{0,239}', name)
                or any(part in ('', '.', '..') for part in name.split('/'))):
            raise ValueError('CAB member must be a literal relative path')
        if not isinstance(digest, str) or not re.fullmatch(r'[a-f0-9]{64}', digest):
            raise ValueError('CAB member requires a lowercase SHA-256')
    return value


def extract_cab_chain(source, target, members, max_bytes, pe_architecture=None):
    members = cab_members(members)
    if not 1 <= max_bytes <= 256 * 1024**2:
        raise ValueError('CAB expanded-byte budget must be within 256 MiB')
    source, target = Path(source).absolute(), Path(target).absolute()
    if target.exists() or target.is_symlink() or target.parent.resolve() != target.parent:
        raise ValueError('CAB output requires a new file with an unlinked parent')
    tool = shutil.which('cabextract')
    if not tool:
        raise ValueError('CAB extraction requires cabextract on the selected runner')
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.cage-cab-', dir=target.parent) as scratch:
        for index, member in enumerate(members):
            if max_bytes <= 0:
                raise ValueError('CAB expanded-byte budget exhausted')
            with source.open('rb') as stream:
                header = stream.read(36)
            if (len(header) != 36 or header[:4] != b'MSCF'
                    or int.from_bytes(header[30:32], 'little') & 3):
                raise ValueError('expected a standalone cabinet; spanned CABs are unsupported')
            output = Path(scratch) / str(index)

            def file_limit():
                resource.setrlimit(resource.RLIMIT_FSIZE, (max_bytes, max_bytes))

            # Bottles uses cabextract -F with a glob and directory extraction.
            # Cage accepts a literal selector and only streams the selected bytes.
            with output.open('xb') as stream:
                subprocess.run([tool, '-s', '-F', member['path'], '-p', '-q', str(source)],
                               stdout=stream, stderr=subprocess.DEVNULL, timeout=25,
                               check=True, preexec_fn=file_limit)
            max_bytes -= output.stat().st_size
            with output.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            if digest != member['sha256']:
                raise ValueError(f'CAB member hash mismatch: {member["path"]}')
            source = output
        if pe_architecture:
            with output.open('rb') as stream:
                dos = stream.read(64)
                if len(dos) != 64 or dos[:2] != b'MZ':
                    raise ValueError('CAB DLL payload does not have a DOS header')
                offset = int.from_bytes(dos[60:64], 'little')
                stream.seek(offset)
                pe = stream.read(24)
            machine = {'x86': 0x14C, 'amd64': 0x8664}[pe_architecture]
            if (offset < 64 or len(pe) != 24 or pe[:4] != b'PE\0\0'
                    or int.from_bytes(pe[4:6], 'little') != machine
                    or not int.from_bytes(pe[22:24], 'little') & 0x2000):
                raise ValueError('CAB DLL payload architecture or DLL type does not match placement')
        os.link(output, target)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source')
    parser.add_argument('target')
    parser.add_argument('members', type=json.loads)
    parser.add_argument('max_bytes', type=int)
    parser.add_argument('--pe-architecture', choices=('x86', 'amd64'))
    args = parser.parse_args()
    try:
        extract_cab_chain(args.source, args.target, args.members, args.max_bytes, args.pe_architecture)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'cage CAB: {error}\n')
