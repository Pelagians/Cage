import copy
import json
from unittest.mock import Mock

import pytest

from artifact import authority, desktop_integration, release_install, release_v2
from runtime.desktop_launch import (DesktopError, commit_generation, inventory_tree, lifecycle_lock,
                                    plan_identity, prepare_generation, select_retained_generation,
                                    state_info, validate_runtime_update)


def make_generation(base, version):
    seed = base / version
    (seed / 'drive_c/App').mkdir(parents=True)
    (seed / 'drive_c/App/tool.exe').write_text(version)
    (seed / 'drive_c/users/Cage/Documents').mkdir(parents=True)
    (seed / 'drive_c/users/Cage/AppData/Roaming/Tool').mkdir(parents=True)
    inventory = inventory_tree(seed)
    from runtime.desktop_launch import digest_json

    plan = {'format': 'appimage', 'state': {'managerVersion': 2}, 'target': {'graphics': 'x11'},
            'application': {'name': 'demo', 'version': version}, 'seedDigest': digest_json(inventory),
            'capabilities': {'contractDigest': 'c' * 64},
            'foundation': {'construction': {'schemaVersion': 'cage.desktop-mono-construction/v2',
                                            'format': 'appimage', 'constructionSha256': 'a' * 64},
                           'producerReceiptSha256': 'b' * 64},
            'launch': {'entrypoint': 'C:/App/tool.exe'},
            'desktop': {'id': 'com.example.App', 'updates': {
                'profile': 'demo/v1', 'settings': ['drive_c/users/*/AppData/Roaming/Tool/settings'],
                'documents': ['drive_c/users/*/Documents']}}}
    return seed, inventory, plan


def test_native_v2_application_update_and_exact_retained_rollback(tmp_path):
    root = tmp_path / 'state'
    seed, inventory, old = make_generation(tmp_path, '1')
    next_seed, next_inventory, new = make_generation(tmp_path, '2')
    before = plan_identity(old)
    new['desktop']['updates']['nativeFoundationUpdateFrom'] = before
    after = plan_identity(new)
    assert before['seedDigest'] != after['seedDigest']
    assert validate_runtime_update(old, new) == {'from': before, 'to': after}
    with lifecycle_lock(root):
        baseline, pending = prepare_generation(seed, inventory, root, before, old, 'launch')
        assert pending is None
        documents = 'drive_c/users/Cage/Documents/notes.txt'
        settings = 'drive_c/users/Cage/AppData/Roaming/Tool/settings'
        (baseline / documents).write_text('prior notes')
        (baseline / settings).write_text('prior settings')
        restart, pending = prepare_generation(seed, inventory, root, before, old, 'launch')
        assert restart == baseline and pending is None
        with pytest.raises(DesktopError, match='already running'):
            with lifecycle_lock(root):
                pytest.fail('concurrent transition acquired the lock')
        with pytest.raises(DesktopError, match='unqualified'):
            prepare_generation(next_seed, next_inventory, root, after, new, 'launch')
        candidate, pending = prepare_generation(next_seed, next_inventory, root, after, new, 'update')
        assert candidate != baseline
        assert (candidate / 'drive_c/App/tool.exe').read_text() == '2'
        assert (candidate / documents).read_text() == 'prior notes'
        assert (candidate / settings).read_text() == 'prior settings'
        # An interrupted trial is not active and does not overwrite its predecessor.
        assert state_info(root, before)['state']['active'] == 'prefix'
        assert str(candidate.relative_to(root)) in state_info(root, before)['retainedCandidates']
        replacement, pending = prepare_generation(next_seed, next_inventory, root, after, new, 'update')
        assert replacement != candidate
        (replacement / documents).write_text('updated notes')
        commit_generation(root, pending)
        state = state_info(root, after)['state']
        assert state['active'] == str(replacement.relative_to(root))
        select_retained_generation(root, state, after, before)
        assert state_info(root, before)['state']['active'] == 'prefix'
        assert (baseline / documents).read_text() == 'prior notes'
        assert (replacement / documents).read_text() == 'updated notes'


@pytest.mark.parametrize('changed', ['foundation', 'target', 'format', 'capabilities'])
def test_native_v2_update_refuses_other_construction_contracts(tmp_path, changed):
    _, _, old = make_generation(tmp_path, '1')
    _, _, new = make_generation(tmp_path, '2')
    new['desktop']['updates']['nativeFoundationUpdateFrom'] = plan_identity(old)
    different = copy.deepcopy(new)
    different[changed] = {'foundation': {'construction': {'other': True}}, 'target': {'graphics': 'wayland'},
                          'format': 'flatpak', 'capabilities': {'contractDigest': 'd' * 64}}[changed]
    with pytest.raises(DesktopError, match='unqualified|qualified migration'):
        validate_runtime_update(old, different)


def test_native_v2_update_does_not_accept_modified_seed(tmp_path):
    root = tmp_path / 'state'
    seed, inventory, old = make_generation(tmp_path, '1')
    before = plan_identity(old)
    prepare_generation(seed, inventory, root, before, old, 'launch')
    next_seed, next_inventory, new = make_generation(tmp_path, '2')
    new['desktop']['updates']['nativeFoundationUpdateFrom'] = before
    (next_seed / 'drive_c/App/tool.exe').write_text('changed')
    with pytest.raises(DesktopError, match='inventory mismatch'):
        prepare_generation(next_seed, next_inventory, root, plan_identity(new), new, 'update')
    assert json.loads((root / 'state.json').read_text()) == before


@pytest.mark.parametrize('committed', [False, True])
def test_native_v2_release_recovery_matches_the_committed_generation(tmp_path, monkeypatch, committed):
    app, key = 'com.example.App', tmp_path / 'key'
    ledger, state_root = tmp_path / 'ledger', tmp_path / 'state'
    _, _, previous = make_generation(tmp_path, '1')
    _, _, candidate = make_generation(tmp_path, '2')
    candidate['desktop']['updates']['nativeFoundationUpdateFrom'] = plan_identity(previous)

    def release(digest, plan):
        return {'digest': digest, 'entry': {'format': 'appimage', 'identity': plan_identity(plan), 'plan': plan},
                'manifest': {'publisherKeySha256': 'c' * 64, 'application': {'id': app}}}

    old, new = release('a' * 64, previous), release('b' * 64, candidate)
    record = {'schemaVersion': release_v2.SCHEMA, 'applicationId': app, 'publisherKeySha256': 'c' * 64,
              'releases': [old['digest'], new['digest']], 'activeReleaseDigest': old['digest'],
              'previousReleaseDigest': None,
              'releaseBindings': {r['digest']: release_v2._binding(r) for r in (old, new)},
              'pending': {'action': 'update', 'target': new['digest'], 'previous': old['digest'],
                          'acceptedContractDigest': 'd' * 64}}
    active = new if committed else old
    state = {'active': 'active', 'generations': [{'prefix': 'active', 'identity': active['entry']['identity']}]}
    monkeypatch.setattr(authority, 'registered', lambda *_: ({'publisherKeySha256': 'c' * 64}, tmp_path, key))
    monkeypatch.setattr(release_v2.r, 'public_key', lambda *_: (None, 'c' * 64))
    monkeypatch.setattr(release_install, 'installation', lambda *_: ledger)
    monkeypatch.setattr(release_install, 'retained',
                        lambda cache, digest, *args: {r['digest']: r for r in (old, new)}[digest])
    monkeypatch.setattr(release_install, '_read', lambda *_: record)
    monkeypatch.setattr(release_install, '_state', lambda *_: state)
    monkeypatch.setattr(release_v2.managed_launch, 'state_root', lambda *_: state_root)
    monkeypatch.setattr(desktop_integration, 'install', lambda *_: {})
    install, acceptance = Mock(), Mock()
    monkeypatch.setattr(release_v2, '_install', install)
    monkeypatch.setattr(release_v2, '_save_acceptance', acceptance)

    result = release_v2.operate(app, key, 'appimage', tmp_path, action='recover')
    install.assert_called_once_with(record, active, ledger, restore=True)
    assert result['activeReleaseSha256'] == active['digest']
    assert record['previousReleaseDigest'] == (old['digest'] if committed else None)
    assert 'pending' not in record
    assert acceptance.call_count == int(committed)
