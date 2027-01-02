"""ARM CPU translation identity and additive container/desktop boundaries."""
import io
import hashlib
import json
import os
import shlex
from tests.bundle_fixtures import synthetic_foundation_profile

from pathlib import Path
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from artifact.bundle import create_bundle
from artifact.graph import build_execution_graph
from artifact.inspection import verify_bundle
from artifact.desktop import desktop_target, validate_desktop_recipe
from builder.executor import _immutable_image_ref
from core.manifest import load_manifest, ManifestError
from runtime.arm64ec import extract_cpio, runtime_target, verify_container_runtime, install_termination_guard, existing_runtime_target
from runtime.desktop_launch import DesktopError, digest_json
from runtime.providers import resolve_runtime, resolve_manifest_runtime
from tests.bundle_fixtures import materialize_runnable_prefix
from tests.test_static_analysis import pe

ROOT = Path(__file__).resolve().parents[1]


def cpio(entries):
    result = bytearray()
    for name, mode, data, inode, links in [*entries, ("TRAILER!!!", 0, b"", 0, 1)]:
        name = name.encode() + b"\0"
        values = (inode, mode, 0, 0, links, 0, len(data), 0, 0, 0, 0, len(name), 0)
        header = b"070701" + b"".join(f"{v:08x}".encode() for v in values)
        result.extend(header + name + b"\0" * (-(110 + len(name)) % 4))
        result.extend(data + b"\0" * (-len(data) % 4))
    return io.BytesIO(result)


class ARMRuntimeTests(unittest.TestCase):
    def test_opengl_rebuild_pins_and_runner_boundary(self):
        import runpy
        import sys
        with patch.object(sys, "path", sys.path.copy()):
            tool = runpy.run_path(str(ROOT / "scripts/rebuild-wine-opengl.py"))
        lock = json.loads(tool["LOCK"].read_text())
        tool["verify"](tool["PATCH"], lock["patchSha256"])
        self.assertEqual(set(lock["runners"]), {"wine", "soda", "ge"})
        for pin in lock["runners"].values():
            self.assertEqual(set(pin["inputs"]), {
                "aarch64-unix/opengl32.so", "aarch64-unix/ntdll.so", "aarch64-unix/win32u.so",
                "aarch64-windows/opengl32.dll", "i386-windows/opengl32.dll",
            })
            self.assertNotEqual(pin["outputSha256"], pin["inputs"]["aarch64-unix/opengl32.so"])
        with tempfile.TemporaryDirectory() as td:
            dll = Path(td) / "i386-windows/opengl32.dll"
            dll.parent.mkdir()
            dll.write_bytes(b"fixture")
            pin = {"inputs": {"i386-windows/opengl32.dll": hashlib.sha256(b"fixture").hexdigest()}}
            tool["verify_runner"](td, pin)
            dll.write_bytes(b"different")
            with self.assertRaises(ValueError):
                tool["verify_runner"](td, pin)
            dll.unlink()
            dll.symlink_to(tool["PATCH"])
            with self.assertRaises(DesktopError):
                tool["verify_runner"](td, pin)

    def test_native_wayland_target_is_exact_and_separate_from_retained_x11(self):
        from core.manifest import Manifest
        from runtime.desktop_launch import verify_wayland_driver
        manifest=load_manifest(ROOT/'recipes/notepadplusplus-portable.cage.yaml').to_dict()
        original=validate_desktop_recipe(Manifest.from_dict(manifest).for_target("ARM64"))
        manifest['runtime']['wineGraphics']='wayland'
        native=validate_desktop_recipe(Manifest.from_dict(manifest).for_target("ARM64"))
        self.assertEqual(native,{**original,'id':original['id']+'-wayland','graphics':'wayland'})
        self.assertEqual(existing_runtime_target(native),native)
        with self.assertRaises(DesktopError):existing_runtime_target({**native,'payloadDigest':'0'*64})
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);wine=root/'bin/wine';wine.parent.mkdir();wine.write_bytes(b'fixture')
            for part in ('aarch64-unix/winewayland.so','aarch64-windows/winewayland.drv'):
                p=root/'lib64/wine-wow64/wine'/part;p.parent.mkdir(parents=True);p.write_bytes(b'fixture')
            self.assertEqual(len(verify_wayland_driver(wine,native)['files']),2)
            with self.assertRaises(DesktopError):verify_wayland_driver(wine)

    def test_verified_payload_cache_does_not_require_retired_download_archives(self):
        from runtime.arm64ec import materialize_payload
        from runtime.desktop_launch import inventory_tree
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);payload=root/'files-fex-cage1-wine-exit1';payload.mkdir();(payload/'canary').write_bytes(b'pinned')
            inventory=inventory_tree(payload);(root/'inventory-fex-cage1-wine-exit1.json').write_text(json.dumps(inventory))
            target=runtime_target();target['payloadDigest']=digest_json(inventory)
            with patch('runtime.arm64ec.runtime_target',return_value=target),patch('runtime.arm64ec.acquire_packages') as acquire:
                self.assertEqual(materialize_payload(root),payload)
                acquire.assert_not_called()
                (payload/'canary').write_bytes(b'changed')
                with self.assertRaises(DesktopError):materialize_payload(root)

    def test_original_payload_is_verified_and_repaired_offline_in_a_private_copy(self):
        from runtime.arm64ec import materialize_payload
        from runtime.desktop_launch import inventory_tree

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            base = cache / "files"
            base.mkdir()
            marker = base / "marker"
            marker.write_bytes(b"original")
            inventory = inventory_tree(base)
            (cache / "inventory.json").write_text(json.dumps(inventory))
            marker.write_bytes(b"repaired")
            pin = {"rpmPayloadDigest": digest_json(inventory), "payloadDigest": digest_json(inventory_tree(base))}

            def apply_guard(root):
                self.assertEqual((root / "marker").read_bytes(), b"original")
                (root / "marker").write_bytes(b"guard")

            def apply_exit_order(root):
                self.assertEqual((root / "marker").read_bytes(), b"guard")
                (root / "marker").write_bytes(b"repaired")

            with (patch("runtime.arm64ec.runtime_target", return_value=pin),
                  patch("runtime.arm64ec.acquire_packages") as acquire,
                  patch("runtime.arm64ec.shutil.which", return_value=None) as which,
                  patch("runtime.arm64ec.install_termination_guard", side_effect=apply_guard),
                  patch("runtime.arm64ec.install_native_exit_order", side_effect=apply_exit_order)):
                with self.assertRaisesRegex(DesktopError, "inventory mismatch"):
                    materialize_payload(cache)
                marker.write_bytes(b"original")
                result = materialize_payload(cache)
                self.assertEqual((result / "marker").read_bytes(), b"repaired")
                self.assertEqual(inventory_tree(base), inventory)
                which.assert_not_called()
                acquire.assert_not_called()

    def test_uncached_payload_requires_rpm2cpio_and_verifies_extraction(self):
        from runtime.arm64ec import materialize_payload

        with (tempfile.TemporaryDirectory() as td,
              patch("runtime.arm64ec.shutil.which", return_value=None) as which,
              patch("runtime.arm64ec.acquire_packages", return_value=["input.rpm"]) as acquire,
              patch("runtime.arm64ec.subprocess.Popen") as popen,
              patch("runtime.arm64ec.install_termination_guard") as repair):
            cache = Path(td)
            with self.assertRaisesRegex(DesktopError, "requires rpm2cpio"):
                materialize_payload(cache)
            acquire.assert_not_called()
            which.return_value = "/usr/bin/rpm2cpio"
            process = popen.return_value.__enter__.return_value
            process.stdout = cpio([("usr/bin/" + name, stat.S_IFREG | 0o755, b"fixture", i, 1)
                                   for i, name in enumerate(("wine64", "wineserver64"))])
            process.wait.return_value = 0
            with self.assertRaisesRegex(DesktopError, "differs from pinned RPM payload"):
                materialize_payload(cache)
            acquire.assert_called_once_with(cache / "packages")
            popen.assert_called_once_with(["rpm2cpio", "input.rpm"], stdout=subprocess.PIPE)
            repair.assert_not_called()

    def test_legacy_wayland_flatpak_uses_native_socket_without_x11(self):
        from artifact.flatpak import create_flatpak_export_plan
        target={**runtime_target(),'graphics':'wayland'}
        source={'target':target,'state':{},'desktop':{'documentsDirectory':'Cage'},
                'recipe':{'schemaVersion':'cage.app/v0'}}
        with patch('artifact.flatpak.create_desktop_export_plan',return_value=source):
            flags=create_flatpak_export_plan(None)['permissions']
        self.assertIn('--socket=wayland',flags)
        self.assertIn('--unshare=ipc',flags)
        self.assertNotIn('--socket=x11',flags)
        self.assertNotIn('--socket=fallback-x11',flags)
        self.assertIn('--unshare=network',flags)

    def test_arm_desktop_wayland_candidate_cannot_silently_launch_oci_x11(self):
        from runtime.arm64ec import native_launch_script
        with tempfile.TemporaryDirectory() as td:
            root=Path(td);metadata=root/'metadata';metadata.mkdir()
            (metadata/'native-launch.json').write_text('{}')
            (metadata/'seed-inventory.json').write_text('[]')
            (metadata/'graph.json').write_text(json.dumps({'graphics':{'wineGraphics':'wayland'}}))
            with self.assertRaisesRegex(DesktopError,'OCI launch remains unsupported'):
                native_launch_script(root,[])

    def test_previous_sealed_native_bundle_keeps_its_exact_carrier_and_target(self):
        previous = json.loads((ROOT / 'runtime/legacy/wine-arm64ec-11.20-fex-2610.json').read_text())
        manifest = self.recipe()
        from runtime.arm64ec import seal_native_bundle
        from runtime.desktop_launch import inventory_tree
        from runtime.launcher import build_run_plan
        with tempfile.TemporaryDirectory() as td:
            # Reproduce an artifact produced before the target changed.
            with patch('runtime.arm64ec.runtime_target', return_value=previous):
                bundle = create_bundle(manifest, Path(td), dry_run=True)
                materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
                (bundle / 'prefix/dosdevices').mkdir()
                (bundle / 'prefix/dosdevices/c:').symlink_to('../drive_c')
                seal_native_bundle(bundle, manifest, build_execution_graph(manifest)['runnerRuntime']['image'])
            before = inventory_tree(bundle / 'prefix')
            self.assertTrue(verify_bundle(bundle)['valid'])
            plan = build_run_plan(bundle, engine='podman', state_dir=Path(td) / 'retained-state')
            self.assertEqual(plan['runtime']['executionTarget'], previous)
            graph = json.loads((bundle / 'metadata/graph.json').read_text())
            self.assertEqual(plan['runtime']['baseImage'], graph['runnerRuntime']['image'])
            self.assertEqual(inventory_tree(bundle / 'prefix'), before)
            self.assertFalse((Path(td) / 'retained-state').exists())
            foreign = dict(previous, payloadDigest='0' * 64)
            with self.assertRaisesRegex(DesktopError, 'unknown ARM64EC'):
                existing_runtime_target(foreign)

    def test_previous_image_is_accepted_only_for_its_explicit_sealed_target(self):
        previous = json.loads((ROOT / 'runtime/legacy/wine-arm64ec-11.20-fex-2610.json').read_text())
        image = subprocess.CompletedProcess([], 0, json.dumps([{'Architecture': 'arm64', 'Config': {'Labels': {
            'org.pelagian.cage.session-contract': 'cage.native-wine/v1',
            'io.cage.runtime.target-sha256': digest_json(previous)}}}]), '')
        with patch('runtime.arm64ec.subprocess.run', return_value=image):
            verify_container_runtime('podman', 'old-immutable-image', execution_target=previous)
            with self.assertRaises(DesktopError):
                verify_container_runtime('podman', 'old-immutable-image')

    def test_guard_requires_exact_input_and_preserves_rpm_hardlink(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dll = root / 'lib64/wine-wow64/wine/aarch64-windows/libarm64ecfex.dll'
            dll.parent.mkdir(parents=True)
            dll.write_bytes(b'pinned RPM fixture'); dll.chmod(0o755)
            retained = root / 'retained-rpm.dll'
            retained.hardlink_to(dll)
            target = runtime_target()
            target['translation']['terminationGuard']['rpmDllSha256'] = hashlib.sha256(dll.read_bytes()).hexdigest()
            with patch('runtime.arm64ec.runtime_target', return_value=target):
                archive = Path(os.environ.get('CAGE_FEX_TERMINATION_GUARD') or
                               ROOT / 'runtime/vendor/fex-2610-cage1/libarm64ecfex.dll.xz')
                if not archive.is_file():
                    with self.assertRaisesRegex(DesktopError, 'locally supplied exact guard DLL'):
                        install_termination_guard(root)
                    self.assertTrue(dll.samefile(retained))
                    self.assertEqual(dll.read_bytes(), b'pinned RPM fixture')
                    return
                install_termination_guard(root)
            source = json.loads((ROOT / 'runtime/vendor/fex-2610-cage1/source.json').read_text())
            self.assertEqual(hashlib.sha256(dll.read_bytes()).hexdigest(), source['dll']['sha256'])
            self.assertEqual(dll.stat().st_size, source['dll']['size'])
            self.assertEqual(stat.S_IMODE(dll.stat().st_mode), 0o755)
            self.assertEqual(retained.read_bytes(), b'pinned RPM fixture')
            self.assertFalse(dll.with_suffix('.dll.cage-new').exists())

    def test_guard_refuses_foreign_dll_or_source_identity_and_retains_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dll = root / 'lib64/wine-wow64/wine/aarch64-windows/libarm64ecfex.dll'
            dll.parent.mkdir(parents=True); dll.write_bytes(b'foreign')
            archive = Path(os.environ.get('CAGE_FEX_TERMINATION_GUARD') or
                           ROOT / 'runtime/vendor/fex-2610-cage1/libarm64ecfex.dll.xz')
            reason = 'exact pinned RPM' if archive.is_file() else 'locally supplied exact guard DLL'
            with self.assertRaisesRegex(DesktopError, reason):
                install_termination_guard(root)
            target = runtime_target(); target['translation']['terminationGuard']['sourceSha256'] = '0' * 64
            with patch('runtime.arm64ec.runtime_target', return_value=target), self.assertRaisesRegex(DesktopError, 'source/build identity'):
                install_termination_guard(root)
            self.assertEqual(dll.read_bytes(), b'foreign')

    def test_catalog_runtime_is_available_through_container_build_cli(self):
        from cage.cli import main
        from container.manager import ContainerBuildResult
        result = ContainerBuildResult("wine-arm64ec", "11.20", "local:test", "Dockerfile", True)
        with patch("cage.cli.build_container", return_value=result) as build, patch("sys.stdout", io.StringIO()):
            self.assertEqual(main(["container", "build", "wine-arm64ec", "11.20", "--engine", "podman"]), 0)
            self.assertEqual(build.call_args.args[:2], ("wine-arm64ec", "11.20"))

    def recipe(self):
        return load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").for_target("aarch64")

    def test_paired_targets_preserve_the_declaration_and_reject_conflicts(self):
        from core.manifest import Manifest
        raw = self.recipe().to_dict()
        target = raw["execution"]["runtimeTargets"]
        for alias, arch, provider in [("AMD64", "x86_64", "wine"), ("ARM64", "aarch64", "wine-arm64ec")]:
            m = Manifest.from_dict(raw).for_target(alias)
            self.assertEqual(m.to_dict(), raw)
            self.assertEqual(m.runtime.provider, provider)
            self.assertEqual(validate_desktop_recipe(m)["architecture"], arch)
            self.assertEqual(m.for_target(arch), m)
            with self.assertRaises(ManifestError):
                m.for_target("arm64" if alias == "AMD64" else "amd64")
        for change in ({"architecture": "bad"}, {"channel": "wrong"}, {"provider": "unknown"},
                       {"prefixArchitecture": "win32"}, {"version": "latest"}, {"architecture": target[1]["architecture"]}):
            with self.assertRaises(ManifestError):
                Manifest.from_dict(dict(raw, execution=dict(runtimeTargets=[dict(target[0], **change), target[1]]))).for_target()
        for rows in ([target[0]], [*target, dict(target[0], windowsArchitecture="i386")]):
            with self.assertRaises(ManifestError):
                Manifest.from_dict(dict(raw, execution=dict(runtimeTargets=rows))).for_target(
                    "AMD64" if target[0]["architecture"] == "aarch64" else "ARM64")
        with self.assertRaises(ManifestError):
            Manifest.from_dict(raw).for_target("riscv64")

    def test_arm_oci_installer_requires_matching_offline_pe32_input(self):
        from builder.executor import _check_arm_modules
        from core.manifest import Manifest

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            raw = self.recipe().to_dict()
            raw["build"] = {"network": "none"}
            for machine in (0x14c, 0x8664):
                data = pe(machine)
                (root / "setup.exe").write_bytes(data)
                digest = hashlib.sha256(data).hexdigest()
                raw["sources"] = [dict(id="setup", type="installer", path="setup.exe", sha256=digest,
                                       policy="synthetic-fixture")]
                operation = dict(type="install", source="setup.exe", sha256=digest, settleWine=True)
                raw["modules"] = [operation]
                def check():
                    _check_arm_modules(Manifest.from_dict(raw).for_target("aarch64"), root)
                if machine == 0x14C:
                    check()
                    for change in (dict(settleWine=False), dict(sha256="a"*64)):
                        raw["modules"] = [{**operation, **change}]
                        with self.assertRaises(ManifestError):
                            check()
                else:
                    with self.assertRaises(ManifestError):
                        check()

    def test_recipe_resolves_same_native_lock_for_both_adapters(self):
        manifest = self.recipe()
        binding = resolve_runtime(manifest.runtime)
        self.assertEqual(binding.architecture, "aarch64")
        self.assertEqual(binding.execution_target, desktop_target("wine-arm64ec"))
        self.assertEqual(validate_desktop_recipe(manifest), runtime_target())
        self.assertEqual(binding.execution_target["windowsArchitecture"], "x86_64")
        self.assertEqual(binding.session_contract, "cage.native-wine/v1")
        graph = build_execution_graph(manifest)
        self.assertEqual(graph["graphics"]["supportedModes"], ["headless", "desktop"])
        self.assertNotIn("selkies", graph["graphics"]["supportedModes"])

    def test_native_bundle_retains_existing_verification_gates(self):
        manifest = self.recipe()
        with tempfile.TemporaryDirectory() as td:
            bundle = create_bundle(manifest, Path(td), dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
            (bundle / "prefix/dosdevices").mkdir()
            (bundle / "prefix/dosdevices/c:").symlink_to("../drive_c")
            from runtime.arm64ec import seal_native_bundle
            seal_native_bundle(bundle, manifest, build_execution_graph(manifest)["runnerRuntime"]["image"])
            self.assertTrue(verify_bundle(bundle)["valid"])
            from runtime.launcher import build_run_plan
            document = Path(td) / "reader's notes.txt"
            document.write_text("document")
            state = Path(td) / "new-state"
            run = build_run_plan(bundle, engine="podman", files=[document], state_dir=state,
                                 writable_files=True)
            self.assertFalse(state.exists(), "planning must not initialize persistent state")
            self.assertNotIn(":ro", run["fileArguments"][0]["mount"])
            self.assertEqual(shlex.split(run["container"]["script"])[-2:],
                             ["--", run["fileArguments"][0]["containerPath"]])
            info = build_run_plan(bundle, engine="podman", state_dir=state, state_action="state-info")
            self.assertTrue(info["container"]["script"].endswith("native-launch.json --cage-state-info\n"))
            import os, sys
            result = subprocess.run([sys.executable, str(bundle / "metadata/cage-desktop-launch.py"),
                                     str(bundle / "metadata/native-launch.json"), "--cage-state-info"],
                                    env={**os.environ, "XDG_DATA_HOME": str(Path(td) / "info-state")},
                                    capture_output=True, text=True, check=True)
            self.assertIsNone(json.loads(result.stdout)["state"])

            readonly = build_run_plan(bundle, engine="podman", files=[document])
            self.assertIn(":ro", readonly["fileArguments"][0]["mount"])
            graph_path = bundle / "metadata/graph.json"
            graph = json.loads(graph_path.read_text())
            graph["runnerRuntime"]["executionTarget"]["translation"]["version"] = "other"
            graph_path.write_text(json.dumps(graph))
            self.assertFalse(verify_bundle(bundle)["valid"])

    def test_native_oci_copy_reseals_private_files_for_nonroot_wine(self):
        from artifact.oci import create_oci_export_plan, prepare_oci_build_context, OCIExportError
        from runtime.arm64ec import seal_native_bundle, verified_native_plan
        manifest = self.recipe()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = create_bundle(manifest, root, dry_run=True)
            materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
            (bundle / "prefix/dosdevices").mkdir()
            (bundle / "prefix/dosdevices/c:").symlink_to("../drive_c")
            from core.windows_paths import prefix_target
            program = prefix_target(bundle / "prefix", manifest.launch.entrypoint)
            program.chmod(0o700)
            seal_native_bundle(bundle, manifest, build_execution_graph(manifest)["runnerRuntime"]["image"])
            metadata = bundle / "metadata/native-launch.json"
            metadata.chmod(0o600)
            original = metadata.read_bytes()
            with patch("runtime.arm64ec.verified_native_plan", wraps=verified_native_plan) as verify:
                plan = create_oci_export_plan(bundle, tag="local:test", graphics="desktop")
                verify.assert_called_once_with(bundle)
                verify.reset_mock()
                staged = prepare_oci_build_context(bundle, plan, root / "context") / "bundle"
                verify.assert_called_once_with(staged)
            self.assertEqual(plan["nativeLaunch"], json.loads(original))
            script = (root / "context/cage-app-launch").read_text()
            self.assertIn("/opt/cage/bundle/metadata/cage-desktop-launch.py", script)
            self.assertTrue(script.endswith('native-launch.json "$@"\n'))
            self.assertEqual(program.stat().st_mode & 0o777, 0o700)
            self.assertEqual(metadata.read_bytes(), original)
            self.assertEqual((staged / program.relative_to(bundle)).stat().st_mode & 0o777, 0o744)
            self.assertEqual((staged / "metadata/native-launch.json").stat().st_mode & 0o777, 0o644)
            legacy = json.loads(original)
            del legacy["launcherSha256"]
            metadata.write_text(json.dumps(legacy))
            old = create_oci_export_plan(bundle, tag="local:legacy", graphics="desktop")
            context = prepare_oci_build_context(bundle, old, root / "legacy")
            self.assertIn("/usr/lib/cage-runtime/runtime/desktop_launch.py", (context / "cage-app-launch").read_text())
            metadata.write_bytes(original)
            program.write_bytes(b"changed")
            with self.assertRaisesRegex(OCIExportError, "seed changed"):
                prepare_oci_build_context(bundle, plan, root / "changed")

    def test_x86_foundation_cannot_be_rebound_to_arm(self):
        from dataclasses import replace
        manifest = load_manifest(ROOT / "recipes/7zip.cage.yaml")
        module = manifest.modules[0]
        profile = synthetic_foundation_profile()
        bound = replace(module, install={**module.install, "runtimeArtifact": profile})
        manifest = replace(manifest, modules=[bound],
                           runtime=replace(manifest.runtime, provider="wine-arm64ec", version="11.20"))
        with self.assertRaisesRegex(ManifestError, "foundations are not qualified for ARM64EC"):
            resolve_manifest_runtime(manifest)

    def test_oci_carrier_must_match_architecture_and_locked_payload(self):
        target = runtime_target()
        labels = {"org.pelagian.cage.session-contract": "cage.native-wine/v1",
                  "io.cage.runtime.target-sha256": digest_json(target)}
        def inspect(arch="arm64", override=None):
            return subprocess.CompletedProcess([], 0, json.dumps([{
                "Architecture": arch, "Config": {"Labels": override or labels}}]), "")
        with patch("runtime.arm64ec.subprocess.run", return_value=inspect()):
            verify_container_runtime("podman", "test")
        for result in (inspect("amd64"), inspect(override={"io.cage.runtime.target-sha256": "bad"})):
            with patch("runtime.arm64ec.subprocess.run", return_value=result), self.assertRaises(DesktopError):
                verify_container_runtime("podman", "test")

    def test_amd64_target_refuses_incompatible_immutable_carrier_before_run(self):
        from builder.executor import execute_inside_container
        manifest = load_manifest(ROOT / "recipes/notepadplusplus-portable.cage.yaml").for_target("amd64")
        labels = {"org.pelagian.cage.session-contract": "cage.selkies-wayland/v1"}
        image = "sha256:" + "a" * 64
        for arch, meta in (("arm64", labels), ("amd64", {}), ("amd64", {**labels, "io.cage.runtime.candidate": "soda"})):
            with self.subTest(arch=arch, labels=meta), tempfile.TemporaryDirectory() as directory:
                bundle = create_bundle(manifest, Path(directory), dry_run=False)
                record = {"Id": image, "Os": "linux", "Architecture": arch, "Config": {"Labels": meta}}
                result = subprocess.CompletedProcess([], 0, json.dumps([record]), "")
                with (patch("builder.executor.subprocess.run", return_value=result),
                      patch("builder.executor._run_container_command", side_effect=AssertionError("started container")),
                      self.assertRaisesRegex(RuntimeError, "declared AMD64")):
                    execute_inside_container(manifest, bundle, engine="podman", image_ref=image)

    def test_declared_amd64_requires_the_inspected_identity(self):
        ref = "example.org/wine@sha256:" + "b" * 64
        config = "a" * 64
        record = dict(Id=config, RepoDigests=[ref], Os="linux", Architecture="amd64",
                      Config={"Labels": {"org.pelagian.cage.session-contract": "cage.selkies-wayland/v1"}})
        result = subprocess.CompletedProcess([], 0, json.dumps([record]), "")
        with patch("builder.executor.subprocess.run", return_value=result):
            for image in ("sha256:" + config, ref):
                self.assertEqual(_immutable_image_ref("podman", image, declared_amd64=True), image)
                with self.assertRaises(RuntimeError):
                    _immutable_image_ref("podman", image[:-1] + "f", declared_amd64=True)

    def test_podman_local_repository_and_bare_image_ids_are_frozen(self):
        digest = "a" * 64
        with patch("builder.executor.subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                   json.dumps([{"RepoDigests": ["localhost/cage/example@sha256:" + digest]}]), "")):
            self.assertEqual(_immutable_image_ref("podman", "cage/example:test"), "localhost/cage/example@sha256:" + digest)
        with patch("builder.executor.subprocess.run", return_value=subprocess.CompletedProcess([], 0,
                   json.dumps([{"RepoDigests": None, "Id": digest}]), "")):
            self.assertEqual(_immutable_image_ref("podman", "cage/example:test"), "sha256:" + digest)

    def test_cpio_rejects_traversal_links_and_setid_payload(self):
        entries = [
            [("../escape", stat.S_IFREG | 0o644, b"x", 1, 1)],
            [("usr/bin/escape", stat.S_IFLNK | 0o777, b"../../outside", 1, 1)],
            [("usr/bin/root", stat.S_IFREG | 0o4755, b"x", 1, 1)],
            [("usr/bin/pipe", stat.S_IFIFO | 0o644, b"", 1, 1)],
        ]
        for entry in entries:
            with tempfile.TemporaryDirectory() as td, self.assertRaises(DesktopError):
                extract_cpio(cpio(entry), td)

    def test_cpio_preserves_rpm_hardlinks_and_discards_desktop_registration(self):
        entries = [("usr/bin/a", stat.S_IFREG | 0o755, b"", 1, 2),
                   ("usr/bin/b", stat.S_IFREG | 0o755, b"native", 1, 2),
                   ("usr/share/applications/wine.desktop", stat.S_IFREG | 0o644, b"ignored", 2, 1)]
        with tempfile.TemporaryDirectory() as td:
            extract_cpio(cpio(entries), td)
            root = Path(td)
            self.assertEqual((root / "bin/a").read_bytes(), b"native")
            self.assertEqual((root / "bin/a").stat().st_ino, (root / "bin/b").stat().st_ino)
            self.assertFalse((root / "share/applications/wine.desktop").exists())


if __name__ == "__main__":
    unittest.main()
