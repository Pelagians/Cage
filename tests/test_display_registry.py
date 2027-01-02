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


@pytest.mark.parametrize("bad", ['{"dpi":true}', '{"dpi":95}', 'null', '{'])
def test_invalid_preference_precedes_resolution_writes(tmp_path, bad):
    (tmp_path / 'display.json').write_text(bad)
    with (patch.object(launch, 'monitor_size', return_value=(1920, 1080)),
          patch.object(launch, '_run_application', return_value=0) as run):
        with pytest.raises(ValueError):
            launch.configure_display(dict(display=True, desktop=recipe()['desktop']),
                                     tmp_path, tmp_path, 'wine', 'server', {}, 7)
        run.assert_not_called()


def test_display_info_tracks_recipe_auto_and_preserve(tmp_path, monkeypatch, capsys):
    import json
    desktop = dict(recipe()['desktop'], dpi=144)
    plan = dict(display=True, desktop=desktop, layout={}, target={}, seedDigest=launch.digest_json([]))
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    (tmp_path / 'seed-inventory.json').write_text('[]')
    monkeypatch.setenv('XDG_DATA_HOME', str(tmp_path))
    root = tmp_path / desktop['id']
    monkeypatch.setattr(launch, 'host_dpi', lambda: 192)
    monkeypatch.setattr(launch, 'monitor_size', lambda: (1920, 1080))
    for value, source, expected in [(None, 'recipe', 144), ('auto', 'host', 192),
                                    ('120', 'user', 120), ('preserve', 'preserve', None)]:
        if value:
            assert launch.launch(path, ['--cage-dpi', value]) == 0
        assert launch.launch(path, ['--cage-display-info']) == 0
        info = json.loads(capsys.readouterr().out)
        assert info['effectiveDpi'] == expected and info['dpiSource'] == source
        assert info['recipeDpi'] == 144 and info['hostDpi'] == 192
        assert info['preferenceExplicit'] == (value is not None)
        with patch.object(launch, '_run_application', return_value=0) as run:
            launch.configure_display(plan, root, root, 'wine', 'server', {}, 7)
            assert [c.args[0][-2] for c in run.call_args_list] == ['1920', '1080'] + (
                [] if expected is None else [str(expected)])


def test_xwayland_primary_and_fractional_scale(monkeypatch):
    import ctypes
    from unittest.mock import MagicMock
    x, rr = MagicMock(), MagicMock()
    x.XOpenDisplay.return_value = 1
    x.XDefaultRootWindow.return_value = 2
    x.XResourceManagerString.return_value = b"Xft.dpi: 143.75\n"
    def monitors(display, root, active, count):
        count._obj.value = 2
        return [MagicMock(primary=False, width=1024, height=768), MagicMock(primary=True, width=1920, height=1080)]
    rr.XRRGetMonitors.side_effect = monitors
    monkeypatch.setattr(ctypes, 'CDLL', lambda name: rr if 'randr' in name else x)
    assert launch.host_dpi() == 144 and launch.monitor_size() == (1920, 1080)
    x.XOpenDisplay.return_value = None
    assert launch.host_dpi() == 96
    with pytest.raises(launch.DesktopError, match='X11'):
        launch.monitor_size()


@pytest.mark.parametrize('bad', [None, [], '1024x768', [640, 480], [[1]], [[1, 2, 3]],
                                 [[False, 1]], [[800, 0]], [[-1, 768]], [[800.5, 600]],
                                 [[1280, 720], [65536, 1]]])
def test_reject_invalid_resolution_modes(bad):
    raw = recipe()
    raw['desktop']['resolutionRegistry']['modes'] = bad
    with pytest.raises(ValueError, match='resolutionRegistry.modes'):
        Manifest.from_dict(raw)


def test_choose_fitting_mode_on_each_launch(tmp_path):
    raw = recipe()
    raw['desktop']['resolutionRegistry']['modes'] = [
        [1280, 960], [1920, 1080], [1440, 900], [1680, 1050], [1280, 720]]
    plan = dict(display=True, desktop=Manifest.from_dict(raw).desktop)
    with (patch.object(launch, 'host_dpi', return_value=192),
          patch.object(launch, 'prefix_dpi', return_value=96),
          patch.object(launch, '_run_application', return_value=0) as run):
        for monitor, expected in [((3072, 1920), (1680, 1050)), ((1500, 950), (1440, 900)),
                                  ((1366, 768), (1280, 720)), ((1600, 1200), (1280, 960))]:
            with patch.object(launch, 'monitor_size', return_value=monitor):
                info = launch.resolve_display(plan, tmp_path, tmp_path)
                assert (info['monitorSize'], info['resolution']) == (monitor, expected)
                launch.configure_display(plan, tmp_path, tmp_path, 'wine', 'server', {}, 7)
                assert [call.args[0][-2] for call in run.call_args_list] == list(map(str, expected))
                run.reset_mock()
        with (patch.object(launch, 'monitor_size', return_value=(800, 600)),
              pytest.raises(launch.DesktopError, match='no configured resolution fits')):
            launch.configure_display(plan, tmp_path, tmp_path, 'wine', 'server', {}, 7)
        run.assert_not_called()


def test_equal_aspect_errors_prefer_more_pixels():
    # Both ratios are exactly 0.1 away from 16:10.
    modes = [[1500, 1000], [1360, 800]]
    for order in (modes, modes[::-1]):
        assert launch.select_resolution((1600, 1000), order) == (1500, 1000)
