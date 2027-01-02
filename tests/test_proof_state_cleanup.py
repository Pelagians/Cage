"""A stopped GUI trial must preserve its receipts, diagnostics and user data."""
from contextlib import nullcontext
import json
from pathlib import Path
import runpy
import sys

import pytest

from scripts.proof_diagnostics import gui_session, screenshot

SCRIPTS = Path(__file__).resolve().parents[1] / 'scripts'


@pytest.mark.parametrize('matches, complete', [(True, True), (False, True), (True, False)])
def test_update_cleanup_requires_matching_saved_generations(evidence, monkeypatch, matches, complete):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    proof = runpy.run_path(str(SCRIPTS / 'test-update.py'))
    from qualification import EvidenceError, qualification, recover

    identity = {'seed': 'fixture'}
    generations = {'schemaVersion': 'cage.desktop-generations/v1', 'active': 'prefix',
                   'generations': [{'prefix': 'prefix', 'identity': identity}]}
    document = evidence / 'document.txt'
    valid = matches and complete
    expected = nullcontext() if valid else pytest.raises(EvidenceError)
    with expected, qualification(evidence, 'result.json') as work:
        state = work / 'state'
        generation = state / 'prefix'
        windows = generation / 'drive_c/windows'
        generation.mkdir(parents=True)
        if complete:
            windows.mkdir(parents=True)
            (windows / 'runtime.dll').write_text('runtime fixture')
        (generation / '.cage-state.json').write_text(json.dumps(identity))
        (state / 'state.json').write_text(json.dumps(generations))
        document.write_text('preserved')
        proof['save_update_proof'](state, evidence, {
            'status': 'passed', 'generations': generations if matches else {'active': 'other'}})
    if not valid:
        assert generation.exists()
        recover(evidence)
    assert not work.exists()
    assert document.read_text() == 'preserved'
    assert (evidence / 'result.json').is_file() is valid


def test_gui_failure_reaps_its_launcher_and_preserves_diagnostics(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', '')  # No screenshot tool or access to a live desktop.
    state = tmp_path / 'state'
    state.mkdir()
    journal = state / 'transaction.json'
    journal.write_text('{"status":"pending"}')
    with pytest.raises(AssertionError, match='original') as error:
        with gui_session(tmp_path, state) as spawn:
            child = spawn('launch.log', [sys.executable, '-c', 'import time; time.sleep(60)'])
            raise AssertionError('original')
    assert child.poll() is not None
    assert 'diagnostics' in error.value.__notes__[0]
    assert (tmp_path / 'failure-transaction.json').read_bytes() == journal.read_bytes()


def test_update_install_failure_uses_disposable_store_and_preserves_donor(tmp_path, evidence, failed_proof):
    donor = tmp_path / 'producer'
    donor.mkdir()
    package = donor / 'input.flatpak'
    package.write_bytes(b'borrowed')
    package.with_suffix('.flatpak.json').write_text('{"plan":{"application":{"version":"1"}}}')
    flatpak = tmp_path / 'flatpak'
    flatpak.write_text('#!/bin/sh\n'
                       'if [ "$1" = config ] && [ "$FLATPAK_USER_DIR" = "$HOME/system" ]; then exit 0; fi\n'
                       '[ "$1" = install ] || exit 2\n'
                       'printf "%s\\n" "$HOME" "$FLATPAK_USER_DIR" "$FLATPAK_SYSTEM_DIR" >&2\n'
                       'echo partial > "$FLATPAK_USER_DIR/partial"\nexit 23\n')
    flatpak.chmod(0o700)
    failed_proof('test-update.py', 'flatpak', package, package, 'a', 'b',
                 PATH=str(tmp_path), FLATPAK_USER_DIR=str(donor))
    home, store, system = map(Path, (evidence / 'install.log').read_text().splitlines())
    assert system == donor and not (donor / 'partial').exists()
    assert package.read_bytes() == b'borrowed'
    assert not home.exists() and not store.exists()
    assert 'exit status 23' in (evidence / 'qualification.log').read_text()


def test_required_screenshot_failure_requests_retention(tmp_path, monkeypatch):
    monkeypatch.setenv('PATH', '')
    with pytest.raises(FileNotFoundError) as error:
        screenshot(tmp_path / 'required.png')
    assert error.value.retain_work
