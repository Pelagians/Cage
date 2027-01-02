#!/usr/bin/env python3
"""Clean distro userland qualification of the actual AppImage, not a boot test."""
from pathlib import Path
import json
import os
import socket
import sys

from appimage_consumer import consumer_glibc, private_runtime_maps
import proof_diagnostics as gui
from proof_diagnostics import gui_session, screenshot
from qualification import qualification
from runtime.appimage_launch import file_hash


def exercise(package, image, evidence, work):
    libc = consumer_glibc(image)
    original_hash = file_hash(package)
    data, home, temporary = [work / name for name in ('data', 'home', 'temporary')]
    documents = evidence / 'documents'
    for path in (data, home, temporary, documents):
        path.mkdir()
    document = documents / 'Consumer café file.txt'
    document.write_text('Original consumer document\n')
    state = data / 'cage/appimage' / gui.APP
    argv = ['podman', 'run', '--rm', '--network', 'none', '--userns=keep-id',
        '--user', str(os.getuid()) + ':' + str(os.getgid()), '--hostname', socket.gethostname(),
        '--security-opt', 'label=disable',
        *[item for path in (data, home, temporary, documents) for item in ('-v', f'{path}:{path}:rw')],
        '-v', '/tmp/.X11-unix:/tmp/.X11-unix:ro', '-e', 'DISPLAY=' + os.environ['DISPLAY'],
        '-e', 'HOME=' + str(home), '-e', 'XDG_DATA_HOME=' + str(data),
        '-e', 'TMPDIR=' + str(temporary), '-e', 'APPIMAGE_EXTRACT_AND_RUN=1']
    if os.environ.get('XAUTHORITY'):
        auth = os.environ['XAUTHORITY']
        argv += ['-v', auth + ':/tmp/cage-xauthority:ro', '-e', 'XAUTHORITY=/tmp/cage-xauthority']
    consumer = [image, 'sh', '-ec',
             'if command -v wine || command -v python3; then '
             'echo "consumer must not have Wine or Python installed" >&2; exit 1; fi; exec "$@"',
             'cage-consumer']

    def launch(number, name):
        # Prove relocation without ever renaming or copying the caller's package.
        cidfile = work / f'launch-{number}.cid'
        guest = '/opt/' + name
        process = spawn(f'launch-{number}.log',
                        [*argv, '--cidfile', cidfile, '-v', f'{package}:{guest}:ro', *consumer, guest, str(document)],
                        cidfile=cidfile)
        gui.focus_document(document)
        return process, cidfile

    with gui_session(evidence, state) as spawn:
        process, cidfile = launch(1, package.name)
        maps = private_runtime_maps(cidfile.read_text().strip())
        expected = gui.save(document, 'Clean consumer AppImage saved')
        gui.command('xdotool', 'key', '--clearmodifiers', 'alt+F4')
        assert process.wait(timeout=180) == 0
        before = (state / 'state.json').read_bytes()
        process, _ = launch(2, 'Relocated café ' + package.name)
        gui.save(document, 'Consumer relaunch verified', expected)
        screenshot(evidence / 'relaunch.png')
        gui.command('xdotool', 'key', '--clearmodifiers', 'alt+F4')
        assert process.wait(timeout=180) == 0
        assert (state / 'state.json').read_bytes() == before
        assert file_hash(package) == original_hash
        result = {'packageSha256': original_hash, 'generations': json.loads(before),
            'schemaVersion': 'cage.appimage-consumer-test/v0', 'status': 'passed',
            'consumerImage': image, 'consumerImageId': gui.command('podman', 'image', 'inspect', '--format', '{{.Id}}', image),
            'consumerGlibc': libc, 'privateRuntimeMaps': maps, 'packageRelocated': True,
            'kernelPageSize': os.sysconf('SC_PAGE_SIZE'), 'bootedDistroQualification': False,
            'consumerWineInstalled': False, 'consumerPythonInstalled': False,
            'save': True, 'relaunch': True, 'sameStateGeneration': True, 'savedContents': document.read_text(),
            'mode': 'extract-and-run', 'host': gui.command('uname', '-srmo')}
        gui.save_result(evidence, result)


if __name__ == '__main__':
    evidence = Path(os.environ['CAGE_TEST_EVIDENCE']).absolute()
    with qualification(evidence, 'functional-test.json', 'relaunch.png') as work:
        exercise(Path(sys.argv[1]).resolve(), sys.argv[2], evidence, work)
