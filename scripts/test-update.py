#!/usr/bin/env python3
"""Real Notepad++ GUI update and rollback for Flatpak and AppImage.

Requires generation-aware baseline/candidate exports of pinned 8.8.8/8.8.9.
Runs in a private X11 desktop. Never uses the user's normal application state.
"""
from pathlib import Path
import argparse
import hashlib
import configparser
import json
import os
import subprocess
import sys
import zipfile

from flatpak_consumer import private_home
import proof_diagnostics as gui
from proof_diagnostics import ROOT, gui_session, screenshot, setup_command, shutdown_diagnostics, wait_for_idle
from qualification import EvidenceError, cleanup, qualification, save_copy, save_receipt
from artifact.storage import StorageError, real_path
from runtime.appimage_launch import file_hash
from runtime.desktop_launch import lifecycle_lock, _read_generations, prefix_dpi


def save_update_proof(state, evidence, result):
    """Confirm the durable report describes these stopped, verified generations."""
    try:
        with lifecycle_lock(state):
            if (result['status'] != 'passed' or not result['generations']
                    or result['generations'] != _read_generations(state)):
                raise EvidenceError('update proof differs from stopped state')
            for entry in result['generations']['generations']:
                windows = real_path(state / entry['prefix'] / 'drive_c/windows')
                if not windows.is_relative_to(real_path(state)) or not windows.is_dir():
                    raise EvidenceError('incomplete Windows generation in update proof')
            save_receipt(evidence / 'result.json', result)
    except (ValueError, OSError, KeyError, StorageError) as exc:
        raise EvidenceError('unable to verify update evidence') from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('format', choices=('flatpak', 'appimage'))
    parser.add_argument('baseline', type=Path)
    parser.add_argument('candidate', type=Path)
    parser.add_argument('archives', type=Path, nargs=2, help='Input archives in baseline/candidate order')
    args = parser.parse_args()
    evidence = Path(os.environ['CAGE_TEST_EVIDENCE']).absolute()
    with qualification(evidence, 'result.json', 'baseline.png', 'update.png', 'rollback.png',
                       'baseline-config.xml', 'updated-config.xml', 'rollback-config.xml') as work:
        exercise(args, evidence, work)


def exercise(args, evidence, work):
    kind = args.format
    baseline, candidate = args.baseline.resolve(), args.candidate.resolve()
    source_packages = {name: file_hash(package) for name, package in (('baseline', baseline), ('candidate', candidate))}
    versions = [json.loads(Path(str(package) + '.json').read_text())['plan']['application']['version']
                for package in (baseline, candidate)]
    # A producer installation can supply the pinned runtime. Never install
    # either application into it, or into the desktop user's installation.
    producer = os.environ.get('FLATPAK_USER_DIR') or os.environ.get('FLATPAK_SYSTEM_DIR')
    desktop_proof = os.environ.get('CAGE_TEST_DESKTOP_INTEGRATION') == '1'
    home = private_home(work, runtime=not (desktop_proof and kind == 'flatpak'))
    env = os.environ.copy()
    documents = home / 'Documents/Cage' if kind == 'flatpak' else evidence / 'documents'
    documents.mkdir(parents=True)
    document = documents / 'Update café.txt'
    document.write_text('original\n')
    readonly = None
    if desktop_proof:
        selected = evidence / 'selected files'
        selected.mkdir()
        document = selected / 'Read only café.txt'
        document.write_text('original read-only document\n')
        document.chmod(0o444)
        readonly = document
        (selected / 'unselected.txt').write_text('not selected for the sandbox')
    installed = None
    flatpak_desktop = None
    if kind == 'appimage':
        state = Path(env['XDG_DATA_HOME']) / 'cage/appimage' / gui.APP
        installed = json.loads(setup_command(evidence / 'install.log', [baseline, '--cage-install'], env))
    else:
        if producer:
            env['FLATPAK_SYSTEM_DIR'] = str(Path(producer).resolve())
        state = home / '.var/app' / gui.APP / 'data' / gui.APP
        setup_command(evidence / 'install.log', ['flatpak', 'install', '--user', '--noninteractive', '-y',
                                                '--no-related', '--no-deps', '--bundle', baseline], env)
        metadata = configparser.ConfigParser(interpolation=None)
        metadata.read_string(setup_command(evidence / 'metadata.log',
                                           ['flatpak', 'info', '--user', '--show-metadata', gui.APP], env))
        assert metadata['Application']['command'] == 'cage-desktop-launch'
        if desktop_proof:
            store = Path(env['FLATPAK_USER_DIR'])
            flatpak_desktop = store / 'exports/share/applications' / (gui.APP + '.desktop')
            contents = flatpak_desktop.read_text()
            assert '--file-forwarding' in contents and '@@ %F @@' in contents
            assert 'MimeType=text/plain;' in contents
            subprocess.run(['flatpak', 'run', '--user', '--command=python3', gui.APP, '-c',
                            'from pathlib import Path; import sys; assert not Path(sys.argv[1]).exists()',
                            str(readonly.parent / 'unselected.txt')], env=env, check=True)
    assert not (state / 'state.json').exists(), 'clean installation has unexpected application state'

    def prefix():
        record = json.loads((state / 'state.json').read_text())
        return state / record['active'] if record.get('schemaVersion') == 'cage.desktop-generations/v1' else state / 'prefix'
    def zoom():
        return gui.zoom(gui.editor_config(prefix()))
    def command(package, action=None):
        if kind == 'appimage':
            if not action and installed:
                return ['gio', 'launch', installed['desktop'], str(document)]
            return [str(package), *(['--cage-' + action] if action else []), '--', str(document)]
        if kind == 'flatpak':
            if action:
                previous = baseline if action == 'update' else candidate
                return [sys.executable, '-m', 'cage', 'rollback' if action == 'rollback' else 'update',
                        'flatpak', str(package), '--previous-package', str(previous),
                        '--cache-dir', str(work / 'package-cache'), str(document)]
            if flatpak_desktop:
                return ['gio', 'launch', str(flatpak_desktop), str(document)]
            return ['flatpak', 'run', '--user', gui.APP, str(document)]
    launches = 0
    def start(package, action=None):
        nonlocal launches
        creating = desktop_proof and not document.exists()
        process = spawn(f"{launches}-{action or 'launch'}.log", command(package, action), env=env, cwd=ROOT)
        launches += 1
        gui.focus_document(document, create=evidence / 'create-new-file-confirmation.png' if creating else None)
        return process
    executable = 'drive_c/Program Files/Notepad++/notepad++.exe'

    def close(process):
        gui.command('xdotool', 'key', '--clearmodifiers', 'alt+F4')
        details = evidence / f'shutdown-{launches}'
        try:
            assert process.wait(timeout=90) == 0, 'launcher failed; see retained log'
        except (AssertionError, subprocess.TimeoutExpired):
            with cleanup('capture shutdown diagnostics'):
                shutdown_diagnostics(process, details, executable, kernel=True)
            raise
        wait_for_idle(process, state, details, executable)
        assert (state / 'state.json').is_file(), 'application state is missing'
        gui.wait_closed(seconds=120)
        if kind == 'flatpak':
            gui.wait_for(lambda: gui.APP not in subprocess.check_output(['flatpak', 'ps', '--columns=application'],
                         env=env, text=True).splitlines(), 'Flatpak sandbox stopped', seconds=45)

    def executable_hash():
        assert not (prefix() / 'drive_c/Program Files/Notepad++/updater').exists()
        return file_hash(prefix() / executable)

    source_hashes = {}
    for version, source in zip(versions, args.archives):
        with zipfile.ZipFile(source) as archive:
            source_hashes[version] = hashlib.sha256(archive.read('notepad++.exe')).hexdigest()

    def dpi_check():
        if desktop_proof:
            assert prefix_dpi(prefix()) == 192, 'expected 2x logical DPI in the actual Wine prefix'
            assert '"Courier New"="Liberation Mono"' in (prefix() / 'user.reg').read_text(), 'Windows monospace fallback missing'
    with gui_session(evidence, state) as spawn:
        if desktop_proof:
            subprocess.run(['xrdb', '-merge'], input='Xft.dpi: 192\n', text=True, check=True)
            control = [str(baseline)] if kind == 'appimage' else ['flatpak','run','--user',gui.APP]
            subprocess.run([*control, '--cage-dpi', 'auto'], env=env, check=True)
            info = json.loads(subprocess.check_output([*control, '--cage-display-info'], env=env, text=True))
            assert info['hostDpi'] == 192, info
            if installed:
                assert 'MimeType=text/plain;' in Path(installed['desktop']).read_text()
        process = start(baseline)
        if desktop_proof:
            saved = documents / 'Saved As document.txt'
            # Use the pinned application's File > Save As accelerator. Ctrl+Shift+S
            # is Save All in Notepad++, so it cannot qualify Save As behavior.
            gui.command('xdotool','key','--clearmodifiers','alt+f')
            gui.command('xdotool','key','--clearmodifiers','a')
            screenshot(evidence / 'save-as-request.png')
            gui.wait_for(lambda: gui.command('xdotool','search','--onlyvisible','--name','^Save As$'), 'Save As dialog')
            gui.command('xdotool','key','--clearmodifiers','ctrl+a')
            gui.command('xdotool','type','--clearmodifiers','--delay','10','Z:'+str(saved).replace('/','\\'))
            screenshot(evidence / 'save-as-dialog.png')
            gui.command('xdotool','key','--clearmodifiers','Return')
            gui.wait_for(lambda: saved.exists(), 'Save As created new host document')
            document = saved
            gui.wait_for(lambda: saved.name in gui.command('xdotool','getwindowname',gui.window()), 'Save As returned to the document')
            gui.focus_editor(gui.window())
            assert readonly.read_text() == 'original read-only document\n'
        gui.save(document, 'saved before update', delay=10)
        gui.command('xdotool', 'keydown', '--clearmodifiers', 'ctrl')
        try:
            gui.command('xdotool', 'click', '4')
        finally:
            gui.command('xdotool', 'keyup', 'ctrl')
        screenshot(evidence / 'baseline.png')
        close(process)
        first = prefix()
        dpi_check()
        assert executable_hash() == source_hashes[versions[0]]
        original_zoom = zoom()
        assert original_zoom != '0'
        # Cross-host Wine seeds may map the current login's Documents to the
        # host. Exercise prefix-document migration in an ordinary seed account
        # instead; a proof fixture must never write through a host-folder link.
        local_folders = [p for p in first.glob('drive_c/users/*/Documents')
                         if p.is_dir() and not p.is_symlink() and not p.parent.is_symlink()
                         and p.resolve().is_relative_to(first.resolve())]
        assert local_folders, 'proof requires an ordinary in-prefix Documents directory'
        relative = local_folders[0].relative_to(first) / 'local.txt'
        (first / relative).write_text('prefix document before update')
        def transition(action, package, version, expected):
            process = start(package, action)
            gui.save(document, 'saved after ' + action, delay=10)
            screenshot(evidence / (action + '.png'))
            close(process)
            current = prefix()
            dpi_check()
            assert current != first and executable_hash() == source_hashes[version]
            assert zoom() == original_zoom, 'settings were not migrated'
            assert (current / relative).read_text() == expected
            return current

        def edit(package, text):
            process = start(package)
            gui.save(document, text, delay=10)
            close(process)

        updated = transition('update', candidate, versions[1], 'prefix document before update')
        (updated / relative).write_text('latest prefix document after update')
        edit(candidate, 'saved on updated relaunch')
        assert prefix() == updated
        restored = transition('rollback', baseline, versions[0], 'latest prefix document after update')
        assert restored != updated
        assert (first / relative).read_text() == 'prefix document before update'
        edit(baseline, 'saved on rollback relaunch')
        assert prefix() == restored
        assert document.read_text() == 'saved on rollback relaunch\n'
        if desktop_proof:
            previous = document
            document = documents / 'New from launcher café.txt'
            edit(baseline, 'new file created by the application')
            assert previous.read_text() == 'saved on rollback relaunch\n'
            assert readonly.read_text() == 'original read-only document\n'
            dpi_check()
            # A selected writable file outside the permanent Flatpak grant must
            # support in-place save and reopen, not just read-only import.
            document = readonly.parent / 'Writable café.txt'
            document.write_text('original writable document\n')
            edit(baseline, 'saved selected writable file')
            process = start(baseline)
            gui.command('xdotool','key','--clearmodifiers','ctrl+End')
            gui.command('xdotool','type','--clearmodifiers','--delay','10','reopened selected writable file')
            gui.command('xdotool','key','--clearmodifiers','ctrl+s')
            gui.wait_for(lambda: document.read_text() == 'saved selected writable file\nreopened selected writable file',
                         'selected writable file reopened and appended')
            close(process)
            assert readonly.read_text() == 'original read-only document\n'
            document = previous
        if installed:
            setup_command(evidence / 'uninstall.log', [installed['installed'], '--cage-uninstall'], env)
            assert (state / 'state.json').is_file()
        # Retain the exact proof inputs and migrated settings, independently
        # of the private installation, cache and generation trees.
        if kind == 'flatpak':
            retained = evidence / 'documents'
            for path in documents.iterdir():
                save_copy(path, retained / path.name)
            document = retained / document.name
        snapshots = {}
        for label, generation in (('baseline', first), ('updated', updated), ('rollback', restored)):
            snapshots[label] = (generation / relative).read_text()
            save_copy(gui.editor_config(generation), evidence / (label + '-config.xml'))
        result = {'status': 'passed', 'format': kind, 'architecture': os.uname().machine,
                  'sourceRevision': os.environ.get('CAGE_TEST_SOURCE_REVISION'),
                  'pageSize': os.sysconf('SC_PAGE_SIZE'), 'versions': [*versions, versions[0]],
                  'sourceExecutableHashes': source_hashes, 'settingsZoom': original_zoom,
                  'generations': json.loads((state / 'state.json').read_text()),
                  'externalDocument': document.name, 'externalDocumentContents': document.read_text(),
                  'prefixDocuments': snapshots,
                  'prefixDocumentsCarriedForward': True, 'originalGenerationsRetained': True,
                  'saveAndRelaunchAfterUpdateAndRollback': True}
        result.update(settingsPreserved=True,documentsPreserved=True,rollback=True)
        assert source_packages == {'baseline': file_hash(baseline), 'candidate': file_hash(candidate)}
        result['sourceArtifactHashes'] = source_packages
        if desktop_proof:
            result['desktopIntegration'] = {'mimeHandler': True, 'desktopFileForwarding': kind == 'flatpak', 'readOnlyOriginalPreserved': True, 'saveAs': True, 'newFileFromLauncher': True, 'selectedWritableSaveAndRelaunch': True, 'logicalDpi': 192, 'dpiPreservedAcrossUpdateAndRollback': True}
        save_update_proof(state, evidence, result)
        print(json.dumps(result, indent=2))


if __name__ == '__main__':
    main()
