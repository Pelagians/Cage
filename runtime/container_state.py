"""Opt-in generation adapter around the existing Wine container launch script.

The ordinary Wine launch path stays intact unless a recipe
explicitly declares desktop.updates and requests managed persistence.
"""
from __future__ import annotations

import base64
import json
import hashlib
import os
from pathlib import Path
import sys

# -I intentionally excludes the current directory and host Python packages.
sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    from . import desktop_launch as state
except ImportError:
    import desktop_launch as state


def managed_plan(bundle, image=None, *, seed_inventory=None):
    bundle = Path(bundle)
    manifest = json.loads((bundle / 'manifest.cage.json').read_text())
    graph = json.loads((bundle / 'metadata/graph.json').read_text())
    desktop = manifest.get('desktop', {})
    managed_v1 = manifest.get('schemaVersion') == 'cage.app/v1'
    if not desktop.get('updates') and not managed_v1:
        raise state.DesktopError('persistent generation management requires desktop.updates')
    if desktop.get('updates'):state.validate_update_policy(desktop['updates'])
    if any(desktop.get('updates', {}).get(k) for k in ('runtimeMigrations', 'rollbackRepairs')) and any(module.get('type') == 'chocolatey' for module in manifest.get('modules', [])):
        raise state.DesktopError('prepared foundation runtime migrations require separate producer qualification; existing workflows remain unchanged')
    runtime = graph['runnerRuntime']
    builder = graph.get('builderRuntime') or {}
    runtime_metadata = json.loads((bundle / 'runtime/runtime.json').read_text())
    recipe_runtime = manifest.get('runtime') or {}
    archive_fields = {'runnerSource', 'runnerUrl', 'runnerSha256', 'runnerArch'}
    if (runtime.get('launcher') != 'wine' or recipe_runtime.get('runner') is not None
            or any(archive_fields.intersection(record)
                   for record in (recipe_runtime, runtime, builder, runtime_metadata))):
        raise state.DesktopError('managed container updates require the carrier’s builtin Wine')
    environment = {**((manifest.get('compatibility') or {}).get('env') or {}),
                   **(graph.get('launch', {}).get('env') or {})}
    if any(key in environment for key in ('WINEPREFIX', 'CAGE_MANAGED_PREFIX', 'CAGE_STATE', 'CAGE_BUNDLE')):
        raise state.DesktopError('managed state paths cannot be overridden by recipe environment')
    selected_image = image or runtime['image']
    import re
    if not re.search(r'(?:@|^)sha256:[a-f0-9]{64}$', selected_image):
        raise state.DesktopError('managed updates require a digest-pinned container image')
    if seed_inventory is None:
        seed_inventory = state.inventory_tree(bundle / 'prefix')
    plan = {'schemaVersion': 'cage.desktop-export-plan/v0', 'desktop': desktop,
            'state': {'managerVersion': 1,
                      'launcherSha256': hashlib.sha256(Path(state.__file__).read_bytes()).hexdigest(),
                      'initSha256': hashlib.sha256(Path(__file__).with_name('container_init.py').read_bytes()).hexdigest(),
                      'adapterSha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()},
            'application': graph.get('application', {}), 'launch': graph['launch'],
            'seedDigest': state.digest_json(seed_inventory),
            'target': {'runtime': runtime, 'image': image or runtime['image']}}
    if managed_v1:
        from core.capabilities import compile_capabilities, require_supported
        selected = runtime if 'runtimeTargets' in manifest['execution'] else recipe_runtime
        if selected['provider'] != 'wine' or selected['version'] != '11.0' or runtime.get('architecture','x86_64') not in ('amd64','x86_64'):
            raise state.DesktopError('managed v1 OCI initially requires native x86_64 Wine 11.0')
        if any(k.startswith('CAGE_') or k in {'DISPLAY','WAYLAND_DISPLAY','WAYLAND_SOCKET','XAUTHORITY'} for k in environment):raise state.DesktopError('reserved managed environment variable')
        capabilities = compile_capabilities(manifest, 'oci', execution_target=plan['target'])
        require_supported(capabilities)
        if 'renderer' in manifest['execution']:
            from core.capabilities import check_graphics_environment
            check_graphics_environment({**(runtime.get('environment') or {}), **environment,
                                        **graph.get('compatibility', {}).get('requestedPolicy', {}).get('env', {})})
        if manifest['runtime'].get('wineGraphics') == 'wayland':
            display=[r for r in manifest['permissions']['requests'] if r['kind']=='display']
            if len(display)!=1 or display[0]['backend']!='wayland' or not display[0]['required']:
                raise state.DesktopError('native Wayland requires a matching required display request')
            plan['target']['graphics']='wayland'
        plan.update(format='oci', recipe=manifest, capabilities=capabilities, managedNamespace=True,
                    sourceManifestDigest=state.digest_json(manifest), environment=environment)
        plan['state'].update(managerVersion=2, schemaVersion='cage.desktop-state/v2')
    return plan


def run(plan, script, arguments):
    if plan.get('state', {}).get('managerVersion') == 2:
        from capability_guard import check
        check(plan)
        if plan['target'].get('graphics') == 'wayland':
            state.verify_wayland_driver('wine')
    action = os.environ.get('CAGE_STATE_ACTION', 'launch')
    if arguments[:1] and arguments[0] in {'--cage-update', '--cage-rollback', '--cage-state-info', '--cage-migrate', '--cage-rollback-repair'}:
        action, arguments = arguments[0][7:], arguments[1:]
    if arguments[:1] == ['--']:
        # Explicit document mode matches desktop exports. Keep legacy raw
        # application arguments (without --), including Windows switches.
        import re
        arguments = [name if re.match(r'^[A-Za-z]:[\\/]', name) else state.document_arguments([name])[0]
                     for name in arguments[1:]]
    if action not in {'launch', 'update', 'rollback', 'state-info', 'migrate', 'rollback-repair'}:
        raise state.DesktopError('unknown container state action')
    seed = Path(os.environ.get('CAGE_BUNDLE', '/opt/cage/bundle')) / 'prefix'
    root = Path(os.environ.get('CAGE_STATE', '/var/lib/cage/state')) / plan['desktop']['id']
    identity = state.plan_identity(plan)
    base = root.parent
    if (base / 'prefix').exists() and not (root / 'state.json').exists():
        raise state.DesktopError('untracked legacy container prefix retained; qualify an explicit migration before enabling managed generations')
    with state.lifecycle_lock(root) as lock_fd:
        if action == 'state-info':
            print(json.dumps({'state': state._read_generations(root), 'packageIdentity': identity}, indent=2))
            return 0
        inventory = state.inventory_tree(seed)
        if state.digest_json(inventory) != plan['seedDigest']:
            raise state.DesktopError('container seed changed after planning')
        state.desktop_renderer(plan, os.environ)
        state.assert_quiescent(root, 'wineserver', os.environ)
        prefix, pending = state.prepare_generation(seed, inventory, root, identity, plan, action)
        drives = state._real_path(prefix, 'dosdevices')
        drives.mkdir(exist_ok=True)
        zdrive = drives / 'z:'
        if not zdrive.exists() and not zdrive.is_symlink():
            zdrive.symlink_to('/')  # Only the container namespace and its explicit mounts.
        environment = {**os.environ, 'WINEPREFIX': str(prefix), 'CAGE_MANAGED_PREFIX': str(prefix)}
        if plan.get('state', {}).get('managerVersion') == 2:state.configure_managed_drives(prefix,environment)
        result = state._run_application(['/bin/bash', '-c', script, 'cage-managed', *arguments],
                     'wineserver', environment, seed.parent, root, locked=True, lock_fd=lock_fd)
        if result == 0 and pending:
            state.commit_generation(root, pending)
        return result


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--plan-b64':
            plan = json.loads(base64.b64decode(sys.argv[2]))
            script = base64.b64decode(sys.argv[3]).decode()
            arguments = sys.argv[4:]
        else:
            plan = json.loads(Path(sys.argv[1]).read_text())
            script = Path(sys.argv[2]).read_text()
            arguments = sys.argv[3:]
        raise SystemExit(run(plan, script, arguments))
    except (state.DesktopError, OSError, ValueError, KeyError) as exc:
        print('Cage container state: ' + str(exc), file=sys.stderr)
        raise SystemExit(1)
