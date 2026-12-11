#!/usr/bin/env python3
"""Exercise the host FUSE mount path using a tiny, application-free fixture."""
import errno
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from artifact.managed_launch import mount_appimage
from artifact.releases import hash_file
from runtime.desktop_launch import digest_json


def probe(result):
    device = Path('/dev/fuse')
    result['deviceIsCharacterDevice'] = device.is_char_device()
    if not result['deviceIsCharacterDevice']:
        raise RuntimeError('/dev/fuse is missing or is not a character device')
    os.close(os.open(device, os.O_RDWR | os.O_CLOEXEC))
    result['deviceOpened'] = True
    tool = shutil.which('squashfuse')
    if not tool:
        raise RuntimeError('runner has no squashfuse executable')
    result['fuseLibraries'] = [line.strip().split()[0] for line in
                               subprocess.check_output(['ldd', tool], text=True).splitlines()
                               if 'libfuse' in line]
    with tempfile.TemporaryDirectory(prefix='cage-fuse-probe-') as directory:
        work = Path(directory)
        app = 'io.github.Pelagians.Cage.FuseProbe'
        payload = work/'payload'
        metadata = payload/'usr/share/cage'/app
        metadata.mkdir(parents=True)
        (payload/'usr/lib/cage-native').mkdir(parents=True)
        helpers = payload/'usr/libexec'
        helpers.mkdir()
        launcher = helpers/'desktop_launch.py'
        launcher.write_text('# Inert mount-only test fixture\n')
        private = {'files': []}
        closure = {'privateRuntime': private, 'libraries': []}
        plan = {'desktop': {'id': app}, 'runtimeClosureDigest': digest_json(closure),
                'state': {'launcherSha256': hash_file(launcher)}}
        recipe = {'fixture': 'mount-only'}
        for path, value in ((metadata/'desktop.json', plan), (metadata/'manifest.cage.json', recipe),
                            (metadata/'native-dependencies.json', closure),
                            (helpers/'private-runtime.json', private)):
            path.write_text(json.dumps(value))
        squashfs = work/'payload.squashfs'
        subprocess.run(['mksquashfs', str(payload), str(squashfs), '-quiet', '-no-progress',
                        '-processors', '1', '-no-xattrs'], check=True, timeout=30)
        image = work/'probe.AppImage'
        # The host reader identifies type 2 without executing its header.
        image.write_bytes(b'\x7fELF\x02\x01\x01\x00AI\x02'.ljust(4096, b'\0') + squashfs.read_bytes())
        entry = {'package': {'name': image.name, 'sha256': hash_file(image)}, 'plan': plan,
                 'recipeDigest': digest_json(recipe)}
        with mount_appimage({'entry': entry, 'directory': str(work)}) as (mount, _):
            result['mountVerified'] = True
            assert (mount/'usr/libexec/desktop_launch.py').read_bytes() == launcher.read_bytes()
            try:
                (mount/'write-test').touch()
            except OSError as exc:
                if exc.errno != errno.EROFS:
                    raise
            else:
                raise RuntimeError('fixture mount unexpectedly writable')
            result['readOnly'] = True
        if mount.exists():
            raise RuntimeError('fixture mount directory remained after teardown')
        result['mountCleanup'] = True


if __name__ == '__main__':
    result = {'scope': 'host mount component; no workload execution', 'status': 'failed'}
    try:
        probe(result)
        result['status'] = 'passed'
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        result['error'] = str(exc)[-1500:]
        raise
    finally:
        Path(sys.argv[1]).write_text(json.dumps(result, indent=2) + '\n')
