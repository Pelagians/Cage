#!/usr/bin/env python3
"""Exercise a real AppImage in an isolated X11 desktop; never the user's session."""
from pathlib import Path
import json
import os
import sys

from flatpak_consumer import private_home
import proof_diagnostics as gui
from proof_diagnostics import ROOT, gui_session, screenshot, setup_command, wait_for_idle
from qualification import qualification, save_copy
from runtime.appimage_launch import file_hash
from runtime.desktop_launch import copy_file

EVIDENCE = Path(os.environ.get('CAGE_TEST_EVIDENCE', ROOT / 'dist/appimage-evidence')).absolute()


def exercise(package, work):
    private_home(work)
    original_hash = file_hash(package)
    data = work / 'consumer data café'
    data.mkdir()
    documents = EVIDENCE / 'documents with spaces'
    documents.mkdir()
    document = documents / 'AppImage café.txt'
    document.write_text('Original document\n')
    environment = {**os.environ, 'XDG_DATA_HOME': str(data)}
    # The caller selects FUSE or documented extraction fallback. The consumer
    # needs neither Wine nor Python: this Python process only drives GUI checks.
    if os.environ.get('CAGE_TEST_EXTRACT', '0') == '1':
        environment['APPIMAGE_EXTRACT_AND_RUN'] = '1'
    plan = json.loads(setup_command(EVIDENCE / 'info.log', [package, '--cage-info'], environment))
    installation = json.loads(setup_command(EVIDENCE / 'install.log', [package, '--cage-install'], environment))
    installed = Path(installation['installed'])
    assert file_hash(installed) == original_hash
    desktop = Path(installation['desktop'])

    state = data / 'cage/appimage' / gui.APP

    def close(process):
        gui.command('xdotool', 'key', '--clearmodifiers', 'alt+F4')
        gui.wait_closed(seconds=45)
        wait_for_idle(process, state, EVIDENCE / 'shutdown', 'notepad++.exe')

    with gui_session(EVIDENCE, state) as spawn:
        # Exercise the installed desktop entry, then launch the relocated source.
        process = spawn('launch-1.log', ['gio', 'launch', desktop, document], env=environment)
        assert process.wait(timeout=30) == 0
        gui.focus_document(document)
        expected = gui.save(document, 'Cage AppImage saved through the real application')
        gui.zoom_in()
        gui.command('xdotool', 'key', '--clearmodifiers', 'ctrl+s')
        screenshot(EVIDENCE / 'first-save.png')
        close(process)
        with gui.relaunch(state) as (config, zoom, generations):
            moved = copy_file(package, work / 'moved café % package.AppImage')
            process = spawn('relocated-launch.log', [moved, document], env=environment)
            gui.focus_document(document)
            gui.save(document, 'Relaunch verified', expected)
            screenshot(EVIDENCE / 'relaunch.png')
            close(process)
            assert process.wait(timeout=180) == 0
        assert file_hash(package) == original_hash and file_hash(installed) == original_hash
        setup_command(EVIDENCE / 'uninstall.log', [installed, '--cage-uninstall'], environment)
        assert not desktop.exists() and not installed.exists()
        assert config.exists() and document.read_text() == expected + 'Relaunch verified\n'
        save_copy(config, EVIDENCE / 'persisted-config.xml')
        result = {'generations': generations, 'schemaVersion': 'cage.appimage-functional-test/v0', 'status': 'passed',
            'packageSha256': original_hash, 'architecture': plan['target']['architecture'],
            'kernelPageSize': os.sysconf('SC_PAGE_SIZE'), 'host': gui.command('uname', '-srmo'),
            'install': True, 'desktopLaunch': True, 'save': True, 'relaunch': True, 'relocation': True,
            'sameStateGeneration': True, 'settingsZoom': zoom, 'uninstallRetainsState': True,
            'savedContents': document.read_text(), 'mode': 'extract-and-run' if environment.get('APPIMAGE_EXTRACT_AND_RUN') else 'FUSE',
            'privateRuntime': plan['target'].get('privateRuntime'),
            'legacyMinimumHostGlibc': plan['target'].get('minimumGlibc'), 'runtimeTarget': plan['target']}
        gui.save_result(EVIDENCE, result)


if __name__ == '__main__':
    with qualification(EVIDENCE, 'functional-test.json', 'first-save.png', 'relaunch.png', 'persisted-config.xml') as work:
        exercise(Path(sys.argv[1]).resolve(), work)
