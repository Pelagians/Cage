"""One offline storage cycle with Cage translator staging and a cold local Flatpak."""
import argparse
from contextlib import chdir
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from artifact.storage import usage
from builder.direct3d import stage
from core.manifest import Manifest
from core.modules.direct3d import RELEASES
from core.sources import sha256_file
from scripts.flatpak_consumer import private_home
from scripts.qualification import qualification
from tests.probes.direct3d_recipe import probe_recipe


def cycle(work, evidence, cache):
    home = private_home(work)
    os.environ.pop('DBUS_SESSION_BUS_ADDRESS', None)
    # Keep the single-use application independent of ordinary refs and data.
    app = 'local.cage.Storage' + uuid.uuid4().hex
    arch = platform.machine()
    platform_ref = f'{app}.Runtime/{arch}/stable'
    with (evidence / 'flatpak.log').open('x') as log:
        def flatpak(*args):
            print(*args, file=log, flush=True)
            proc = subprocess.run(['flatpak', *args], stdout=subprocess.PIPE, stderr=log, text=True, timeout=90)
            print(proc.stdout, file=log, flush=True)
            proc.check_returncode()
            return proc.stdout.strip()

        assert not flatpak('list', '--user')
        assert not (home / '.var/app' / app).exists()
        # Stage both reviewed archives using Cage's own size, archive and PE checks.
        pins = {r.sha256: cache / 'direct3d' / r.sha256 for r in RELEASES.values()}
        assert all(path.is_file() and sha256_file(path) == pin for pin, path in pins.items())
        for program in ('direct3d.exe', 'direct3d32.exe'):
            (work / program).write_bytes(b'fixture for recipe construction only')
        stage(Manifest.from_dict(probe_recipe()), work / 'dlls', cache)
        runtime = work / 'runtime'
        package = work / 'app'
        repo = work / 'repo'
        for folder in (runtime, package):
            (folder / 'files/bin').mkdir(parents=True)
            (folder / 'export').mkdir()
        # Build a tiny runtime from the host loader and libc. No system
        # runtime, remote or preinstalled application should be necessary.
        binary = '/usr/bin/echo'
        shutil.copy(binary, package / 'files/bin/witness')
        for library in re.findall(r'\s(/\S+)\s', subprocess.check_output(['ldd', binary], text=True)):
            target = runtime / 'files' / library.lstrip('/')
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(library, target)
        refs = f'runtime={platform_ref}\nsdk={platform_ref}\n'
        (runtime / 'metadata').write_text(f'[Runtime]\nname={app}.Runtime\n' + refs)
        (package / 'metadata').write_text(f'[Application]\nname={app}\n' + refs + 'command=witness\n')
        flatpak('build-export', '--runtime', '--files=files', repo, runtime, 'stable')
        flatpak('build-export', repo, package, 'stable')
        flatpak('remote-add', '--user', '--no-gpg-verify', 'fixture', repo)
        flatpak('install', '--user', '-y', '--noninteractive', '--no-related', 'fixture', app)
        commits = {ref: flatpak('info', '--user', '--show-commit', ref) for ref in (app, platform_ref)}
        assert all(re.fullmatch('[0-9a-f]{64}', value) for value in commits.values())
        assert flatpak('run', '--user', '--unshare=network', '--no-session-bus', app, app) == app
        assert (home / '.var/app' / app).is_dir()
        installed = usage(work)
        flatpak('uninstall', '--user', '-y', app, platform_ref)
        assert not flatpak('list', '--user')
        assert all(sha256_file(path) == pin for pin, path in pins.items())
        return dict(status='passed', arch=arch, commits=commits, installed=installed,
                    archives=list(pins), translators=usage(work / 'dlls'), uninstalled=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('evidence', type=Path)
    parser.add_argument('cache', type=Path, help='existing Cage cache containing direct3d/')
    args = parser.parse_args()
    evidence = args.evidence.absolute()
    cache = args.cache.resolve(strict=True)
    required = sum(r.size for r in RELEASES.values())
    with qualification(evidence, 'result.json', 'flatpak.log', minimum_bytes=required) as work, chdir(work):
        result = cycle(work, evidence, cache)
        (evidence / 'result.json').write_text(json.dumps(result, indent=2) + '\n')
