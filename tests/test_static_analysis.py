import json
import struct

import pytest

from compat import static_analysis as static


def pe(machine=0x8664, *, dll=False, managed=False):
    data = bytearray(0x800)
    data[:2] = b'MZ'
    struct.pack_into('<I', data, 60, 0x80)
    data[0x80:0x84] = b'PE\0\0'
    size = 240
    struct.pack_into('<HHIIIHH', data, 0x84, machine, 1, 0, 0, 0, size, 0x2000 if dll else 2)
    optional = 0x98
    struct.pack_into('<H', data, optional, 0x20B)
    struct.pack_into('<I', data, optional + 60, 0x200)
    struct.pack_into('<I', data, optional + 108, 16)
    struct.pack_into('<8sIIII', data, optional + size, b'.rdata', 0x600, 0x1000, 0x600, 0x200)
    if not dll:
        struct.pack_into('<II', data, optional + 112 + 8, 0x1000, 40)
        struct.pack_into('<I', data, 0x200 + 12, 0x1100)
        data[0x300:0x30a] = b'LOCAL.dll\0'
        struct.pack_into('<II', data, optional + 112 + 13*8, 0x1040, 64)
        struct.pack_into('<II', data, 0x240, 1, 0x1120)
        data[0x320:0x32f] = b'vcruntime140.dll'
        if managed:
            struct.pack_into('<II', data, optional + 112 + 14*8, 0x1180, 72)
            struct.pack_into('<IHHIII', data, 0x380, 72, 2, 5, 0x1200, 150, 1)
            data[0x400:0x404] = b'BSJB'
            struct.pack_into('<I', data, 0x40c, 12)
            data[0x410:0x41c] = b'v4.0.30319\0\0'
            moniker = b'.NETFramework,Version=v4.8'
            data[0x430:0x430+len(moniker)] = moniker
    return data


def test_static_managed_imports_are_advisory_and_resolve_only_matching_arch(tmp_path):
    exe = tmp_path/'hello.exe'
    exe.write_bytes(pe(managed=True))
    (tmp_path/'local.dll').write_bytes(pe(machine=0x14C, dll=True))
    (tmp_path/'hello.runtimeconfig.json').write_text(json.dumps({'runtimeOptions': {
        'framework': {'name': 'Microsoft.WindowsDesktop.App', 'version': '8.0.0'}}}))
    analysis = static.analyze(exe)
    app = next(row for row in analysis['inputs'] if row['path'] == 'hello.exe')
    assert app['clr']['targetHints'] == ['.NETFramework,Version=v4.8']
    assert app['imports'] == ['local.dll']
    assert app['delayImports'] == ['vcruntime140.dll']
    evidence = {'from': 'wine', 'sha256': 'd'*64}
    runner = static.validate_runner({'schemaVersion': 'cage.analysis-runtime-inventory/v1',
                                     'identity': {'image': 'wine@sha256:'+'a'*64, 'configSha256': 'b'*64},
                                     'libraries': {'amd64': {'vcruntime140.dll': evidence}}})
    proposal = static.propose(analysis, runner)
    assert [row['status'] for row in proposal['observations']] == [
        'architecture-mismatch', 'wine-provided', 'ambiguous', 'unresolved',
    ]
    assert proposal['observations'][1]['providerEvidence'] == evidence
    assert proposal['observations'][1]['optional'] == 'possible'
    assert proposal['observations'][1]['reviewCandidate'] is None
    assert static.propose(analysis)['observations'][1]['reviewCandidate']['family'] == 'visual-cpp-2015-2022'
    assert proposal['verifiedConstruction'] is False
    assert all(row['suggestedOperations'] == [] for row in proposal['observations'])


def test_analysis_limits_and_malformed_input(tmp_path, monkeypatch):
    (tmp_path/'setup.msi').write_bytes(b'\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1')
    (tmp_path/'broken.exe').write_bytes(b'MZwrong')
    (tmp_path/'link.exe').symlink_to(tmp_path/'broken.exe')
    result = static.analyze(tmp_path)
    assert {row['format'] for row in result['inputs']} == {'compound-document', 'malformed'}
    assert result['skipped']['symlinks'] == 1
    monkeypatch.setattr(static, 'MAX_FILES', 1)
    with pytest.raises(static.AnalysisError, match='file-count'):
        static.analyze(tmp_path)


def test_reviewed_catalog_proposes_only_matching_arch_and_observed_missing_export(tmp_path):
    binary = pe()
    struct.pack_into('<I', binary, 0x200, 0x1140)
    struct.pack_into('<QQ', binary, 0x340, 0x1160, 0)
    binary[0x362:0x36a] = b'Sample\0\0'
    path = tmp_path / 'probe.exe'
    path.write_bytes(binary)
    result = static.analyze(path)
    inventory = static.validate_runner({
        'schemaVersion': 'cage.analysis-runtime-inventory/v1',
        'identity': {'image': 'wine@sha256:' + 'a'*64, 'configSha256': 'b'*64},
        'libraries': {'amd64': {'local.dll': {'from': 'wine', 'sha256': 'd'*64,
                                             'exportsComplete': True, 'exports': ['Other']}}},
    })
    proposals = static.propose(result, inventory, {
        'example@1/x86': {'provides': ['local.dll']}, 'example@1/amd64': {'provides': ['local.dll']},
    })['observations']
    assert proposals[0]['missingExports'] == ['Sample']
    assert proposals[0]['suggestedOperations'] == [{'type': 'dependency', 'ref': 'example@1/amd64'}]
