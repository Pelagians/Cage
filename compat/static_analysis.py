"""Bounded offline PE observations and advisory resolution for Cage."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import stat
import struct

from compat.eagle_hints import IMPORT_HINTS, engine_hints


MAX_FILE = 64 * 1024**2
MAX_FILES = 256
MAX_TOTAL = 256 * 1024**2
MACHINES = {0x14C: 'x86', 0x8664: 'amd64', 0xAA64: 'arm64', 0xA641: 'arm64ec'}
RULES = 'cage.import-hints/v1'
RUNTIME_HINTS = (
    (r'(?:msvcr|msvcp)100(?:_.*)?\.dll', 'visual-cpp-2010'),
    (r'(?:msvcr|msvcp)110(?:_.*)?\.dll', 'visual-cpp-2012'),
    (r'(?:msvcr|msvcp)120(?:_.*)?\.dll', 'visual-cpp-2013'),
    (r'(?:vcruntime|msvcp|concrt)140(?:_.*)?\.dll', 'visual-cpp-2015-2022'),
    (r'(?:d3dx[0-9]+|d3dcompiler|xaudio|xinput)[0-9_]*\.dll', 'legacy-directx'),
    (r'msxml[0-9]*\.dll', 'msxml'),
)


class AnalysisError(ValueError):
    pass


def _pe_offset(header):
    if len(header) < 64 or header[:2] != b'MZ':
        raise AnalysisError('missing MZ header')
    offset, = struct.unpack_from('<I', header, 60)
    if offset < 64:
        raise AnalysisError('invalid PE header offset')
    return offset


def _coff_header(header):
    if len(header) != 24 or header[:4] != b'PE\0\0':
        raise AnalysisError('invalid PE header offset or signature')
    return struct.unpack_from('<HHIIIHH', header, 4)


def pe_identity(data):
    offset = _pe_offset(data[:64])
    machine, sections, _, _, _, optional, flags = _coff_header(data[offset:offset + 24])
    return offset + 24, machine, sections, optional, flags


def pe_file_machine(path):
    """Read only the DOS and COFF headers for an architecture check."""
    with path.open('rb') as stream:
        stream.seek(_pe_offset(stream.read(64)))
        return _coff_header(stream.read(24))[0]


def anycpu_library(path):
    """Recognize PE32 IL-only libraries, with or without a strong name."""
    if path.suffix.lower() != '.dll':
        return False
    with path.open('rb') as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        return False
    try:
        info = pe_observations(data)
        optional = pe_identity(data)[0]
    except AnalysisError:
        return False
    clr = info['clr']
    return bool(data[optional:optional + 2] == b'\x0b\x01' and info['dll'] and clr
                and clr['anyCpu'] and clr.get('metadataVersion')
                and int(clr['flags'], 16) in (1, 9)
                and info['imports'] == ['mscoree.dll'] and not info['delayImports']
                and info['importSymbols'] == {'mscoree.dll': ['_CorDllMain']})


def pe_observations(data):
    optional, machine, count, size, flags = pe_identity(data)
    directory_start = optional + size
    if not 1 <= count <= 96 or size < 96 or directory_start + count * 40 > len(data):
        raise AnalysisError('invalid optional header or section table')
    magic, = struct.unpack_from('<H', data, optional)
    if magic not in (0x10B, 0x20B):
        raise AnalysisError('unsupported PE optional header')
    directories = optional + (96 if magic == 0x10B else 112)
    if directories > directory_start:
        raise AnalysisError('truncated PE directories')
    imagebase, = struct.unpack_from('<I' if magic == 0x10B else '<Q', data, optional + (28 if magic == 0x10B else 24))
    header_bytes, = struct.unpack_from('<I', data, optional + 60)
    number, = struct.unpack_from('<I', data, directories - 4)
    if number > (directory_start - directories) // 8:
        raise AnalysisError('truncated PE data directories')
    sections = []
    names = []
    for index in range(count):
        start = directory_start + index * 40
        name = data[start:start + 8].rstrip(b'\0').decode('ascii', errors='replace')
        vsize, rva, rawsize, offset = struct.unpack_from('<IIII', data, start + 8)
        if rawsize and (offset < header_bytes or offset + rawsize > len(data)):
            raise AnalysisError('section data escapes the file')
        names.append(name)
        sections.append((rva, max(vsize, rawsize), offset, rawsize))

    def mapped(rva, length):
        regions = [(offset + rva - start, offset + rawsize)
                   for start, extent, offset, rawsize in sections
                   if start <= rva < start + extent and rva + length <= start + rawsize]
        if 0 < rva and rva + length <= min(header_bytes, len(data)):
            regions.append((rva, min(header_bytes, len(data))))
        if len(regions) != 1 or rva < 0:
            raise AnalysisError('unmapped or ambiguous PE virtual address')
        return regions[0]

    def directory(index):
        return struct.unpack_from('<II', data, directories + index * 8) if index < number else (0, 0)

    symbols = {}
    symbol_slots = 0

    def imports(index, width, name_offset):
        nonlocal symbol_slots
        rva, length = directory(index)
        if not rva and not length:
            return []
        if length < width:
            raise AnalysisError('short PE import directory')
        offset, end = mapped(rva, length)
        result = set()
        for cursor in range(offset, min(offset + length, end, offset + width * 2048) - width + 1, width):
            descriptor = data[cursor:cursor + width]
            if not any(descriptor):
                return sorted(result)
            address, = struct.unpack_from('<I', descriptor, name_offset)
            if index == 13:
                attributes, = struct.unpack_from('<I', descriptor)
                if attributes & ~1:
                    raise AnalysisError('invalid delay-import attributes')
                if not attributes:
                    address -= imagebase
            name, limit = mapped(address, 1)
            stop = data.find(b'\0', name, min(limit, name + 261))
            value = data[name:stop] if stop != -1 else b''
            if not re.fullmatch(rb'[A-Za-z0-9._+ -]{1,260}', value):
                raise AnalysisError('invalid DLL import name')
            library = value.decode('ascii').casefold()
            result.add(library)
            # The IAT may already be bound. Decode the lookup table only.
            lookup, = struct.unpack_from('<I', descriptor, 16 if index == 13 else 0)
            if lookup:
                bias = imagebase if index == 13 and not attributes else 0
                stride = 4 if magic == 0x10B else 8
                ordinal_bit = 1 << (8 * stride - 1)
                table, limit = mapped(lookup - bias, stride)
                imported = symbols.setdefault(library, set())
                for slot in range(table, min(limit, table + 2048 * stride) - stride + 1, stride):
                    symbol_slots += 1
                    if symbol_slots > 16384:
                        raise AnalysisError('PE import lookup budget exceeded')
                    pointer = int.from_bytes(data[slot:slot + stride], 'little')
                    if not pointer:
                        break
                    if pointer & ordinal_bit:
                        imported.add(f'#{pointer & 0xffff}')
                    else:
                        start, end = mapped(pointer - bias, 3)
                        stop = data.find(b'\0', start + 2, min(end, start + 259))
                        spelling = data[start + 2:stop] if stop >= 0 else b''
                        if not re.fullmatch(rb'[!-~]{1,256}', spelling):
                            raise AnalysisError('invalid PE import symbol')
                        imported.add(spelling.decode('ascii'))
                    if len(imported) > 2048:
                        raise AnalysisError('PE import symbol budget exceeded')
                else:
                    raise AnalysisError('unterminated or oversized PE import lookup table')
        raise AnalysisError('unterminated or oversized PE import directory')

    result = {'format': 'pe', 'architecture': MACHINES.get(machine, f'unknown-0x{machine:04x}'),
              'dll': bool(flags & 0x2000), 'imports': imports(1, 20, 12),
              'delayImports': imports(13, 32, 4), 'clr': None}
    result['importSymbols'] = {library: sorted(names) for library, names in sorted(symbols.items())}
    clr, length = directory(14)
    if clr or length:
        if length < 24:
            raise AnalysisError('short CLR header')
        offset, _ = mapped(clr, 24)
        _, major, minor, metadata, metadata_size, clr_flags = struct.unpack_from('<IHHIII', data, offset)
        result['clr'] = {'headerVersion': f'{major}.{minor}', 'flags': f'0x{clr_flags:08x}',
                         'anyCpu': machine == 0x14C and bool(clr_flags & 1) and not bool(clr_flags & 2)}
        if metadata and metadata_size >= 16:
            start, _ = mapped(metadata, metadata_size)
            if data[start:start + 4] != b'BSJB':
                raise AnalysisError('invalid CLR metadata signature')
            version_length, = struct.unpack_from('<I', data, start + 12)
            if version_length > min(metadata_size - 16, 256):
                raise AnalysisError('invalid CLR metadata version length')
            result['clr']['metadataVersion'] = data[start + 16:start + 16 + version_length].rstrip(b'\0').decode('ascii', 'replace')
            monikers = re.findall(rb'\.(?:NETFramework|NETCoreApp|NETStandard),Version=v[0-9.]{1,12}',
                                  data[start:start + min(metadata_size, 2 * 1024**2)])
            result['clr']['targetHints'] = sorted({value.decode('ascii') for value in monikers})
    known_packers = {'upx0', 'upx1', '.aspack', '.themida'}
    result['packedHint'] = bool(known_packers.intersection(name.casefold() for name in names))
    result['engineHints'] = engine_hints(data)
    return result


def _frameworks(value):
    if isinstance(value, dict):
        value = [value]
    if not isinstance(value, list):
        return []
    return [{'name': row['name'], 'version': row['version']} for row in value[:32]
            if isinstance(row, dict) and all(isinstance(row.get(k), str) and len(row[k]) <= 128 for k in ('name', 'version'))]


def _observe(path, data):
    name = path.name.casefold()
    if data.startswith(b'MZ'):
        return pe_observations(data)
    if name.endswith(('.runtimeconfig.json', '.deps.json')):
        if len(data) > 2 * 1024**2:
            raise AnalysisError('managed configuration exceeds 2 MiB')
        config = json.loads(data)
        if not isinstance(config, dict):
            raise AnalysisError('managed configuration must be an object')
        if name.endswith('.deps.json'):
            target = config.get('runtimeTarget', {})
            return {'format': 'dotnet-deps', 'runtimeTarget': target.get('name') if isinstance(target, dict) else None}
        options = config.get('runtimeOptions', {})
        if not isinstance(options, dict):
            raise AnalysisError('invalid runtimeOptions')
        return {'format': 'dotnet-runtimeconfig', 'frameworks': _frameworks(options.get('framework'))
                + _frameworks(options.get('frameworks')), 'includedFrameworks': _frameworks(options.get('includedFrameworks'))}
    if name.endswith('.manifest'):
        # No XML expansion or external resource resolution. Report only a hint.
        return {'format': 'adjacent-manifest', 'sideBySideHint': b'assemblyIdentity' in data[:2 * 1024**2]}
    if data.startswith(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1'):
        return {'format': 'compound-document', 'msiCandidate': name.endswith('.msi'), 'inspection': 'container-only'}
    if data.startswith((b'PK\x03\x04', b'7z\xbc\xaf\x27\x1c', b'MSCF')):
        return {'format': 'archive', 'inspection': 'not extracted'}
    return {'format': 'unknown'}


def analyze(target):
    target = Path(target)
    if target.is_symlink() or not (target.is_file() or target.is_dir()):
        raise AnalysisError('analysis requires a regular application file or directory')
    root = target if target.is_dir() else target.parent
    pending = [(root, 0)]
    paths = [] if target.is_dir() else [target]
    skipped = {'symlinks': 0, 'depth': 0, 'oversizedNeighborDirectory': False}
    seen_entries = 0
    while pending:
        directory, depth = pending.pop()
        # Bound directory enumeration as well as the number of accepted files.
        entries = []
        for entry in directory.iterdir():
            entries.append(entry)
            seen_entries += 1
            if seen_entries > MAX_FILES:
                if target.is_dir():
                    raise AnalysisError('analysis file-count limit exceeded')
                skipped['oversizedNeighborDirectory'] = True
                entries = [root / name for name in (target.stem + '.runtimeconfig.json',
                                                     target.stem + '.deps.json', target.name + '.manifest')]
                break
        for path in sorted(entries):
            if path.is_symlink():
                skipped['symlinks'] += 1
            elif target.is_dir() and path.is_dir():
                if depth == 4:
                    skipped['depth'] += 1
                else:
                    pending.append((path, depth + 1))
            elif path.is_file() and (target.is_dir() or path.stem == target.stem or path.suffix.casefold() == '.dll' or
                    path.name in {target.stem + '.runtimeconfig.json', target.stem + '.deps.json'}):
                if path != target:
                    paths.append(path)
    files, total, import_count = [], 0, 0
    for path in sorted(paths):
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise AnalysisError('analysis input changed from a regular file')
            data = stream.read(MAX_FILE + 1)
        total += len(data)
        if len(data) > MAX_FILE or total > MAX_TOTAL:
            raise AnalysisError('analysis byte budget exceeded')
        row = {'path': path.relative_to(root).as_posix(), 'sha256': hashlib.sha256(data).hexdigest()}
        try:
            row.update(_observe(path, data))
        except (AnalysisError, ValueError, RecursionError) as exc:
            row.update(format='malformed', issue=str(exc))
        import_count += (len(row.get('imports', ())) + len(row.get('delayImports', ()))
                         + sum(map(len, row.get('importSymbols', {}).values())))
        if import_count > 32768:
            raise AnalysisError('analysis import-count limit exceeded')
        files.append(row)
    return {'schemaVersion': 'cage.static-analysis/v1', 'rules': RULES,
            'analyzerSha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            'inputs': files, 'skipped': skipped, 'scope': 'static observations only; no target execution'}


def propose(analysis, runner=None, catalog=None):
    """Compare imports with an expressly supplied runtime inventory; never install."""
    observations = []
    supplied = runner.get('libraries', {}) if runner else {}
    bundled = {}
    for row in analysis['inputs']:
        if row.get('dll'):
            file = Path(row['path'])
            bundled.setdefault((str(file.parent), file.name.casefold()), set()).add(row['architecture'])
    for row in analysis['inputs']:
        for name in sorted(set(row.get('imports', ())) | set(row.get('delayImports', ()))):
            local = bundled.get((str(Path(row['path']).parent), name), ())
            provided = supplied.get(row['architecture'], {}).get(name)
            status = 'unresolved'
            if row['architecture'] in local:
                status = 'bundled'
            elif local:
                status = 'architecture-mismatch'
            elif provided:
                status = {'wine': 'wine-provided', 'foundation': 'foundation-provided',
                          'prior-operation': 'installed'}[provided['from']]
            missing = []
            if provided and not local and provided.get('exportsComplete') is True:
                missing = sorted(set(row.get('importSymbols', {}).get(name, ())) - set(provided['exports']))
                if missing:
                    status = 'missing-exports'
            delayed_only = name not in row['imports']
            hint = ('.NET activation; inspect CLR and deployment model' if name == 'mscoree.dll'
                    else 'Visual C++ runtime family; inspect exact imports/version' if re.match(r'(vcruntime|msvcp|msvcr)\d', name)
                    else 'DirectX/media interface; check the selected runtime first' if re.match(r'(d3dx|d3dcompiler|xaudio|xinput)', name)
                    else 'COM or WinRT interface; import does not establish which provider is needed'
                    if name in {'ole32.dll', 'combase.dll', 'windows.foundation.dll'}
                    else None)
            family = next((family for pattern, family in RUNTIME_HINTS if re.fullmatch(pattern, name)), None)
            review = None
            if family and not provided and status != 'bundled':
                review = {'family': family, 'architecture': row['architecture'],
                          'nextEvidence': 'observe the loaded provider or reproduce missing exports on the selected runner',
                          'acquisition': 'requires an exact catalog pin, verified local inputs and applicable use rights'}
            suggested = []
            if status in {'unresolved', 'missing-exports'} and not delayed_only:
                suggested = [{'type': 'dependency', 'ref': pin}
                             for pin, entry in sorted((catalog or {}).items())
                             if pin.rsplit('/', 1)[1] == row['architecture'] and name in entry.get('provides', [])]
            evidence = ({key: value for key, value in provided.items() if key != 'exports'} if provided else None)
            observations.append({'importer': row['path'], 'library': name, 'architecture': row['architecture'],
                                 'status': status, 'providerEvidence': evidence, 'hint': hint,
                                 'eagleHint': IMPORT_HINTS.get(name),
                                 'missingExports': missing,
                                 'importKind': 'delay-only' if delayed_only else 'load-time',
                                 'optional': 'possible' if delayed_only else 'unknown',
                                 'confidence': 'ambiguous' if status == 'unresolved' else 'observed inventory',
                                 'reviewCandidate': review,
                                 'suggestedOperations': suggested})
        clr = row.get('clr')
        if clr and any(hint.startswith('.NETFramework,') for hint in clr.get('targetHints', [])):
            observations.append({'assembly': row['path'], 'architecture': row['architecture'],
                                 'status': 'ambiguous', 'targetHints': clr['targetHints'],
                                 'alternatives': ['Wine Mono', 'native .NET Framework'],
                                 'confidence': 'CLR string hint; runtime activation must be verified',
                                 'suggestedOperations': []})
        if row['format'] == 'dotnet-runtimeconfig':
            for deployment, field in (('framework-dependent', 'frameworks'), ('included-framework', 'includedFrameworks')):
                for framework in row[field]:
                    observations.append({'configuration': row['path'], 'framework': framework, 'deployment': deployment,
                                         'status': 'bundled-declared' if deployment == 'included-framework' else 'unresolved',
                                         'confidence': 'declared by application configuration',
                                         'acquisition': 'verify runtime version, architecture and applicable source rights',
                                         'suggestedOperations': []})
    return {'schemaVersion': 'cage.dependency-proposal/v1', 'runner': runner.get('identity') if runner else None,
            'verifiedConstruction': False, 'observations': observations}


def validate_runner(inventory):
    identity = inventory.get('identity')
    libraries = inventory.get('libraries')
    digest = r'[a-f0-9]{64}'
    if (inventory.get('schemaVersion') != 'cage.analysis-runtime-inventory/v1'
            or not isinstance(identity, dict)
            or not isinstance(identity.get('image'), str)
            or not re.fullmatch(r'[^@\s]+@sha256:' + digest, identity['image'])
            or not isinstance(identity.get('configSha256'), str)
            or not re.fullmatch(digest, identity['configSha256'])
            or not isinstance(libraries, dict)):
        raise AnalysisError('runtime observations require an exact image and config inventory')
    for arch, entries in libraries.items():
        if arch not in MACHINES.values() or not isinstance(entries, dict):
            raise AnalysisError('invalid runtime inventory architecture')
        for name, receipt in entries.items():
            if (not re.fullmatch(r'[a-z0-9._+-]+\.dll', name) or not isinstance(receipt, dict)
                    or receipt.get('from') not in {'wine', 'foundation', 'prior-operation'}
                    or not isinstance(receipt.get('sha256'), str) or not re.fullmatch(digest, receipt['sha256'])):
                raise AnalysisError('invalid runtime library observation')
            if receipt.get('exportsComplete') is True:
                exports = receipt.get('exports')
                if not isinstance(exports, list) or len(exports) > 8192 or any(
                        not isinstance(item, str) or not re.fullmatch(r'[!-~]{1,256}', item) for item in exports):
                    raise AnalysisError('invalid complete export inventory')
    return inventory
