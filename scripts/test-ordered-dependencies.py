"""Run the ordered dependency lock through the installed CLI on exact Stable."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


IMAGE = ('ghcr.io/pelagians/cage-wine@sha256:'
         '768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f')
CONFIG = 'ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48'
PROBE = Path(__file__).resolve().parents[1] / 'tests/probes/dependency_order.c'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')
    return digest(path.read_bytes())


def main(evidence, parent):
    evidence.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix='cage-dependency-fixture-', dir=parent) as temporary:
        workspace = Path(temporary)

        def cage(*args):
            result = subprocess.check_output(
                [sys.executable, '-m', 'cage', *args], cwd=workspace, timeout=570)
            return json.loads(result)

        sources = {}
        for arch, triplet in [('x86', 'i686'), ('amd64', 'x86_64')]:
            path = workspace / f'installer-{arch}.exe'
            subprocess.run([f'{triplet}-w64-mingw32-gcc', '-Wall', '-Wextra', '-Werror',
                            str(PROBE), '-o', str(path)], check=True, timeout=60)
            sources[arch] = {'id': f'fixture-{arch}', 'type': 'installer', 'path': path.name,
                             'sha256': digest(path.read_bytes()), 'policy': 'synthetic-fixture'}
        definitions = {}
        for arch, version, predecessor in (
            ('x86', 1, '-'), ('x86', 2, 'C:\\between.txt'), ('amd64', 1, 'C:\\x86-2.txt')
        ):
            source = sources[arch]
            marker = f'{arch}-{version}'
            output = f'C:/{marker}.txt'
            definition = {'sources': [source],
                          'operations': [{'type': 'install', 'source': source['path'], 'sha256': source['sha256'],
                                          'args': [predecessor, f'C:\\{marker}.txt', marker],
                                          'timeout': 90, 'settleWine': True}],
                          'verify': [{'type': 'check', 'file': {'path': output, 'sha256': digest(marker.encode())}}]}
            if version == 2:
                definition['replaces'] = ['fixture@1/x86']
            definitions[f'fixture@{version}/{arch}'] = definition
        catalog = write(workspace / 'catalog.json', {
            'schemaVersion': 'cage.dependency-catalog/v1', 'dependencies': definitions,
        })
        write(workspace / 'recipe.json', {
            'schemaVersion': 'cage.app/v0', 'name': 'ordered-fixture', 'version': '1',
            'runtime': {'provider': 'wine', 'version': '11.0', 'image': IMAGE},
            'compatibility': {'arch': 'win64'}, 'build': {'network': 'none'},
            'modules': [{'type': 'dependency', 'ref': 'fixture@1/x86'},
                        {'type': 'files', 'mappings': [{'content': 'app', 'target': 'C:/between.txt'}]},
                        {'type': 'dependency', 'ref': 'fixture@2/x86'},
                        {'type': 'dependency', 'ref': 'fixture@1/amd64'}],
            'launch': {'entrypoint': 'C:/windows/system32/cmd.exe', 'args': ['/d', '/c', 'type C:\\amd64-1.txt']},
        })
        locked = cage('dependency', 'lock', 'recipe.json', '--catalog', 'catalog.json',
                      '--catalog-sha256', catalog, '--runner-config-sha256', CONFIG)
        lock_sha = write(workspace / 'lock.json', locked)
        try:
            build = cage('build', 'lock.json', '--dependency-lock-sha256', lock_sha, '--output', str(workspace / 'bundle'),
                         '--build-timeout', '480')
        except subprocess.CalledProcessError:
            step_evidence = workspace / 'bundle/ordered-fixture-1/metadata/step-evidence.json'
            if step_evidence.is_file():
                (evidence / 'ordered-dependency-failed-steps.json').write_bytes(step_evidence.read_bytes())
            raise
        bundle = Path(build['bundle'])
        verified = cage('bundle', 'verify', str(bundle))
        outputs = {name: digest((bundle / 'prefix/drive_c' / f'{name}.txt').read_bytes())
                   for name in ('x86-1', 'x86-2', 'amd64-1', 'between')}
        expected = {name: digest(name.encode()) for name in ('x86-1', 'x86-2', 'amd64-1')}
        expected['between'] = digest(b'app')
        launch = cage('run', str(bundle), '--engine', 'podman', '--network', 'none', '--graphics', 'headless',
                      '--timeout', '120')
        if not (verified['valid'] and outputs == expected and launch['success'] and launch['taskExitCode'] == 0):
            raise RuntimeError('ordered dependency build, verification or launch failed')
        analysis = cage('analyze', 'installer-amd64.exe')
        identified = {item.get('architecture') for item in analysis['inputs'] if item['format'] == 'pe'}
        if identified != {'amd64'} or analysis['proposal']['verifiedConstruction']:
            raise RuntimeError('static analysis did not identify the cleared AMD64 fixture')
        write(evidence / 'ordered-dependency.json', {
            'image': IMAGE, 'configSha256': CONFIG, 'lockSha256': lock_sha,
            'history': locked['history'], 'events': locked['dependencyEvents'], 'outputs': outputs,
            'status': verified['status'], 'taskExitCode': launch['taskExitCode'],
            'staticAnalysis': analysis,
        })


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
