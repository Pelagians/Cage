"""Native Wayland selection and refusal boundaries; actual windows run in CI."""
import copy
import json
import os
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from artifact import capability_runtime as host, managed_launch, releases
from artifact.desktop import validate_desktop_recipe
from core.capabilities import compile_capabilities, flatpak_permissions
from core.manifest import Manifest
from runtime.desktop_launch import verify_wayland_driver, DesktopError, plan_identity, prepare_generation, inventory_tree, digest_json
from tests.test_capability_contract import recipe
from tests.test_capability_delivery import plan


def wayland_recipe():
    raw=recipe();raw['runtime']['wineGraphics']='wayland'
    next(r for r in raw['permissions']['requests'] if r['kind']=='display')['backend']='wayland'
    return raw


class WaylandPermissionsTests(unittest.TestCase):
    def test_paired_runtime_replays_native_display_from_the_artifact(self):
        from artifact.appimage import create_appimage_export_plan
        from artifact.bundle import create_bundle
        from artifact.desktop import seal_desktop_bundle
        from artifact.flatpak import create_flatpak_export_plan
        from artifact.revisions import identity
        from builder.flatpak import eager_target
        from core.manifest import load_manifest
        from runtime.container_state import managed_plan
        from tests.bundle_fixtures import materialize_runnable_prefix

        editor = load_manifest(Path(__file__).parents[1] / "recipes/notepadplusplus-portable.cage.yaml")
        for provider, version in (("wine-arm64ec", "11.20"), ("wine", "11.0")):
            for backend in ("wayland", "x11"):
                with self.subTest(provider=provider, backend=backend), tempfile.TemporaryDirectory() as tmp:
                    raw = wayland_recipe() if backend == "wayland" else recipe()
                    raw["runtime"].update(provider=provider, version=version)
                    raw["execution"]["runtimeTargets"] = editor.execution["runtimeTargets"].copy()
                    declared = Manifest.from_dict(raw)
                    raw["execution"]["runtimeTargets"].reverse()
                    selected = Manifest.from_dict(raw).for_target("amd64")
                    self.assertEqual(identity(selected), identity(declared))
                    with patch("platform.machine", return_value="x86_64"):
                        self.assertEqual(declared.for_target(), selected)
                    with patch("platform.machine", side_effect=AssertionError("host-dependent replay")):
                        target = eager_target(selected, "flatpak")
                        self.assertEqual(target, eager_target(selected, "appimage"))
                        bundle = create_bundle(selected, Path(tmp), dry_run=True)
                        materialize_runnable_prefix(bundle, entrypoint=selected.launch.entrypoint)
                        oci = managed_plan(bundle, "sha256:" + "a" * 64)
                        (bundle / "prefix/dosdevices").mkdir()
                        seal_desktop_bundle(bundle, target, {"wineVersion": target["wineVersionOutput"]})
                        (bundle / "metadata/execution-target.json").write_text(json.dumps(target))
                        flatpak = create_flatpak_export_plan(bundle)
                        self.assertIn("--socket=" + backend, flatpak["permissions"])
                        for item in (oci, flatpak, create_appimage_export_plan(bundle)):
                            self.assertEqual(item["recipe"], declared.to_dict())
                            self.assertEqual(item["target"].get("graphics", "x11"), backend)
                            self.assertEqual(item["capabilities"], compile_capabilities(selected, item["format"]))

    def test_paired_replay_requires_matching_evidence(self):
        from artifact.desktop import desktop_target
        from core.capabilities import CapabilityError
        from tests.test_first_launch import _shared, recipe as portable

        raw = _shared(portable()[0])
        with patch("platform.machine", side_effect=AssertionError("host-dependent replay")):
            for target in (None, {}, dict(desktop_target(), architecture=None),
                           dict(desktop_target(), version="10.0"), dict(desktop_target(), provider="staging"),
                           desktop_target("wine-arm64ec")):
                with self.subTest(target=target), self.assertRaises(CapabilityError):
                    compile_capabilities(raw, "flatpak", execution_target=target)

    def test_real_oci_export_keeps_wayland_managed_desktop_mode(self):
        from artifact.bundle import create_bundle
        from artifact.oci import create_oci_export_plan
        from tests.bundle_fixtures import materialize_runnable_prefix
        with tempfile.TemporaryDirectory() as tmp:
            raw=wayland_recipe();raw.pop('sources', None);raw.pop('modules', None)
            raw['runtime']['image']='ghcr.io/pelagians/cage-wine@sha256:'+'a'*64
            manifest=Manifest.from_dict(raw);bundle=create_bundle(manifest,Path(tmp),dry_run=True)
            materialize_runnable_prefix(bundle,entrypoint=manifest.launch.entrypoint)
            path=bundle/'metadata/graph.json';graph=json.loads(path.read_text())
            self.assertIn('desktop',graph['graphics']['supportedModes'])
            exported=create_oci_export_plan(bundle,tag='localhost/cage-wayland-test',graphics='desktop')
            self.assertEqual(exported['managedState']['target']['graphics'],'wayland')
            self.assertIn('ENV CAGE_WINE_GRAPHICS="wayland"',exported['containerfile']['content'])

    def test_runtime_gate_is_explicit_and_never_falls_back_to_x11(self):
        raw=wayland_recipe()
        for kind in ('oci','flatpak','appimage'):
            self.assertTrue(compile_capabilities(raw,kind)['launchAllowed'])
        flags=flatpak_permissions(compile_capabilities(raw,'flatpak'))
        self.assertIn('--socket=wayland',flags);self.assertNotIn('--socket=x11',flags)
        for field,value in [('version','9.0'),('provider','staging'),('wineGraphics','xwayland')]:
            changed=copy.deepcopy(raw);changed['runtime'][field]=value
            result=compile_capabilities(changed,'flatpak')
            self.assertFalse(result['launchAllowed']);self.assertNotIn('--socket=x11',str(result))

    def test_target_identity_is_separate_and_legacy_target_unchanged(self):
        x11=validate_desktop_recipe(Manifest.from_dict(recipe()))
        wl=validate_desktop_recipe(Manifest.from_dict(wayland_recipe()))
        self.assertEqual(x11['graphics'],'x11');self.assertEqual(wl['graphics'],'wayland')
        self.assertEqual(x11['baseCommit'],wl['baseCommit']);self.assertNotEqual(x11['id'],wl['id'])
        bad=wayland_recipe();next(r for r in bad['permissions']['requests'] if r['kind']=='display')['backend']='x11'
        with self.assertRaises(DesktopError):validate_desktop_recipe(Manifest.from_dict(bad))

    def test_wayland_signing_needs_matching_host_and_display_evidence(self):
        raw=wayland_recipe();raw['permissions']['requests']=[r for r in raw['permissions']['requests'] if r['kind']=='display']
        caps=compile_capabilities(raw,'appimage')
        qualification={'contractDigest':caps['contractDigest'],'baseline':'cage.local-desktop/v1',
            'host':{'bootedNative':True,'architecture':'x86_64','os':'ubuntu','version':'24.04','desktop':'x11',
                    'wine':'wine-11.0','apparmorEnabled':True,'kernel':'fixture','tools':{'fixture':'1'},'securityPolicy':{'fixture':'unit-only'}},
            'cases':{name:{'status':'passed','evidence':['unit-only']} for name in ('baseline','filesystem','network')}}
        entry={'format':'appimage','plan':{'recipe':raw}}
        with self.assertRaises(releases.ReleaseError):releases.verify_capability_evidence(entry,{'capabilityQualification':qualification})
        qualification['host']['desktop']='wayland'
        with self.assertRaises(releases.ReleaseError):releases.verify_capability_evidence(entry,{'capabilityQualification':qualification})
        qualification['cases']['display']={'status':'passed','evidence':['unit-only']}
        releases.verify_capability_evidence(entry,{'capabilityQualification':qualification})

    def test_missing_or_ambiguous_driver_refuses_without_creating_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);wine=root/'bin/wine';wine.parent.mkdir();wine.write_text('fixture')
            with self.assertRaisesRegex(DesktopError,'lacks'):verify_wayland_driver(wine)
            for suffix in ('x86_64-windows/winewayland.drv','x86_64-unix/winewayland.so'):
                p=root/'lib/wine'/suffix;p.parent.mkdir(parents=True);p.write_bytes(b'fixture')
            proof=verify_wayland_driver(wine);self.assertEqual(len(proof['files']),2)
            self.assertFalse((root/'prefix').exists())

    def test_owned_socket_only_and_replaced_socket_refusal(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'wayland-0'
            with socket.socket(socket.AF_UNIX) as server, patch.dict(os.environ,{'XDG_RUNTIME_DIR':tmp,'WAYLAND_DISPLAY':'wayland-0'}):
                server.bind(str(path));display=host.wayland()
                managed_launch.verify_display_socket(display)
                path.unlink();path.write_text('replacement')
                with self.assertRaisesRegex(releases.ReleaseError,'changed'):managed_launch.verify_display_socket(display)
                path.unlink();path.symlink_to(root/'other')
                with self.assertRaises(releases.ReleaseError):host.wayland()
                with patch.dict(os.environ,{'WAYLAND_DISPLAY':'../other'}):
                    with self.assertRaises(releases.ReleaseError):host.wayland()
                root.chmod(0o755)
                with self.assertRaisesRegex(releases.ReleaseError,'private'):host.wayland()

    def test_namespace_mounts_only_wayland_socket_and_no_xauthority(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'wayland-0'
            with socket.socket(socket.AF_UNIX) as server, patch.dict(os.environ,{'XDG_RUNTIME_DIR':tmp,'WAYLAND_DISPLAY':'wayland-0'}):
                server.bind(str(path));raw=wayland_recipe()
                raw['permissions']['requests']=[r for r in raw['permissions']['requests'] if r['kind']=='display']
                release={'manifest':{'application':{'id':raw['id']}},'entry':{'format':'appimage','imageId':'sha256:'+'a'*64,'plan':{'desktop':{'id':raw['id']}}}}
                effective={'capabilities':compile_capabilities(raw,'appimage'),'paths':[],'display':host.wayland(),'digest':'a'*64}
                with patch.object(managed_launch,'_tool',side_effect=lambda n:n):
                    args=managed_launch.bubblewrap_args(release,root/'app',root/'native',root/'state',effective,9)
                    podman=type('Result',(),{'stdout':'{"host":{"security":{"rootless":true},"ociRuntime":{"name":"crun"}}}'})()
                    with patch.object(releases,'command',return_value=podman):
                        oci=managed_launch.container_args({'stateDirectory':str(root/'state')},release,effective,seccomp_profile=root/'filter')
                for command in (args,oci):
                    text=' '.join(command);self.assertIn('wayland-0',text)
                    self.assertNotIn('Xauthority',text);self.assertNotIn('.X11-unix',text);self.assertNotIn('DISPLAY=',text.replace('WAYLAND_DISPLAY=',''))
                self.assertIn(str(path),args);self.assertNotIn(tmp,args)
                # Ownership handling applies only to a fresh tmpfs, never to
                # the host compositor socket or any other bind mount.
                owned=[arg for arg in oci if ',U=true' in arg]
                self.assertEqual(len(owned),1)
                self.assertTrue(owned[0].startswith('--mount=type=tmpfs,'))
                self.assertIn('tmpfs-mode=0700',owned[0])
                self.assertTrue(all(',U=true' not in arg for arg in oci if arg.startswith('--mount=type=bind,')))

    def test_flatpak_native_x11_union_refuses_for_wayland(self):
        caps=compile_capabilities(wayland_recipe(),'flatpak')
        snapshot={'policy':{'Context':{'shared':'network;','devices':'all;','sockets':'wayland;'}},'digest':'a'*64}
        with patch.object(host,'native_snapshot',return_value=snapshot):
            host.native_policy({},caps,[])
            snapshot['policy']['Context']['sockets']='wayland;x11;'
            with self.assertRaisesRegex(releases.ReleaseError,'socket grant'):host.native_policy({},caps,[])

    def test_graphics_switch_refuses_and_preserves_prefix_and_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);seed=root/'seed';(seed/'drive_c').mkdir(parents=True);(seed/'user.reg').write_text('seed')
            inv=inventory_tree(seed);first=plan();first['target']['graphics']='x11';first['seedDigest']=digest_json(inv)
            state=root/'state';state.mkdir()
            prefix,_=prepare_generation(seed,inv,state,plan_identity(first),first,'launch')
            (prefix/'user.reg').write_text('saved preference');(state/'recovery').write_bytes(b'keep')
            before=inventory_tree(state,state_snapshot=True)
            second=copy.deepcopy(first);second['target']['graphics']='wayland'
            self.assertNotEqual(plan_identity(first),plan_identity(second))
            with self.assertRaisesRegex(DesktopError,'unqualified'):prepare_generation(seed,inv,state,plan_identity(second),second,'update')
            self.assertEqual(before,inventory_tree(state,state_snapshot=True))
