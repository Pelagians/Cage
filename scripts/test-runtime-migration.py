#!/usr/bin/env python3
"""Exercise Wine 10 -> 11 with current Cage and an unchanged Windows probe."""
from contextlib import ExitStack
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qualification import cleanup, podman_image, prune_export, qualification, retire_stage
from core.manifest import load_manifest
from runtime.container_state import managed_plan
from runtime.desktop_launch import inventory_tree, lifecycle_lock, plan_identity, runtime_migration_rule

RECIPE = ROOT / 'tests/fixtures/runtime-migration/probe.cage.yaml'
STABLE = 'ghcr.io/pelagians/cage-wine@sha256:768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f'
SETTINGS = Path('drive_c/users/Public/AppData/Roaming/CageProbe/settings.txt')
DOCUMENT = Path('drive_c/users/Public/Documents/story.txt')
PROBE = Path('drive_c/CageProbe/probe.exe')
RECEIPT = Path('drive_c/CageProbe/receipt.txt')


def main(output):
    output.mkdir(parents=True)
    evidence = output / 'evidence'
    with qualification(evidence, 'bundle-result.json', 'result.json') as work, ExitStack() as images:
        exercise_migration(work, evidence, images)


def exercise_migration(work, evidence, images):
    workspace = work / 'workspace'
    workspace.mkdir()
    cage = [sys.executable, '-m', 'cage']

    def run(label, argv, *, rejected=False):
        stdout = evidence / f'{label}.stdout'
        stderr = evidence / f'{label}.stderr'
        with stdout.open('xb') as out, stderr.open('xb') as err:
            result = subprocess.run(argv, stdout=out, stderr=err, timeout=600)
        if (result.returncode != 0) != rejected:
            raise RuntimeError(f'{label} exited {result.returncode}; see {stderr}')
        return stdout.read_text()

    def build(label, recipe):
        parent = work / label
        run(f'{label}-build', [*cage, 'build', recipe, '--engine', 'podman', '--workspace', workspace,
                               '--output', parent, '--timeout', '420'])
        bundle = parent / 'cage-migration-probe-1'
        report = json.loads(run(f'{label}-verify', [*cage, 'bundle', 'verify', bundle]))
        assert report['valid'] and report['runnable']
        return bundle

    def export(label, bundle, *, dry=False):
        tag = f'localhost/cage-migration-probe-{token}:{label}'
        if not dry:
            images.enter_context(podman_image(tag, work / f'{label}-context'))
        result = json.loads(run(f'{label}-export', [*cage, 'export', 'oci', bundle, '--graphics', 'desktop',
                                '--engine', 'podman', '--tag', tag, '--context-dir', work / f'{label}-context',
                                *(['--dry-run'] if dry else [])]))
        if dry:
            return result['managedState']
        prune_export(work / f'{label}-context', evidence / f'{label}-storage.json')
        from artifact.releases import oci_metadata
        return tag, oci_metadata(tag, 'podman')[0]

    token = uuid.uuid4().hex
    preferred = load_manifest(RECIPE).to_dict()
    probe = workspace / 'probe.exe'
    source = evidence / 'probe.c'
    source.write_bytes((ROOT / 'tests/probes/dependency_order.c').read_bytes())
    compiler = ['x86_64-w64-mingw32-gcc', '-Wall', '-Wextra', '-Werror', '-s', '-Wl,--no-insert-timestamp']
    run('compiler-version', [compiler[0], '--version'])
    run('compile-probe', [*compiler, source, '-o', probe])
    expected_probe = probe.read_bytes()
    probe_sha = hashlib.sha256(expected_probe).hexdigest()
    (evidence / 'probe.json').write_text(json.dumps({
        'command': [*compiler, source.name, '-o', probe.name], 'sha256': probe_sha,
        'sourceSha256': hashlib.sha256(source.read_bytes()).hexdigest()}, indent=2) + '\n')
    preferred['modules'][0]['mappings'][0]['sha256'] = probe_sha
    old_runtime = preferred['runtime']['image']
    for label, image, version in (('previous', old_runtime, '10.0'), ('stable', STABLE, '11.0')):
        run(f'{label}-pull', ['podman', 'pull', image])
        assert f'wine-{version}' in run(f'{label}-version', ['podman', 'run', '--rm', '--net=none',
            '--pull=never', '--entrypoint', 'wine', image, '--version'])
    baseline = evidence / 'baseline.json'
    baseline.write_text(json.dumps(preferred))
    previous = build('previous', baseline)
    previous_plan = export('previous-plan', previous, dry=True)
    preferred['runtime'].update(version='11.0', image=STABLE)
    unbound = evidence / 'unbound.json'
    unbound.write_text(json.dumps(preferred))
    unbound_bundle = build('unbound', unbound)
    plan = export('proposal', unbound_bundle, dry=True)
    rules = {
        'bundle': runtime_migration_rule(managed_plan(previous), managed_plan(unbound_bundle)),
        'oci': runtime_migration_rule(previous_plan, plan),
    }
    preferred['desktop']['updates']['runtimeMigrations'] = list(
        {json.dumps(rule, sort_keys=True): rule for rule in rules.values()}.values()
    )
    recipe = evidence / 'candidate.json'
    recipe.write_text(json.dumps(preferred))
    candidate = build('candidate', recipe)
    candidate_plan = export('candidate-plan', candidate, dry=True)
    assert plan_identity(candidate_plan)['runtimeDigest'] == rules['oci']['toRuntimeDigest']
    assert all((bundle / 'prefix' / PROBE).read_bytes() == expected_probe for bundle in (previous, candidate))

    def exercise(adapter, packages):
        rule = rules[adapter]
        state = work / f'{adapter}-state'
        state.mkdir()
        root = state / preferred['desktop']['id']
        ids = None
        if adapter == 'oci':
            ids = [run(f'package-{index}', ['podman', 'image', 'inspect', '--format', '{{.Id}}', tag]).strip()
                   for index, tag in enumerate(packages)]
            packages = ids

        def bundle_command(package, action=None):
            return [*cage, 'run', package, '--engine', 'podman',
                    '--graphics', 'headless', '--bounded', '--timeout', '180', '--state-dir', state,
                    *(['--state-action', action] if action else [])]

        def launch(label, index, action=None):
            package = packages[index]
            if adapter == 'bundle':
                report = json.loads(run(f'{adapter}-{label}', bundle_command(package, action)))
                assert report['success'] and report['taskExitCode'] == report['containerExitCode'] == 0
            else:
                container = f'cage-migration-{token}-{label}'
                try:
                    run(f'{adapter}-{label}', ['podman', 'run', '--rm', '--name', container,
                        '--net=none', '--pull=never', '--userns=keep-id', '--user', '0:0',
                        '--security-opt', 'label=disable', '-e', f'PUID={os.getuid()}',
                        '-e', f'PGID={os.getgid()}', '-e', 'DISPLAY', '-e', 'XAUTHORITY=/tmp/cage-xauthority',
                        '-v', '/tmp/.X11-unix:/tmp/.X11-unix:ro',
                        '-v', f'{os.environ["XAUTHORITY"]}:/tmp/cage-xauthority:ro',
                        '-v', f'{state}:/var/lib/cage/state', package,
                        *([f'--cage-{action}'] if action else [])])
                except subprocess.TimeoutExpired:
                    with cleanup(f'stop migration container {container}'):
                        subprocess.run(['podman', 'rm', '--ignore', '--force', container], timeout=30, check=True)
                    raise
            with lifecycle_lock(root):
                record = json.loads((root / 'state.json').read_text())
                entry = next(g for g in record['generations'] if g['prefix'] == record['active'])
                prefix = root / entry['prefix']
                assert (prefix / RECEIPT).read_bytes() == b'migration probe complete'
                assert (prefix / PROBE).read_bytes() == expected_probe
                return entry, prefix

        first, original = launch('install', 0)
        assert (original / SETTINGS).read_bytes() == b'original setting\r\n'
        assert (original / DOCUMENT).read_bytes() == b'original document\r\n'
        (original / SETTINGS).write_bytes(b'retained setting\r\n')
        (original / DOCUMENT).write_bytes(b'edited before migration\r\n')
        original_inventory = inventory_tree(original, state_snapshot=True)
        if adapter == 'bundle':
            state_before = (root / 'state.json').read_bytes()
            refusal = json.loads(run('unbound-refused', bundle_command(unbound_bundle, 'update'), rejected=True))
            # The hosted Wine session separates the bounded task status from
            # its startup/teardown logs; its container can exit zero on refusal.
            assert not refusal['success'] and refusal['taskExitCode'] == 1
            assert (root / 'state.json').read_bytes() == state_before
            assert inventory_tree(original, state_snapshot=True) == original_inventory
        updated, migrated = launch('update', 1, 'update')
        assert updated['runtimeMigration'] == rule and migrated != original
        assert (migrated / SETTINGS).read_bytes() == b'retained setting\r\n'
        assert (migrated / DOCUMENT).read_bytes() == b'edited before migration\r\n'
        (migrated / DOCUMENT).write_bytes(b'edited after migration\r\n')
        (migrated / SETTINGS).write_bytes(b'candidate setting\r\n')
        assert launch('relaunch', 1)[1] == migrated
        rolled, restored = launch('rollback', 0, 'rollback')
        assert rolled['identity'] == first['identity'] and restored not in (original, migrated)
        assert (restored / SETTINGS).read_bytes() == b'retained setting\r\n'
        assert (restored / DOCUMENT).read_bytes() == b'edited after migration\r\n'
        assert (migrated / SETTINGS).read_bytes() == b'candidate setting\r\n'
        assert inventory_tree(original, state_snapshot=True) == original_inventory
        (evidence / f'{adapter}-state.json').write_bytes((root / 'state.json').read_bytes())
        return {'sourceImageIds': ids, 'migration': rule, 'rollback': rolled['identity'],
                'documentSha256': hashlib.sha256((restored / DOCUMENT).read_bytes()).hexdigest(),
                'probeSha256': probe_sha}

    results = {'bundle': exercise('bundle', (previous, candidate))}
    (evidence / 'bundle-result.json').write_text(json.dumps(results['bundle'], indent=2) + '\n')
    for directory in ('bundle-state', 'unbound'):
        retire_stage(work / directory)
    previous_tag, previous_export = export('previous', previous)
    candidate_tag, candidate_export = export('candidate', candidate)
    assert plan_identity(previous_export) == plan_identity(previous_plan)
    assert plan_identity(candidate_export) == plan_identity(candidate_plan)
    results['oci'] = exercise('oci', (previous_tag, candidate_tag))
    (evidence / 'result.json').write_text(json.dumps(results, indent=2) + '\n')


if __name__ == '__main__':
    main(Path(sys.argv[1]).resolve())
