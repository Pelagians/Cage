"""Run the ordered dependency lock through the installed CLI on exact Stable."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from unittest.mock import patch


IMAGE = ('ghcr.io/pelagians/cage-wine@sha256:'
         '768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f')
CONFIG = 'ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48'
PROBE = Path(__file__).resolve().parents[1] / 'tests/probes/dependency_order.c'
SERVICE = PROBE.parents[1] / 'probes/dependency_service.c'
HELPER = PROBE.parents[2] / 'core/third_party/windows_service.c'
PRODUCT = '{9ED37D90-CA7B-4374-ABC8-8967821F43F9}'


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + '\n')
    return digest(path.read_bytes())


def service_fixtures(workspace):
    def run(*args):
        subprocess.run(args, cwd=workspace, check=True, timeout=90)

    def source(name, kind):
        return {'id': name, 'type': kind, 'path': name, 'sha256': digest((workspace / name).read_bytes()),
                'policy': 'synthetic-fixture'}

    def hashed(path, text):
        return {'type': 'check', 'file': {'path': path, 'sha256': digest(text.encode())}}

    definitions = {}
    for arch, triplet, directory in [('x86', 'i686', 'syswow64'), ('amd64', 'x86_64', 'system32')]:
        gcc = f'{triplet}-w64-mingw32-gcc'
        helper = f'service-{arch}.exe'
        dll = f'cage-com-{arch}.dll'
        run(gcc, '-Wall', '-Wextra', '-Werror', '-municode', str(HELPER), '-o', helper, '-lmsi', '-ladvapi32')
        exports = []
        if arch == 'x86':
            (workspace / 'fixture.def').write_text(
                'EXPORTS\nDllRegisterServer=DllRegisterServer@0\nDllUnregisterServer=DllUnregisterServer@0\n')
            exports = ['fixture.def']
        run(gcc, '-Wall', '-Wextra', '-Werror', '-DCOM_FIXTURE', '-shared',
            str(SERVICE), *exports, '-o', dll, '-ladvapi32')
        run('gcab', '-cz', f'inner-{arch}.cab', dll)
        run('gcab', '-cz', f'nested-{arch}.cab', f'inner-{arch}.cab')
        cabinet = source(f'nested-{arch}.cab', 'archive')
        native = source(helper, 'installer')
        service = {'type': 'windows-service', 'architecture': arch, 'source': helper, 'sha256': native['sha256']}
        dll_location = f'C:/windows/{directory}/{dll}'
        member = lambda name: {'path': name, 'sha256': digest((workspace / name).read_bytes())}
        definitions[f'com-fixture@1/{arch}'] = {
            'sources': [cabinet, native],
            'provides': [dll],
            'operations': [{'type': 'extract', 'source': cabinet['path'], 'sha256': cabinet['sha256'],
                            'target': dll_location, 'maxBytes': 16 * 1024**2, 'peArchitecture': arch,
                            'members': [member(f'inner-{arch}.cab'), member(dll)]},
                           {**service, 'action': 'com-register', 'payload': dll_location,
                            'payloadSha256': member(dll)['sha256']}],
            'verify': [hashed(f'C:/com-{arch}.txt', arch)],
        }
        if arch == 'x86':
            msi_path = 'service-fixture.msi'
            (workspace / 'msi-marker.txt').write_bytes(b'Cage MSI fixture')
            (workspace / 'service.wxs').write_bytes(SERVICE.with_suffix('.wxs').read_bytes())
            run('wixl', '-o', msi_path, 'service.wxs')
            msi = source(msi_path, 'installer')
            installed = 'C:/Program Files (x86)/CageFixture/msi-marker.txt'
            definitions['msi-fixture@1/x86'] = {
                'sources': [native, msi],
                'operations': [{**service, 'action': 'msi-install', 'payload': msi_path,
                                'payloadSha256': msi['sha256'], 'productCode': PRODUCT}],
                'verify': [hashed(installed, 'Cage MSI fixture')],
            }
            definitions['msi-fixture@2/x86'] = {
                'sources': [native], 'replaces': ['msi-fixture@1/x86'],
                'operations': [{**service, 'action': 'msi-remove', 'productCode': PRODUCT}],
                'verify': [{'type': 'check', 'file': {'path': installed, 'exists': False}}],
            }
            run(gcc, '-Wall', '-Wextra', '-Werror', str(SERVICE), '-o', 'scope-fixture.exe')
            scope = source('scope-fixture.exe', 'installer')
            operation = {**service, 'action': 'exe', 'payload': scope['path'], 'payloadSha256': scope['sha256']}
            definitions['scope-fixture@1/x86'] = {
                'sources': [native, scope],
                'operations': [{**operation, 'windowsVersion': 'win7', 'restart': 'wine-reboot',
                                'restartProof': {'path': 'C:/restart-proof.txt',
                                                 'sha256': digest(b'restarted\r\n')}, 'args': ['scoped']},
                               {**operation, 'args': ['restored']}],
                'verify': [hashed('C:/scope.txt', 'scoped'), hashed('C:/restored.txt', 'restored'),
                           hashed('C:/restart-proof.txt', 'restarted\r\n')],
            }
    ordered = ['msi-fixture@1/x86', 'com-fixture@1/x86', 'com-fixture@1/amd64',
               'scope-fixture@1/x86', 'msi-fixture@2/x86']
    font = next((path for path in (
        Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),
        Path('/usr/share/fonts/dejavu-sans-fonts/DejaVuSans.ttf')) if path.is_file()), None)
    if font is None:
        raise RuntimeError('DejaVu Sans package is required for the cleared font fixture')
    shutil.copyfile(font, workspace / 'cage-fixture-font.ttf')
    font_source = source('cage-fixture-font.ttf', 'font')
    font_source['policy'] = 'redistributable'
    definitions['font-fixture@1/neutral'] = {
        'sources': [font_source],
        'operations': [{'type': 'font', 'name': 'Cage DejaVu Fixture (TrueType)', 'source': font_source['path'],
                        'sha256': font_source['sha256']}],
        'verify': [{'type': 'check', 'file': {'path': 'C:/windows/Fonts/cage-fixture-font.ttf',
                                             'sha256': font_source['sha256']}}],
    }
    ordered.append('font-fixture@1/neutral')
    return definitions, ordered


def build_bundle(workspace, bundle, evidence, *args):
    collector = Path(__file__).with_name('collect-proof-evidence.py').resolve()
    with (evidence / 'build.json').open('xb') as output:
        subprocess.run([sys.executable, collector, '--source', bundle, '--destination', evidence / 'bundle',
                        '--build', *args], cwd=workspace, stdout=output, check=True, timeout=950)
    return json.loads((evidence / 'build.json').read_bytes())


def main(evidence, parent, *, servicing=False):
    from qualification import qualification

    records = evidence / 'ordered-build'
    with patch.dict(os.environ, CAGE_TEST_SCRATCH=str(parent)), qualification(records, 'build.json') as workspace:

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
        extra_operations = []
        if servicing:
            extra, ordered = service_fixtures(workspace)
            definitions.update(extra)
            extra_operations = [{'type': 'dependency', 'ref': ref} for ref in ordered]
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
                        {'type': 'dependency', 'ref': 'fixture@1/amd64'}, *extra_operations],
            'launch': {'entrypoint': 'C:/windows/system32/cmd.exe', 'args': ['/d', '/c', 'type C:\\amd64-1.txt']},
        })
        locked = cage('dependency', 'lock', 'recipe.json', '--catalog', 'catalog.json',
                      '--catalog-sha256', catalog, '--runner-config-sha256', CONFIG)
        lock_path = evidence.absolute() / 'ordered-dependency-lock.json'
        lock_sha = write(lock_path, locked)
        build = build_bundle(workspace, workspace / 'bundle/ordered-fixture-1', records, lock_path,
                             '--dependency-lock-sha256', lock_sha, '--timeout', '480')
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
        service_receipts = []
        if servicing:
            phases = json.loads((bundle / 'metadata/step-evidence.json').read_text())['steps']
            service_receipts = [{'kind': step['kind'], **step['windowsService']} for step in phases
                                if step.get('moduleType') == 'windows-service' and step.get('success')]
            if ([item['windowsCode'] for item in service_receipts] != [0, 0, 0, 3010, 0, 0]
                    or service_receipts[0]['productStateAfter'] != 5
                    or service_receipts[-1]['productStateBefore'] != 5
                    or service_receipts[3].get('restartCompleted') is not True
                    or not all(item['windowsVersionRestored'] and item['expectedState'] for item in service_receipts)):
                raise RuntimeError('Windows servicing receipt does not match the independently verified fixture')
            if '"Cage DejaVu Fixture (TrueType)"="cage-fixture-font.ttf"' not in (
                    bundle / 'prefix/system.reg').read_text():
                raise RuntimeError('font registration was not persisted in the sealed prefix')
        analysis = cage('analyze', 'installer-amd64.exe')
        identified = {item.get('architecture') for item in analysis['inputs']
                      if item['path'] == 'installer-amd64.exe' and item['format'] == 'pe'}
        if identified != {'amd64'} or analysis['proposal']['verifiedConstruction']:
            raise RuntimeError('static analysis did not identify the cleared AMD64 fixture')
        write(evidence / 'ordered-dependency.json', {
            'image': IMAGE, 'configSha256': CONFIG, 'lockSha256': lock_sha,
            'history': locked['history'], 'events': locked['dependencyEvents'], 'outputs': outputs,
            'status': verified['status'], 'taskExitCode': launch['taskExitCode'],
            'windowsServicing': service_receipts,
            'staticAnalysis': analysis,
        })


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--prepare':
        workspace = Path(sys.argv[2]).resolve()
        workspace.mkdir(parents=True)
        definitions, ordered = service_fixtures(workspace)
        write(workspace / 'catalog.json', {'schemaVersion': 'cage.dependency-catalog/v1', 'dependencies': definitions})
        write(workspace / 'recipe.json', {
            'schemaVersion': 'cage.app/v0', 'name': 'cleared-servicing', 'version': '1',
            'runtime': {'provider': 'wine', 'version': '11.0', 'image': IMAGE},
            'compatibility': {'arch': 'win64'}, 'build': {'network': 'none'},
            'modules': [{'type': 'dependency', 'ref': ref} for ref in ordered],
        })
    else:
        main(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve(), servicing='--servicing' in sys.argv[3:])
