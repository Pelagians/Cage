import hashlib

import pytest

from builder.compatibility_history import plan_history
from builder.pipeline import build_plan
from core.manifest import Manifest, ManifestError


IMAGE = 'ghcr.io/pelagians/cage-wine@sha256:' + 'a' * 64


def recipe(tmp_path):
    installer = tmp_path / 'setup.exe'
    installer.write_bytes(b'test payload; planner does not execute this file')
    return {
        'schemaVersion': 'cage.app/v0', 'name': 'ordered-test', 'version': '1',
        'runtime': {'provider': 'wine', 'version': '11.0', 'image': IMAGE},
        'modules': [
            {'type': 'install', 'source': installer.name,
             'sha256': hashlib.sha256(installer.read_bytes()).hexdigest(), 'settleWine': True},
            {'type': 'files', 'mappings': [{'content': 'app', 'target': 'C:/test.txt'}]},
            {'type': 'install', 'source': installer.name, 'args': ['/upgrade']},
            {'type': 'check', 'file': {'path': 'C:/test.txt'}},
        ],
    }


def test_history_tracks_order_and_parent_not_final_installed_version(tmp_path):
    raw = recipe(tmp_path)
    manifest = Manifest.from_dict(raw)
    initial = plan_history(manifest, IMAGE, None, tmp_path)
    raw['modules'][1], raw['modules'][2] = raw['modules'][2], raw['modules'][1]
    reordered = plan_history(Manifest.from_dict(raw), IMAGE, None, tmp_path)
    assert initial['startingFoundation'] == 'bare-wine'
    assert not initial['verifiedResult']
    assert initial['rootSha256'] == reordered['rootSha256']
    assert initial['stages'][0] == reordered['stages'][0]
    assert initial['stages'][1]['planSha256'] != reordered['stages'][1]['planSha256']
    assert initial['stages'][-1]['operationSha256'] == reordered['stages'][-1]['operationSha256']
    assert initial['terminalSha256'] != reordered['terminalSha256']
    for earlier, later in zip(initial['stages'], initial['stages'][1:]):
        assert earlier['planSha256'] == later['parentSha256']
    steps = build_plan(manifest)
    install = next(step for step in steps if step['id'] == 'module-1-step-1')
    assert install['commands'][0].endswith('| sha256sum -c -')
    assert install['commands'][-1] == 'timeout --kill-after=5s 60s wineserver -w'


def test_history_requires_exact_runtime_and_refuses_modified_locked_input(tmp_path):
    manifest = Manifest.from_dict(recipe(tmp_path))
    with pytest.raises(ManifestError, match='exact OCI'):
        plan_history(manifest, 'cage-wine:rolling', None, tmp_path)
    (tmp_path / 'setup.exe').write_bytes(b'changed')
    with pytest.raises(ManifestError, match='sha256 mismatch'):
        plan_history(manifest, IMAGE, None, tmp_path)
