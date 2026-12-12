"""Small application-specific GUI actions; package/state assertions stay shared."""
from pathlib import Path
import fcntl
import hashlib
import json
import os
import re
import shutil
import struct
import time
import xml.etree.ElementTree as ET


def claim_proof_state(state):
    """Reserve a fresh state directory before a disposable proof can use it."""
    if os.environ.get('CAGE_TEST_DISCARD_PREFIXES') != '1':
        return None
    state.mkdir(parents=True, mode=0o700)
    info = state.stat()
    return info.st_dev, info.st_ino


def retire_proof_windows(state, claim, evidence):
    """Retire only Windows runtime trees in a stopped, passing CI proof."""
    if claim is None:
        return
    from artifact.storage import StorageError, real_path
    from runtime.desktop_launch import DesktopError, _read_generations, lifecycle_lock

    receipt = evidence / 'result.json'
    with (evidence / 'proof-cleanup.log').open('x') as log:
        def record(**values):
            print(json.dumps(values, sort_keys=True), file=log, flush=True)

        try:
            real_path(state)
            if not state.is_dir():
                raise ValueError('claimed state is missing')
            with lifecycle_lock(state):
                info = state.stat()
                if (info.st_dev, info.st_ino) != claim:
                    raise ValueError('claimed state was replaced')
                saved = receipt.read_bytes()
                result = json.loads(saved)
                generations = _read_generations(state)
                if result.get('status') != 'passed' or not generations or result.get('generations') != generations:
                    raise ValueError('saved passing proof does not match stopped state')
                windows_paths = [real_path(state / entry['prefix'] / 'drive_c/windows')
                                 for entry in generations['generations']]
                if not all(path.is_dir() for path in windows_paths):
                    raise ValueError('a recorded generation has no Windows tree')
                record(status='started', resultSha256=hashlib.sha256(saved).hexdigest(),
                       notice='Disposable test state; removing runtime files makes generations non-runnable')
                for windows in windows_paths:
                    shutil.rmtree(windows)
                    record(removed=str(windows.relative_to(state)))
                record(status='complete', documentsAndStateRecordsRetained=True)
        except (OSError, ValueError, DesktopError, StorageError) as exc:
            record(status='stopped', reason=str(exc))


def share_test_windows(state, shared):
    """Optional Btrfs proof-space optimization; retain every independent file.

    Called only after successful normal shutdown. Never enabled by production
    or CI. Kernel equality checks keep differing Windows bytes unchanged.
    """
    source = os.environ.get('CAGE_TEST_SHARE_WINDOWS')
    if not source:
        return
    from runtime.desktop_launch import lifecycle_lock, _read_generations
    with lifecycle_lock(state):
        before = (state / 'state.json').read_bytes()
        for entry in _read_generations(state)['generations']:
            if entry['prefix'] in shared:
                continue
            windows = state / entry['prefix'] / 'drive_c/windows'
            for target in windows.rglob('*'):
                src = Path(source) / target.relative_to(windows)
                if target.is_symlink() or src.is_symlink() or not target.is_file() or not src.is_file():
                    continue
                size = target.stat().st_size
                if size < 1024**2 or size != src.stat().st_size:
                    continue
                with src.open('rb') as a, target.open('r+b') as b:
                    for offset in range(0, size, 16 * 1024**2):
                        length = min(16 * 1024**2, size - offset)
                        data = bytearray(struct.pack('=QQHHI', offset, length, 1, 0, 0)
                                         + struct.pack('=qQQiI', b.fileno(), offset, 0, 0, 0))
                        fcntl.ioctl(a.fileno(), 0xc0189436, data, True)
                        if struct.unpack_from('=i', data, 48)[0] not in (0, 1):
                            raise RuntimeError('extent verification refused')
            shared.add(entry['prefix'])
        assert before == (state / 'state.json').read_bytes()


class SumatraPDF:
    app_id = 'io.github.Pelagians.Cage.SumatraPDF'
    window_pattern = 'SumatraPDF'
    extension = '.pdf'
    executable = 'drive_c/Program Files/SumatraPDF/SumatraPDF.exe'

    def recovery_settings_fixture(self, prefix):
        """Non-default retained settings for an offline original-state fixture."""
        path = prefix / 'drive_c/users/Public/AppData/Local/SumatraPDF/SumatraPDF-settings.txt'
        if path.is_symlink() or not path.is_file():
            raise RuntimeError('original Sumatra settings seed must be an ordinary file')
        data = re.sub(r'(?m)^\s*ShowToolbar\s*=.*$', '', path.read_text())
        path.write_text(data.rstrip() + '\nShowToolbar = false\n')

    def fixture(self, path):
        # A deterministic two-page PDF, with no external fonts or fixture data.
        objects = [b'<< /Type /Catalog /Pages 2 0 R >>',
                   b'<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>',
                   b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 6 0 R >>',
                   b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> /Contents 7 0 R >>',
                   b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>']
        for page in (1, 2):
            content = f'BT /F1 24 Tf 48 700 Td (Cage PDF qualification page {page}) Tj ET\n'.encode()
            objects.append(b'<< /Length ' + str(len(content)).encode() + b' >>\nstream\n' + content + b'endstream')
        data = bytearray(b'%PDF-1.4\n'); offsets = [0]
        for number, body in enumerate(objects, 1):
            offsets.append(len(data)); data.extend(f'{number} 0 obj\n'.encode() + body + b'\nendobj\n')
        xref = len(data); data.extend(f'xref\n0 {len(offsets)}\n0000000000 65535 f \n'.encode())
        for offset in offsets[1:]:data.extend(f'{offset:010d} 00000 n \n'.encode())
        data.extend(f'trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode())
        path.write_bytes(data)

    def change_preference(self, gui):
        # Invoke the real command through its palette. Xvfb/Wine function-key
        # mappings vary; ordinary text input selects the same application action.
        gui.command('xdotool', 'key', '--clearmodifiers', 'ctrl+k')
        time.sleep(.5)
        gui.command('xdotool', 'type', '--clearmodifiers', '--delay', '50', '>toolbar')
        time.sleep(.5)
        gui.command('xdotool', 'key', '--clearmodifiers', 'Return')

    def preference(self, prefix):
        settings = prefix / 'drive_c/users/Public/AppData/Local/SumatraPDF/SumatraPDF-settings.txt'
        match = re.search(r'(?m)^\s*ShowToolbar\s*=\s*(true|false)\s*$', settings.read_text())
        return match[1] if match else None

    def save_keys(self, gui):
        gui.command('xdotool', 'key', '--clearmodifiers', 'ctrl+s')

    def validate_saved(self, path, expected):
        assert path.read_bytes() == expected and expected.startswith(b'%PDF-'), 'saved PDF bytes changed'


class NotepadPlusPlus:
    app_id = 'io.github.Pelagians.Cage.NotepadPlusPlus'
    window_pattern = 'Notepad\\+\\+'
    extension = '.txt'
    executable = 'drive_c/Program Files/Notepad++/notepad++.exe'

    def fixture(self, path):path.write_text('Cage shared onboarding workflow\n')

    def change_preference(self, gui):
        # The editor is already focused, with the pointer in its client area.
        # Use Notepad++'s documented Ctrl+wheel action instead of navigating a
        # newly opened native menu by item index before it is ready.
        gui.command('xdotool', 'keydown', '--clearmodifiers', 'ctrl')
        try:gui.command('xdotool', 'click', '4')
        finally:gui.command('xdotool', 'keyup', 'ctrl')

    def preference(self, prefix):
        matches = list(prefix.glob('drive_c/users/*/AppData/Roaming/Notepad++/config.xml'))
        return ET.parse(matches[0]).find(".//GUIConfig[@name='ScintillaPrimaryView']").get('zoom')

    def save_keys(self, gui):
        gui.command('xdotool', 'key', '--clearmodifiers', 'alt+f')
        gui.command('xdotool', 'key', '--clearmodifiers', 'a')

    def validate_saved(self, path, expected):assert path.read_bytes() == expected


WORKFLOWS = {'sumatrapdf': SumatraPDF, 'notepadplusplus': NotepadPlusPlus}
