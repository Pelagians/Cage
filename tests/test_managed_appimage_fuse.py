import json
from pathlib import Path

import pytest

from artifact import managed_launch
from artifact.releases import ReleaseError
from runtime.desktop_launch import digest_json


def test_fuse_mount_snapshot_checks_mountpoint_source_and_owner(tmp_path):
    mount = tmp_path / 'owned mount'
    name = 'cage-test'
    escaped = str(mount).replace(' ', r'\040')
    record = (f'21 15 0:10 / {escaped} ro,nosuid,nodev - fuse.squashfuse {name} '
              f'ro,user_id={managed_launch.os.getuid()},group_id=1000')
    snapshot = managed_launch._mount_snapshot(mount, record)
    assert managed_launch._owned_fuse(snapshot, name)
    assert not managed_launch._owned_fuse(snapshot, 'other-source')
    assert not managed_launch._mount_snapshot(mount.parent / 'other', record)
    with pytest.raises(ReleaseError, match='stacked'):
        managed_launch._mount_snapshot(mount, f'{record}\n{record}')


def test_fuse_unavailable_does_not_fall_back(monkeypatch):
    monkeypatch.setattr(managed_launch, '_tool', lambda name: name)
    monkeypatch.setattr(managed_launch.os, 'access', lambda *args: False)
    monkeypatch.setattr(Path, 'is_char_device', lambda self: False)
    with pytest.raises(ReleaseError, match='accessible /dev/fuse'):
        with managed_launch.mount_appimage({}):
            pytest.fail('FUSE mount should have been refused')


def test_modified_appimage_refused_before_starting_daemon(monkeypatch, tmp_path):
    source = tmp_path / 'package.AppImage'
    source.write_bytes(b'changed')
    monkeypatch.setattr(managed_launch, '_tool', lambda name: name)
    monkeypatch.setattr(managed_launch.os, 'access', lambda *args: True)
    monkeypatch.setattr(Path, 'is_char_device', lambda self: True)
    monkeypatch.setattr(managed_launch.subprocess, 'Popen',
                        lambda *args, **kwargs: pytest.fail('started a daemon on modified data'))
    release = {'directory': str(tmp_path), 'entry': {'package': {'name': source.name, 'sha256': 'a' * 64}}}
    with pytest.raises(ReleaseError, match='package changed'):
        with managed_launch.mount_appimage(release):
            pytest.fail('modified AppImage should have been refused')


def test_modified_desktop_launcher_refused_even_with_unchanged_embedded_plan(tmp_path):
    app = 'com.example.App'
    recipe = {'name': 'signed'}
    plan = {'desktop': {'id': app}, 'state': {'launcherSha256': 'a' * 64}}
    metadata = tmp_path / 'usr/share/cage' / app
    metadata.mkdir(parents=True)
    (metadata / 'desktop.json').write_text(json.dumps(plan))
    (metadata / 'manifest.cage.json').write_text(json.dumps(recipe))
    launcher = tmp_path / 'usr/libexec/desktop_launch.py'
    launcher.parent.mkdir()
    launcher.write_text('modified')
    with pytest.raises(ReleaseError, match='launcher differs'):
        managed_launch._appimage_metadata({'entry': {'plan': plan, 'recipeDigest': digest_json(recipe)}}, tmp_path)
