# SPDX-License-Identifier: GPL-3.0-only
"""Opt-in, rootless Podman diagnostics for an already-installed Eagle carrier."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
from tempfile import TemporaryDirectory
import uuid

from builder.dependency_lock import EXACT_IMAGE, SHA256
from compat.static_analysis import AnalysisError, MAX_FILE, pe_identity


PROFILES = ('winrt', 'dwrite', 'com', 'wait', 'd2d', 'loader')


def diagnose(args):
    if not EXACT_IMAGE.fullmatch(args.image) or not all(SHA256.fullmatch(value) for value in (
            args.config_sha256, args.eagle_sha256, args.providers_sha256)):
        raise AnalysisError('Eagle diagnostics require an exact image, config, executable and provider manifest')
    if bool(args.target) != bool(args.profile) or bool(args.target) != bool(args.target_sha256):
        raise AnalysisError('trace requires a target, target SHA-256 and explicit provider profile')
    name = f'cage-eagle-{uuid.uuid4().hex}'
    try:
        engine = subprocess.check_output(['podman', 'info', '--format', '{{.Host.Security.Rootless}}'],
                                         text=True, timeout=30)
        if engine.strip() != 'true':
            raise AnalysisError('Eagle diagnostics require rootless Podman')
        observed, = json.loads(subprocess.check_output(['podman', 'image', 'inspect', args.image], timeout=30))
        if (observed.get('Digest'), observed.get('Id', '').removeprefix('sha256:'),
                observed.get('Os'), observed.get('Architecture')) != (
                args.image.split('@')[1], args.config_sha256, 'linux', 'amd64'):
            raise AnalysisError('local Eagle carrier differs from the pinned runner')
        with TemporaryDirectory(prefix='cage-eagle-') as temporary:
            directory = Path(temporary)
            (directory / 'diagnostic.py').write_bytes(Path(__file__).with_name('eagle_probe.py').read_bytes())
            machine = '-'
            if args.target:
                with os.fdopen(os.open(args.target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                        raise AnalysisError('diagnostic target must be a regular PE executable')
                    data = stream.read(MAX_FILE + 1)
                if len(data) > MAX_FILE or hashlib.sha256(data).hexdigest() != args.target_sha256:
                    raise AnalysisError('diagnostic target byte limit or SHA-256 check failed')
                _, kind, _, _, flags = pe_identity(data)
                if kind not in (0x14C, 0x8664) or flags & 0x2000:
                    raise AnalysisError('Eagle tracing requires a PE32 or AMD64 executable')
                machine = str(kind)
                (directory / 'target.exe').write_bytes(data)
            command = ['podman', 'run', '--name', name, '--rm', '--pull=never', '--network=none', '--read-only',
                       '--http-proxy=false',
                       '--security-opt=no-new-privileges', '--cap-drop=all', '--pids-limit=256', '--memory=2g',
                       '--tmpfs=/tmp:rw,nodev,nosuid,size=2g', '-v', f'{directory}:/input:ro,z',
                       '-e', 'HOME=/tmp', '-e', 'WINEPREFIX=/tmp/prefix', '-e', 'WINEDEBUG=-all',
                       '-e', 'WINEDLLOVERRIDES=mscoree,mshtml=', '--entrypoint=/lsiopy/bin/python3',
                       args.image, '/input/diagnostic.py', args.eagle_sha256, args.providers_sha256,
                       args.profile or '-', args.target_sha256 or '-', machine]
            result = json.loads(subprocess.check_output(command, timeout=145))
            if not isinstance(result, dict) or result.get('status') not in (
                    'capabilities-observed', 'events-observed', 'no-provider-events'):
                raise AnalysisError('Eagle produced an invalid diagnostic report')
    except subprocess.TimeoutExpired as exc:
        try:
            subprocess.run(['podman', 'rm', '-f', name], check=True, capture_output=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as cleanup:
            raise AnalysisError(f'Eagle diagnostic timed out; failed to confirm cleanup of {name}') from cleanup
        raise AnalysisError('Eagle diagnostic timed out') from exc
    except (OSError, subprocess.CalledProcessError, ValueError) as exc:
        raise AnalysisError(f'Eagle diagnostic failed: {exc}') from exc
    return {'schemaVersion': 'cage.eagle-diagnostic/v1', 'image': args.image,
            'configSha256': args.config_sha256, 'report': result}
