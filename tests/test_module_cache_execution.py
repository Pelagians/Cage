"""Tests for module payload cache wiring."""
from __future__ import annotations

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from artifact.bundle import create_bundle
from builder.executor import execute_inside_container
from cage.cli import build_parser
from compat.evidence import run_compat_test
from core.manifest import Manifest
from tests.bundle_fixtures import materialize_runnable_prefix, record_successful_build_task


MANIFEST = {
    "schemaVersion": "cage.app/v0",
    "name": "module-cache-app",
    "version": "1.0.0",
    "runtime": {"provider": "wine", "version": "latest"},
    "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
    "provenance": {"sources": []},
}


class ModuleCacheExecutionTests(unittest.TestCase):
    def test_execute_inside_container_mounts_module_cache_for_real_build(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cache = tmp / "module-cache"
            manifest = Manifest.from_dict(MANIFEST)
            bundle = create_bundle(manifest, tmp / "dist", dry_run=False)

            class Completed:
                returncode = 0
                stdout = "container ok"
                stderr = ""

            def fake_run(argv, **_kwargs):
                materialize_runnable_prefix(
                    bundle,
                    entrypoint=MANIFEST["launch"]["entrypoint"],
                )
                record_successful_build_task(bundle, argv)
                return Completed()

            runtime_image = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
            with patch("builder.executor._run_container_command", side_effect=fake_run) as run, patch("sys.stderr", io.StringIO()):
                result = execute_inside_container(
                    manifest,
                    bundle,
                    engine="podman",
                    image_ref=runtime_image,
                    timeout=5,
                    workspace=tmp,
                    module_cache_dir=cache,
                )

        self.assertTrue(result.success)
        argv = run.call_args.args[0]
        self.assertEqual(
            argv[3:6],
            ["--userns=keep-id", "--user", "0:0"],
        )
        self.assertIn(f"PUID={os.getuid()}", argv)
        self.assertIn(f"PGID={os.getgid()}", argv)
        self.assertIn(f"{tmp.resolve()}:/workspace:ro,z", argv)
        self.assertIn(f"{cache.resolve()}:/opt/cage-module-cache:z", argv)
        self.assertIn("CAGE_MODULE_CACHE_DIR=/opt/cage-module-cache", argv)
        self.assertIn(f"CAGE_RUNTIME_IMAGE={runtime_image}", argv)
        self.assertEqual(result.image_ref, runtime_image)
        self.assertEqual(result.module_cache["containerDir"], "/opt/cage-module-cache")

    def test_execute_inside_container_normalizes_docker_emulation_to_podman(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            cache = tmp / "module-cache"
            manifest = Manifest.from_dict(MANIFEST)
            bundle = create_bundle(manifest, tmp / "dist", dry_run=False)

            class Completed:
                returncode = 0
                stdout = "container ok"
                stderr = ""

            with (
                patch("builder.executor._find_engine", return_value="podman") as find_engine,
                patch("builder.executor._run_container_command", return_value=Completed()) as run,
                patch("sys.stderr", io.StringIO()),
            ):
                result = execute_inside_container(
                    manifest,
                    bundle,
                    engine="docker",
                    image_ref="local/runtime:test",
                    timeout=5,
                    workspace=tmp,
                    module_cache_dir=cache,
                )

        find_engine.assert_called_once_with("docker")
        self.assertEqual(result.engine, "podman")
        argv = run.call_args.args[0]
        self.assertEqual(argv[0], "podman")
        self.assertIn(f"{bundle.resolve()}:/opt/cage:z", argv)
        self.assertIn(f"{cache.resolve()}:/opt/cage-module-cache:z", argv)


    @patch("container.manager.normalize_engine", new=lambda engine: engine)
    def test_execute_inside_container_uses_build_network_without_changing_runtime_network(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            data = dict(MANIFEST)
            data["runtime"] = {"provider": "wine", "version": "latest", "network": "none"}
            data["build"] = {"network": "host"}
            manifest = Manifest.from_dict(data)
            bundle = create_bundle(manifest, tmp / "dist", dry_run=False)

            class Completed:
                returncode = 0
                stdout = "container ok"
                stderr = ""

            def fake_run(*_args, **_kwargs):
                materialize_runnable_prefix(
                    bundle,
                    entrypoint=MANIFEST["launch"]["entrypoint"],
                )
                return Completed()

            with patch("builder.executor._run_container_command", side_effect=fake_run) as run, patch("sys.stderr", io.StringIO()):
                execute_inside_container(
                    manifest,
                    bundle,
                    engine="docker",
                    image_ref="local/runtime:test",
                    timeout=5,
                    workspace=tmp,
                )

        argv = run.call_args.args[0]
        self.assertNotIn("--userns=keep-id", argv)
        self.assertNotIn("--user", argv)
        self.assertIn(f"PUID={os.getuid()}", argv)
        self.assertIn(f"PGID={os.getgid()}", argv)
        self.assertIn("--network", argv)
        self.assertEqual(argv[argv.index("--network") + 1], "host")

    def test_none_network_is_explicit_for_both_engines(self):
        for engine in ("docker", "podman"):
            with self.subTest(engine=engine), tempfile.TemporaryDirectory() as tmpdir:
                tmp = Path(tmpdir)
                manifest = Manifest.from_dict(MANIFEST)
                bundle = create_bundle(manifest, tmp / "dist", dry_run=False)

                class Completed:
                    returncode = 0
                    stdout = "container ok"
                    stderr = ""

                def fake_run(*_args, **_kwargs):
                    materialize_runnable_prefix(bundle, entrypoint=MANIFEST["launch"]["entrypoint"])
                    return Completed()

                with patch("builder.executor._find_engine", return_value=engine), patch(
                    "builder.executor._run_container_command", side_effect=fake_run
                ) as run, patch("sys.stderr", io.StringIO()):
                    execute_inside_container(manifest, bundle, engine=engine,
                        image_ref="local/runtime:test", timeout=5, workspace=tmp)
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index("--network") + 1], "none")

    def test_build_and_compat_cli_accept_module_cache_dir(self):
        parser = build_parser()

        build_args = parser.parse_args([
            "build", "recipes/7zip.cage.yaml", "--module-cache-dir", "/tmp/cage-modules"
        ])
        compat_args = parser.parse_args([
            "compat", "test", "recipes/7zip.cage.yaml", "--module-cache-dir", "/tmp/cage-modules"
        ])

        self.assertEqual(build_args.module_cache_dir, "/tmp/cage-modules")
        self.assertEqual(compat_args.module_cache_dir, "/tmp/cage-modules")

    def test_compat_real_build_uses_foundation_pinned_image(self):
        image = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
        data = {
            **MANIFEST,
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "chocolatey", "install": {
                "packages": [],
                "runtimeArtifact": {
                    "id": "foundation-test",
                    "url": "https://example.invalid/runtime.tar.gz",
                    "evidenceUrl": "https://example.invalid/runtime.json",
                    "schemaVersion": "cage.foundation-profile/v1",
                    "manifestUrl": "https://example.invalid/manifest.json",
                    "manifestSha256": "c" * 64,
                    "wineImage": image,
                    "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
                },
            }}],
        }
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            manifest_path = root / "recipe.cage.json"
            manifest_path.write_text(__import__("json").dumps(data), encoding="utf-8")

            def fake_execute(manifest, bundle_path, **kwargs):
                from builder.executor import BuildResult
                self.assertEqual(kwargs["image_ref"], image)
                return BuildResult(
                    success=False,
                    bundle_path=str(bundle_path),
                    runtime_provider=manifest.runtime.provider,
                    runtime_version=manifest.runtime.version,
                    image_ref=kwargs["image_ref"],
                    engine=kwargs.get("engine") or "podman",
                    exit_code=1,
                )

            with patch("compat.evidence.execute_inside_container", side_effect=fake_execute):
                result = run_compat_test(
                    manifest_path,
                    output_dir=root / "dist",
                    workspace=root,
                    mode="build",
                )
            bundle = Path(result["build"]["bundle"])
            graph = __import__("json").loads((bundle / "metadata/graph.json").read_text(encoding="utf-8"))

        self.assertEqual(graph["builderRuntime"]["image"], image)

    def test_compat_real_build_propagates_module_cache_dir(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            manifest_path = root / "recipe.cage.json"
            manifest_path.write_text(__import__("json").dumps(MANIFEST), encoding="utf-8")
            cache = root / "module-cache"

            def fake_execute(manifest, bundle_path, *, engine, image_ref, timeout, workspace, module_cache_dir=None):
                from builder.executor import BuildResult
                self.assertEqual(Path(module_cache_dir), cache)
                return BuildResult(
                    success=True,
                    bundle_path=str(bundle_path),
                    runtime_provider=manifest.runtime.provider,
                    runtime_version=manifest.runtime.version,
                    image_ref=image_ref or "local/runtime:test",
                    engine=engine or "podman",
                    module_cache={"containerDir": "/opt/cage-module-cache"},
                )

            with patch("compat.evidence.execute_inside_container", side_effect=fake_execute):
                result = run_compat_test(
                    manifest_path,
                    output_dir=root / "dist",
                    workspace=root,
                    mode="build",
                    module_cache_dir=cache,
                )

        self.assertTrue(result["success"])
        self.assertEqual(result["build"]["execution"]["moduleCache"]["containerDir"], "/opt/cage-module-cache")


if __name__ == "__main__":
    unittest.main()
