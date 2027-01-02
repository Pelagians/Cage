"""Private, host-independent controls for monitor-aware desktop launch."""
from unittest.mock import patch

import pytest

from core.manifest import Manifest
from runtime import desktop_launch as launch
from tests.test_desktop_export import app


def recipe():
    raw = app()
    raw['desktop'].update(dpi=96, resolutionRegistry={
        'key': r'HKCU\Software\Example', 'width': 'Render Width', 'height': 'Render Height'})
    return raw


@pytest.mark.parametrize('bad', [None, {}, {'key': r'HKLM\System\Example'}, {'key': r'HKLM\Software\..\Test'},
                                 {'width': '/f'}, {'height': 'Render width'}, {'height': 'x\ny'}, {'extra': 1}])
def test_invalid_registry(bad):
    value = recipe()
    value['desktop']['resolutionRegistry'] = dict(value['desktop']['resolutionRegistry'], **bad) if bad else bad
    with pytest.raises(ValueError, match='resolutionRegistry'):
        Manifest.from_dict(value)


@pytest.mark.parametrize('bad', [True, 95, 385, '96'])
def test_invalid_dpi(bad):
    value = recipe()
    value['desktop']['dpi'] = bad
    with pytest.raises(ValueError, match='dpi'):
        Manifest.from_dict(value)


def test_follow_monitor_and_respect_explicit_dpi(tmp_path):
    raw = recipe()
    assert Manifest.from_dict(raw).to_dict()['desktop'] == raw['desktop']
    prefix = tmp_path / 'prefix'
    prefix.mkdir()
    plan = dict(display=True, desktop=raw['desktop'])
    with (patch.object(launch, 'host_dpi', return_value=192),
          patch.object(launch, 'monitor_size', side_effect=[(1680, 1050), (1600, 900)]),
          patch.object(launch, '_run_application', return_value=0) as run):
        for values in (['1680', '1050', '96'], ['1600', '900', '144']):
            launch.configure_display(plan, tmp_path, prefix, 'wine', 'server', {}, 7)
            assert [c.args[0][-2] for c in run.call_args_list] == values
            assert all(c.kwargs['locked'] and c.kwargs['lock_fd'] == 7 for c in run.call_args_list)
            (tmp_path / 'display.json').write_text('{"dpi":144}')
            run.reset_mock()


def test_failed_registry_prevents_launch(tmp_path):
    with (patch.object(launch, 'monitor_size', return_value=(1680, 1050)),
          patch.object(launch, '_run_application', return_value=1),
          pytest.raises(launch.DesktopError, match='width')):
        launch.configure_display(dict(display=True, desktop=recipe()['desktop']),
                                 tmp_path, tmp_path, 'wine', 'server', {}, 7)


def test_shared_rejects_unimplemented_defaults():
    from runtime.shared_flatpak.first_launch import compile_plan
    from tests.test_first_launch import COMMIT, REF, recipe as portable

    raw, _ = portable()
    raw['desktop']['resolutionRegistry'] = recipe()['desktop']['resolutionRegistry']
    with pytest.raises(launch.DesktopError, match='eager construction'):
        compile_plan(raw, REF, COMMIT)


def test_no_monitor_query_for_ordinary_apps(tmp_path):
    with (patch.object(launch, 'monitor_size', side_effect=AssertionError),
          patch.object(launch, 'host_dpi', return_value=96),
          patch.object(launch, '_run_application', return_value=0)):
        launch.configure_display(dict(display=True, desktop=app()['desktop']),
                                 tmp_path, tmp_path, 'wine', 'server', {}, 7)
