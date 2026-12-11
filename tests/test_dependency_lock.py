import hashlib
import json
from pathlib import Path
import struct
import subprocess

import pytest

from builder.dependency_lock import compile_lock, observed_dependencies, read_document, read_lock, staged_inputs
from builder.bottles_import import import_bottles
from builder.executor import execute_inside_container
from core.manifest import Manifest, ManifestError


IMAGE = 'ghcr.io/pelagians/cage-wine@sha256:' + 'a' * 64
CONFIG = 'b' * 64
CATALOG_HASH = 'c' * 64


def definition(name):
    return {'operations': [{'type': 'files', 'mappings': [{'content': name, 'target': f'C:/{name}.txt'}]}],
            'verify': [{'type': 'check', 'file': {'path': f'C:/{name}.txt',
                                                 'sha256': hashlib.sha256(name.encode()).hexdigest()}}]}


def recipe(*refs, arch='win64'):
    modules = [{'type': 'dependency', 'ref': ref} if isinstance(ref, str) else ref for ref in refs]
    return {'schemaVersion': 'cage.app/v0', 'name': 'deps-test', 'version': '1', 'modules': modules,
            'runtime': {'provider': 'wine', 'version': '11.0', 'image': IMAGE},
            'compatibility': {'arch': arch}, 'build': {'network': 'none'}}


def catalog(**rows):
    return {'schemaVersion': 'cage.dependency-catalog/v1', 'dependencies': rows}


def test_prerequisites_and_servicing_remain_at_their_recipe_positions(tmp_path):
    old, new, support = 'framework@1/x86', 'framework@2/x86', 'support@1/neutral'
    entries = catalog(**{old: {**definition('early'), 'requires': [support]},
                         new: {**definition('upgrade'), 'requires': [support], 'replaces': [old]},
                         support: definition('support')})
    app = definition('app')['operations'][0]
    result = compile_lock(recipe(old, app, new), entries, CATALOG_HASH, CONFIG, tmp_path)
    assert [row['dependency'] for row in result['dependencyEvents']] == [support, old, new]
    assert result['manifest']['modules'][5]['mappings'][0]['content'] == 'app'
    assert result['dependencyEvents'][-1]['replaces'] == old
    path = tmp_path/'locked.json'
    path.write_text(json.dumps(result))
    manifest, config, inputs, events = read_lock(path, hashlib.sha256(path.read_bytes()).hexdigest(), tmp_path, None)
    assert config == CONFIG and not inputs
    assert events == result['dependencyEvents']
    assert len(manifest.modules) == 9


@pytest.mark.parametrize('reason', ['cycle', 'conflicting', 'unresolved', 'AMD64', 'unsupported'])
def test_bad_graph_or_operations_are_refused(tmp_path, reason):
    a, b = 'a@1/x86', 'b@1/amd64'
    entries = {a: definition('one'), b: definition('two')}
    raw = recipe(a, b)
    if reason == 'cycle':
        entries[a]['requires'] = [b]
        entries[b]['requires'] = [a]
    elif reason == 'conflicting':
        entries[a]['conflicts'] = [b]
    elif reason == 'unresolved':
        entries[a]['requires'] = ['missing@0/x86']
    elif reason == 'AMD64':
        raw = recipe(a, b, arch='win32')
    else:
        entries[a]['operations'] = [{'type': 'script', 'run': 'exit 1'}]
    with pytest.raises(ManifestError, match=reason):
        compile_lock(raw, catalog(**entries), CATALOG_HASH, CONFIG, tmp_path)


def test_exact_inputs_and_authorized_staging(tmp_path):
    exe = tmp_path/'fixture.exe'
    data = bytearray(96)
    data[:2] = b'MZ'
    struct.pack_into('<I4x', data, 60, 64)
    data[64:68] = b'PE\0\0'
    struct.pack_into('<H', data, 68, 0x14C)
    exe.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    entry = definition('ok')
    entry['operations'] = [{'type': 'install', 'source': exe.name, 'sha256': digest, 'settleWine': True,
                            'timeout': 30, 'environment': {'WINEDLLOVERRIDES': 'probe=n'}}]
    entry['sources'] = [{'id': 'fixture', 'type': 'installer', 'path': exe.name, 'sha256': digest,
                         'policy': 'bring-your-own-installer'}]
    ref = 'local@1/x86'
    value = compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
    lock = tmp_path/'lock.json'
    lock.write_text(json.dumps(value))
    key = hashlib.sha256(lock.read_bytes()).hexdigest()
    with pytest.raises(ManifestError, match='authorization'):
        read_lock(lock, key, tmp_path, None)
    grant = tmp_path/'use.json'
    grant.write_text(json.dumps({'schemaVersion': 'cage.dependency-use-authorization/v1', 'lockSha256': key,
                                 'operation': 'install-and-run-on-linux-wine', 'reviewReference': 'test only'}))
    _, _, inputs, _ = read_lock(lock, key, tmp_path, grant)
    with staged_inputs(tmp_path, inputs) as workspace:
        assert [p.name for p in workspace.iterdir()] == [exe.name]
        assert (workspace/exe.name).read_bytes() == data
    exe.write_bytes(b'changed')
    with pytest.raises(ManifestError, match='verification failed'):
        read_lock(lock, key, tmp_path, grant)
    with pytest.raises(ManifestError, match='changed while staging'):
        with staged_inputs(tmp_path, inputs):
            pytest.fail('modified bytes reached the build workspace')
    with pytest.raises(ManifestError, match='document SHA-256 mismatch'):
        read_document(lock, expected='d'*64)


def test_workspace_hash_is_not_post_install_evidence(tmp_path):
    ref = 'local@1/neutral'
    entry = definition('ok')
    entry['verify'][0]['file']['path'] = 'original-install-input.exe'
    with pytest.raises(ManifestError, match='prefix file'):
        compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)


def test_failure_cannot_become_dependency_construction(tmp_path):
    (tmp_path / 'metadata').mkdir()
    (tmp_path / 'build').mkdir()
    (tmp_path / 'build/build-plan.json').write_text('{"phases":[]}')
    evidence = tmp_path / 'metadata/step-evidence.json'
    event = {'dependency': 'sample@1/x86', 'moduleStart': 0, 'moduleEnd': 2}
    steps = [{'id': 'install', 'moduleType': 'windows-service', 'moduleIndex': 1, 'success': True},
             {'id': 'check', 'moduleIndex': 2, 'success': True}]
    evidence.write_text(json.dumps({'steps': steps}))
    with pytest.raises(ManifestError, match='complete observed operations'):
        observed_dependencies(tmp_path, [event], CATALOG_HASH)
    steps[0]['windowsService'] = {'windowsCode': 0, 'expectedState': True}
    steps[1]['success'] = False
    evidence.write_text(json.dumps({'steps': steps}))
    with pytest.raises(ManifestError, match='complete observed operations'):
        observed_dependencies(tmp_path, [event], CATALOG_HASH)


def test_bottles_import_refuses_unknown_actions_even_with_valid_review(tmp_path):
    manifest = tmp_path / 'local.json'
    manifest.write_text(json.dumps({'Steps': [{'action': 'set_windows', 'version': 'win7'}]}))
    review = tmp_path / 'review.json'
    review.write_text(json.dumps({'schemaVersion': 'cage.bottles-import-review/v1',
                                  'manifestSha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
                                  'ref': 'fixture@1/x86', 'installerBindings': {},
                                  'verify': definition('fixture')['verify']}))
    with pytest.raises(ManifestError, match='unsupported Bottles action'):
        import_bottles(manifest, review, hashlib.sha256(review.read_bytes()).hexdigest())


def test_missing_or_wrong_local_runner_cannot_start_locked_build(tmp_path, monkeypatch):
    manifest = Manifest.from_dict(recipe())
    for stdout, returncode, message in (
        ('', 1, 'cannot inspect'),
        (json.dumps([{'Digest': IMAGE.split('@')[1], 'Id': 'wrong', 'Os': 'linux',
                      'Architecture': 'amd64'}]), 0, 'differs'),
    ):
        def inspect(args, **kwargs):
            assert args == ['podman', 'image', 'inspect', IMAGE]
            result = subprocess.CompletedProcess(args, returncode, stdout)
            result.check_returncode()
            return result

        monkeypatch.setattr(subprocess, 'run', inspect)
        with pytest.raises(ManifestError, match=message):
            execute_inside_container(manifest, tmp_path, engine='podman', image_ref=IMAGE,
                                     locked_image_config=CONFIG)
