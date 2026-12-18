"""Probe a pinned Eagle installation inside its own offline OCI runner."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


def sha(path, maximum):
    if not path.is_file() or path.stat().st_size > maximum:
        raise ValueError(f'invalid diagnostic component: {path.name}')
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def invoke(command, timeout):
    with open('/tmp/eagle-command.json', 'w+b') as output:
        result = subprocess.run(command, stdout=output, stderr=subprocess.DEVNULL, timeout=timeout)
        if result.returncode or output.tell() > 16 * 1024**2:
            raise ValueError('Eagle command failed or exceeded its report budget')
        output.seek(0)
        value = json.load(output)
    if value.get('status') is not True:
        raise ValueError('Eagle did not return a successful report')
    return value['data']


def probe(eagle_sha256, providers_sha256, profile, target_sha256, machine):
    root = Path('/opt/cage-wine').resolve(strict=True)
    eagle = root / 'bin/eagle'
    providers = root / 'share/eagle/providers.json'
    if sha(eagle, 1024**2) != eagle_sha256 or sha(providers, 1024**2) != providers_sha256:
        raise ValueError('Eagle executable or provider manifest digest mismatch')
    grant = json.loads(providers.read_bytes())
    if grant.get('schema') != 1 or grant.get('tracing') != 1:
        raise ValueError('unsupported Eagle tracing manifest')
    hashes = grant['provider_sha256']
    if not isinstance(hashes, dict) or not 1 <= len(hashes) <= 64:
        raise ValueError('invalid Eagle provider inventory')
    for item, expected in hashes.items():
        match = re.fullmatch(r'(i386|x86_64)/([a-z0-9._]+)', item)
        if not match:
            raise ValueError('invalid Eagle provider path')
        arch, dll = match.groups()
        if sha(root / f'lib/wine/{arch}-windows/{dll}.dll', 64 * 1024**2) != expected:
            raise ValueError(f'Eagle provider hash mismatch: {item}')
    native = invoke([str(eagle), 'capabilities'], 15)
    report = {'eagleSha256': eagle_sha256, 'providersSha256': providers_sha256,
              'profilesDeclared': grant['profiles'], 'debugArchitectures': native.get('debug_architectures', []),
              'nativeStaticAnalyzer': native.get('native_static_analyzer') is True}
    if profile == '-':
        report['status'] = 'capabilities-observed'
        return report
    major = {'332': '32', '34404': '64'}.get(machine)
    if major not in grant['profiles'].get(profile, []):
        raise ValueError('selected profile is not available for the target architecture')
    target = Path('/input/target.exe')
    if sha(target, 64 * 1024**2) != target_sha256:
        raise ValueError('diagnostic target changed')
    wine = str(root / 'bin/wine')
    subprocess.run([wine, 'wineboot', '--init'], check=True, timeout=60, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    subprocess.run([str(root / 'bin/wineserver'), '-w'], check=True, timeout=25)
    result = invoke([str(eagle), 'run', '--wine', wine, '--prefix', '/tmp/prefix',
                     '--session', '/tmp/session', '--timeout', '25', '--profile', profile, str(target)], 38)
    target_identity = result['manifest']['target_identity']
    if target_identity['sha256'] != target_sha256 or str(target_identity['machine']) != machine:
        raise ValueError('trace did not bind the reviewed target')
    events = result['providers']
    report.update(targetSha256=target_sha256, machine=int(machine), profile=profile, counts=result['counts'],
                  exits=result['exits'][:16], providerEvents=events[:128],
                  providerEventsOmitted=len(events[128:]) + result.get('provider_events_omitted', 0),
                  status='events-observed' if events else 'no-provider-events')
    return report


if __name__ == '__main__':
    try:
        print(json.dumps(probe(*sys.argv[1:])))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(f'cage Eagle: {error}')
