"""Collect actual provider events through cage eagle on the exact Experimental carrier."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


IMAGE = ('ghcr.io/pelagians/cage-wine@sha256:'
         'f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f')
CONFIG = '449256499284be67fbf0c084fed0e8c5efb2049c093a089b35364abd2bd5c5d4'
EAGLE = 'e7c5d66690242f4a615dcb177bae714c67964a1551bb312780fca3ec06fb97e0'
PROVIDERS = 'b8304a1fa71671399630326d8a31b3c885333ae21287c26989959a4eb08ae09d'
UPSTREAM = ('https://raw.githubusercontent.com/bottlesdevs/wine/'
            'dcb4e370d61aa17887903fcf61cad1a9859dd09d/eagle/tests/provider.c')
PROBE_SHA256 = '72891dea5ea634bff3dc925bbeb3d9eb5a673ea56ca13b7cadffeb55b8476492'


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def qualify(output):
    with TemporaryDirectory(prefix='cage-carrier-events-') as directory:
        root = Path(directory)
        upstream = root / 'provider.c'
        subprocess.run(['curl', '--fail', '--silent', '--show-error', '--max-time', '40',
                        '--max-filesize', '65536', '-o', str(upstream), UPSTREAM], timeout=50, check=True)
        if sha(upstream) != PROBE_SHA256:
            raise RuntimeError('upstream provider probe differs from the reviewed source')
        subprocess.run(['podman', 'pull', IMAGE], check=True, timeout=450)
        cage = [sys.executable, '-m', 'cage', 'eagle', '--image', IMAGE, '--config-sha256', CONFIG,
                '--eagle-sha256', EAGLE, '--providers-sha256', PROVIDERS]
        capabilities = json.loads(subprocess.check_output(cage, timeout=160))
        all_cases = []
        try:
            for triplet, architecture in [('i686', 332), ('x86_64', 34404)]:
                gcc = f'{triplet}-w64-mingw32-gcc'
                pair = root / f'{triplet}-winrt-dwrite.exe'
                other = root / f'{triplet}-com-wait.exe'
                original = Path(__file__).resolve().parents[1] / 'tests/probes/eagle_provider_events.c'
                subprocess.run([gcc, str(upstream), '-o', str(pair), '-lruntimeobject', '-ldwrite', '-luuid'],
                               check=True, timeout=60)
                subprocess.run([gcc, str(original), '-o', str(other), '-lole32'], check=True, timeout=60)
                for profile, exe, event in [('winrt', pair, 'winrt.activation'), ('dwrite', pair, 'dwrite.alpha_texture'),
                                            ('com', other, 'CoGetClassObject'), ('wait', other, 'WaitEnd')]:
                    result = json.loads(subprocess.check_output(
                        [*cage, '--profile', profile, '--target', str(exe), '--target-sha256', sha(exe)], timeout=160))
                    all_cases.append(result)
                    value = result['report']
                    if (value['machine'] != architecture or value['status'] != 'events-observed'
                            or not any(e['data'].get('event') == event for e in value['providerEvents'])
                            or not any(e['code'] == 0 for e in value['exits'])):
                        raise RuntimeError(f'no matching event and successful process for {triplet}/{profile}')
        finally:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps({'capabilities': capabilities, 'cases': all_cases}, indent=2) + '\n')


if __name__ == '__main__':
    qualify(Path(sys.argv[1]))
