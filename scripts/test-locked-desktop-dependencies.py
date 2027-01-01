"""Qualify native locked construction and launch for both desktop formats."""
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
from unittest.mock import patch
from zipfile import ZipFile

from artifact.appimage import export_appimage
from artifact.desktop import desktop_target
from artifact.flatpak import export_flatpak
from artifact.managed_launch import launch
from builder.flatpak import ensure_target, run_flatpak
from flatpak_consumer import desktop_candidate, private_home
from qualification import prune_export, qualification, retire_stage, save_receipt


def qualify(evidence, parent, store):
    helper = runpy.run_path(str(Path(__file__).with_name('test-ordered-dependencies.py')))
    target = desktop_target()
    app = 'io.github.Pelagians.Cage.DependencyQualification'

    def cage(workspace, *args):
        return json.loads(subprocess.check_output([sys.executable, '-m', 'cage', *args],
                                                  cwd=workspace, timeout=950))

    with patch.dict(os.environ, CAGE_TEST_SCRATCH=str(parent)), qualification(evidence / 'locked-dependencies') as root:
        # This producer store is shared with the parity job. Require its pins
        # before constructing either export or preparing a private consumer.
        commits = ensure_target(target, store, offline=True)
        inputs = root / 'inputs'
        inputs.mkdir()
        definitions, _ = helper['service_fixtures'](inputs)
        refs = ['msi-fixture@1/x86', 'scope-fixture@1/x86', 'msi-fixture@2/x86']
        # Exercise the same offline ZIP operation as the PowerShell catalog
        # without redistributing any upstream component in the export fixture.
        archive = inputs / "fixture.zip"
        with ZipFile(archive, "w") as package:
            package.writestr("member.txt", b"locked")
        pin = helper["digest"](archive.read_bytes())
        refs.append("archive@1/amd64")
        definitions[refs[-1]] = {
            "sources": [dict(id="archive", type="archive", path=archive.name, sha256=pin, policy="synthetic-fixture")],
            "operations": [dict(type="extract", source=archive.name, sha256=pin, target="C:/Program Files/Archive")],
            "verify": [dict(type="check", file=dict(path="C:/Program Files/Archive/member.txt",
                                                   sha256=helper["digest"](b"locked")))],
        }
        catalog = helper['write'](inputs / 'catalog.json', {
            'schemaVersion': 'cage.dependency-catalog/v1',
            'dependencies': {ref: definitions[ref] for ref in refs},
        })
        recipe = {
            'schemaVersion': 'cage.app/v0', 'name': 'cage-native-dependency-fixture', 'version': '1',
            'runtime': {'provider': 'wine', 'version': '11.0', 'network': 'none'},
            'build': {'network': 'none'}, 'compatibility': {'arch': 'win64'},
            'desktop': {'id': app, 'name': 'Cage Dependency Qualification',
                        'summary': 'Cleared offline Windows servicing fixture', 'license': 'GPL-3.0-only',
                        'homepage': 'https://github.com/Pelagians/Cage', 'categories': ['Utility'],
                        'documentsDirectory': 'CageDependencyQualification'},
            'modules': [{'type': 'dependency', 'ref': ref} for ref in refs],
            'launch': {'entrypoint': 'C:/windows/system32/cmd.exe', 'args': [
                '/d', '/c', r'if exist C:\restart-proof.txt (exit /b 0) else (exit /b 79)']},
        }
        for kind in ('flatpak', 'appimage'):
            work = root / kind
            work.mkdir()
            report = evidence / f'locked-dependency-{kind}.json'
            if report.exists() or report.is_symlink():
                raise FileExistsError(report)
            with patch.dict(os.environ, TMPDIR=str(work)):
                private_home(work)
                build_recipe = recipe
                if kind == 'appimage':
                    build_recipe = {**recipe, 'schemaVersion': 'cage.app/v1', 'id': app,
                                    'runtime': {'provider': 'wine', 'version': '11.0', 'wineGraphics': 'xwayland'},
                                    'execution': {'environment': 'local-desktop', 'targets': ['appimage'], 'fallbacks': []},
                                    'permissions': {'requests': [
                                        {'id': 'window', 'kind': 'display', 'backend': 'x11',
                                         'reason': 'Run the offline Windows fixture', 'required': True},
                                    ]}}
                helper['write'](inputs / 'recipe.json', build_recipe)
                lock = cage(inputs, 'dependency', 'lock', 'recipe.json', '--target', kind,
                            '--catalog', 'catalog.json', '--catalog-sha256', catalog)
                lock_path = evidence / f'locked-dependency-{kind}-lock.json'
                sha = helper['write'](lock_path, lock)
                records = evidence / 'locked-dependencies' / kind
                records.mkdir()
                build = helper['build_bundle'](inputs, work / 'bundles/cage-native-dependency-fixture-1',
                                                records, lock_path, '--target', kind,
                                                '--dependency-lock-sha256', sha, '--flatpak-store', store)
                bundle = Path(build['bundle'])
                verified = cage(inputs, 'bundle', 'verify', str(bundle))
                if not verified['valid']:
                    raise RuntimeError(f'{kind} locked prefix failed verification')
                steps = json.loads((bundle / 'metadata/step-evidence.json').read_text())['steps']
                receipts = [step['windowsService'] for step in steps if 'windowsService' in step]
                if ([row['windowsCode'] for row in receipts] != [0, 3010, 0, 0]
                        or not receipts[1].get('restartCompleted')
                        or receipts[-1]['productStateBefore'] != 5 or receipts[-1]['productStateAfter'] != -1):
                    raise RuntimeError(f'{kind} servicing receipts do not prove install, restart and removal')
                if kind == 'flatpak':
                    package = work / 'probe.flatpak'
                    exported = export_flatpak(bundle, output=package, store=store)
                    prune_export(exported['context'], evidence / 'locked-flatpak-storage.json')
                    if ensure_target(target, store, offline=True) != commits:
                        raise RuntimeError('Flatpak consumer runtime changed after export')
                    os.environ['FLATPAK_SYSTEM_DIR'] = str(store)
                    consumer = Path(os.environ['FLATPAK_USER_DIR'])
                    if run_flatpak(['list', '--user'], store=consumer):
                        raise RuntimeError('expected an empty consumer installation')
                    run_flatpak(['install', '--user', '--noninteractive', '--assumeyes', '--no-deps',
                                 '--no-related', str(package)], store=consumer)
                    run_flatpak(['run', '--user', '--runtime-commit=' + target['platformCommit'], app],
                                store=consumer, timeout=180)
                    run_flatpak(['uninstall', '--user', '--noninteractive', '--assumeyes', app], store=consumer)
                else:
                    package = work / 'probe.AppImage'
                    exported = export_appimage(bundle, output=package, store=store)
                    prune_export(exported['context'], evidence / 'locked-appimage-storage.json')
                    plan = exported['plan']
                    release = desktop_candidate(package, exported, app)
                    launch({}, release, work / 'managed-imports', work / 'trusted-cache',
                           accepted=plan['capabilities']['contractDigest'])
                result = {
                    'lockSha256': sha, 'format': kind, 'packageSha256': exported['sha256'], 'taskExitCode': 0,
                    'target': build['target'], 'windowsServicing': receipts,
                    'construction': json.loads((bundle / 'metadata/dependency-construction.json').read_text()),
                }
                save_receipt(report, result)
            retire_stage(work)


if __name__ == '__main__':
    qualify(*(Path(value).resolve() for value in sys.argv[1:]))
