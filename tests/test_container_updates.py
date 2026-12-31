"""Managed persistence wraps, rather than replaces, existing container launch."""
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from artifact.bundle import create_bundle
from artifact.oci import create_oci_export_plan, prepare_oci_build_context
from core.manifest import load_manifest
from runtime.container_state import managed_plan
from runtime.launcher import build_run_plan, execute_run_plan, RunError
from runtime.desktop_launch import DesktopError
from tests.bundle_fixtures import materialize_runnable_prefix

ROOT = Path(__file__).resolve().parents[1]


class ContainerUpdateTests(unittest.TestCase):
    def bundle(self, directory, *, dry_run=True):
        manifest = load_manifest(ROOT / 'recipes/notepadplusplus-portable.cage.yaml')
        manifest = replace(manifest, execution={}, runtime=replace(manifest.runtime,
                           image='example/wine@sha256:' + 'a' * 64, digest='a' * 64))
        bundle = create_bundle(manifest, Path(directory) / 'dist', dry_run=dry_run)
        materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
        return bundle

    def test_revised_bundle_runs_the_same_plan_used_to_authorize_migration(self):
        from artifact.revisions import record_build
        from core.manifest import Manifest
        from runtime.desktop_launch import plan_identity
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'CAGE_REVISION_DIR': td}):
            bundle = self.bundle(td, dry_run=False)
            manifest = Manifest.from_dict(json.loads((bundle/'manifest.cage.json').read_text()), stored=True)
            record_build(bundle, manifest)
            proposal = managed_plan(bundle)
            launch = build_run_plan(bundle, engine='podman', state_dir=Path(td)/'state')
            encoded = launch['container']['script'].strip().split()[-2]
            actual = json.loads(base64.b64decode(encoded))
            self.assertEqual(plan_identity(actual), plan_identity(proposal))
            self.assertEqual(actual, proposal)
            export = create_oci_export_plan(bundle, tag='example/revision')
            self.assertEqual(export['managedState']['appRevision'], 1)

    def test_managed_oci_uses_selected_runtime_with_arm_primary(self):
        from core.manifest import Manifest
        from tests.test_first_launch import _shared, recipe

        raw = _shared(recipe()[0])
        raw["execution"]["targets"] = ["oci"]
        raw["runtime"].update(provider="wine-arm64ec", version="11.20")
        with tempfile.TemporaryDirectory() as td:
            manifest = Manifest.from_dict(raw).for_target("amd64")
            manifest.require_container_build()
            bundle = create_bundle(manifest, Path(td), dry_run=True)
            plan = managed_plan(bundle, "sha256:" + "a" * 64, seed_inventory=[])
            self.assertEqual(plan["target"]["runtime"]["provider"], "wine")
            self.assertEqual(plan["recipe"]["runtime"]["provider"], "wine-arm64ec")

    def test_renderer_does_not_change_managed_plan_or_relaunch_on_failure(self):
        import subprocess
        with (tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'DISPLAY': ':91'}, clear=True),
              patch('runtime.launcher.render_nodes', return_value=['/dev/dri/renderD130']) as discover,
              patch('os.getuid', return_value=1000)):
            bundle = self.bundle(td)
            def plan(**options):
                return build_run_plan(bundle, engine='podman', graphics='desktop', state_dir=Path(td)/'state', **options)
            software = plan(renderer='software', allow_gpu=True)
            self.assertNotIn('--device', str(software['container']['argv']))
            self.assertNotIn('--device', str(plan(renderer='auto')['container']['argv']))
            with self.assertRaisesRegex(RunError, 'allow-gpu'):
                plan(renderer='hardware')
            discover.assert_not_called()
            accelerated = plan(allow_gpu=True)
            self.assertIn('--device=/dev/dri/renderD130:/dev/dri/renderD130:rw', accelerated['container']['argv'])
            self.assertEqual(accelerated['runtime'], software['runtime'])
            for item in (accelerated, software):
                self.assertIn(plan()['container']['script'], item['container']['script'])
            with patch('runtime.launcher.subprocess.run', return_value=subprocess.CompletedProcess([], 125, '', 'failure')) as run:
                self.assertEqual(execute_run_plan(accelerated)['exitCode'],125)
                run.assert_called_once()
                discover.return_value = []
                with self.assertRaisesRegex(RunError, 'changed'):
                    execute_run_plan(accelerated)
                with self.assertRaisesRegex(RunError, 'accessible'):
                    plan(allow_gpu=True, renderer='hardware')
                run.assert_called_once()
            with self.assertRaisesRegex(RunError, 'desktop'):
                build_run_plan(bundle, engine='podman', graphics='headless', allow_gpu=True)

    def test_legacy_container_state_is_opt_in_and_dry_plan_does_not_write_state(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = self.bundle(td)
            state = Path(td) / 'state'
            plan = build_run_plan(bundle, engine='podman', state_dir=state, state_action='update')
            script = plan['container']['script']
            self.assertIn('container_state.py --plan-b64', script)
            encoded = script.strip().split()[-1]
            wrapped = base64.b64decode(encoded).decode()
            self.assertIn('export WINEPREFIX="$CAGE_MANAGED_PREFIX"', wrapped)
            self.assertNotIn('rm -rf "$WINEPREFIX"', wrapped)
            self.assertNotIn('cp -a "$CAGE_PREFIX_SOURCE"', wrapped)
            self.assertIn('cage-select-wine-graphics', wrapped)
            self.assertIn('exec wine ', wrapped)
            self.assertFalse(state.exists())
            self.assertTrue(any('/opt/cage-lifecycle' in part and ':ro' in part for part in plan['container']['argv']))
            # Default ephemeral/hosted path remains the original launch script.
            legacy = build_run_plan(bundle, engine='podman')['container']['script']
            self.assertIn('rm -rf "$WINEPREFIX"', legacy)
            self.assertNotIn('container_state.py', legacy)

    def test_oci_export_ships_same_manager_and_retains_legacy_launcher_setup(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = self.bundle(td)
            plan = create_oci_export_plan(bundle, tag='example/update-test')
            self.assertIn('managedState', plan)
            context = prepare_oci_build_context(bundle, plan, Path(td) / 'context')
            self.assertIn('container_state.py', (context / 'cage-app-launch').read_text())
            legacy = (context / 'lifecycle/legacy.sh').read_text()
            self.assertIn('CAGE_MANAGED_PREFIX', legacy)
            self.assertIn('os.environ.update(', legacy)
            self.assertIn('cage-select-wine-graphics', legacy)
            self.assertTrue((context / 'lifecycle/desktop_launch.py').is_file())

    def test_explicit_managed_desktop_reuses_native_startup_without_changing_hosted_defaults(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {'DISPLAY': ':91'}):
            bundle = self.bundle(td)
            plan = build_run_plan(bundle, engine='podman', graphics='desktop', state_dir=Path(td) / 'state')
            argv = plan['container']['argv']
            self.assertIn('--entrypoint', argv)
            self.assertEqual(argv[-2:], ['-I', '/opt/cage-lifecycle/container_init.py'])
            state = Path(td) / 'state'
            self.assertFalse(state.exists())
            import subprocess
            with patch('runtime.launcher.subprocess.run', return_value=subprocess.CompletedProcess([], 0, '', '')):
                self.assertTrue(execute_run_plan(plan)['success'])
            self.assertTrue(state.is_dir())
            self.assertFalse((state / 'prefix').exists())
            hosted = build_run_plan(bundle, engine='podman', graphics='selkies', network='bridge')
            self.assertNotIn('--entrypoint', hosted['container']['argv'])
            exported = create_oci_export_plan(bundle, tag='example/desktop', graphics='desktop')
            self.assertIn('ENTRYPOINT ["/usr/bin/python3", "-I", "/opt/cage-lifecycle/container_init.py"]', exported['containerfile']['content'])
            context = prepare_oci_build_context(bundle, exported, Path(td) / 'context')
            self.assertTrue((context / 'lifecycle/container_init.py').is_file())

    def test_managed_oci_explicit_documents_translate_without_changing_raw_arguments(self):
        from runtime.container_state import run
        with tempfile.TemporaryDirectory() as td:
            bundle = self.bundle(td); document = Path(td) / 'Reader café.pdf'
            document.write_bytes(b'PDF proof')
            plan = managed_plan(bundle)
            with patch.dict(os.environ, {'CAGE_BUNDLE': str(bundle), 'CAGE_STATE': str(Path(td) / 'state')}), \
                    patch('runtime.container_state.state.assert_quiescent'), \
                    patch('runtime.container_state.state._run_application', return_value=0) as application:
                self.assertEqual(run(plan, 'legacy launch', ['--', str(document)]), 0)
                self.assertEqual(application.call_args.args[0][-1], 'Z:' + str(document).replace('/', '\\'))
                active = Path(td) / 'state' / plan['desktop']['id'] / 'prefix'
                self.assertEqual(os.readlink(active / 'dosdevices/z:'), '/')
                self.assertFalse((bundle / 'prefix/dosdevices/z:').is_symlink())
                self.assertEqual(run(plan, 'legacy launch', ['/silent', 'C:/Existing.pdf']), 0)
                self.assertEqual(application.call_args.args[0][-2:], ['/silent', 'C:/Existing.pdf'])

    def test_mutable_carriers_external_runners_and_unqualified_environment_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            bundle = self.bundle(td)
            path = bundle / 'metadata/graph.json'
            graph = json.loads(path.read_text())
            graph['runnerRuntime']['image'] = 'example/wine:mutable'
            path.write_text(json.dumps(graph))
            with self.assertRaisesRegex(DesktopError, 'digest-pinned'):
                managed_plan(bundle)
            graph['runnerRuntime']['image'] = 'example/wine@sha256:' + 'b' * 64
            graph['runnerRuntime']['launcher'] = 'obsolete'
            path.write_text(json.dumps(graph))
            with self.assertRaisesRegex(DesktopError, 'builtin Wine'):
                managed_plan(bundle)
            graph['runnerRuntime']['launcher'] = 'wine'
            graph['launch']['env'] = {'WINEPREFIX': '/somewhere/unsafe'}
            path.write_text(json.dumps(graph))
            with self.assertRaisesRegex(DesktopError, 'cannot be overridden'):
                managed_plan(bundle)

    def test_portable_runtime_allowlist_cannot_upgrade_a_foundation_owned_recipe(self):
        from runtime.desktop_launch import plan_identity
        with tempfile.TemporaryDirectory() as td:
            bundle = self.bundle(td)
            baseline = managed_plan(bundle)
            path = bundle / 'manifest.cage.json'; manifest = json.loads(path.read_text())
            manifest['desktop']['updates']['runtimeMigrations'] = [
                {'from': plan_identity(baseline), 'toRuntimeDigest': 'b'*64}]
            manifest['modules'].append({'type': 'chocolatey'})
            path.write_text(json.dumps(manifest))
            with self.assertRaisesRegex(DesktopError, 'foundation runtime migrations require separate producer'):
                managed_plan(bundle)


if __name__ == '__main__':
    unittest.main()
