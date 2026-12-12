"""Tests for Phase 5D local artifact index and app-name resolution."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from artifact.bundle import create_bundle
from artifact.index import (
    ARTIFACT_INDEX_SCHEMA_VERSION,
    default_index_path,
    list_artifacts,
    register_bundle,
    resolve_artifact,
)
from artifact.inspection import verify_bundle
from core.manifest import Manifest

APP = {
    "schemaVersion": "cage.app/v0",
    "name": "indexed-demo",
    "version": "1.2.3",
    "runtime": {"provider": "wine", "version": "latest"},
    "launch": {
        "entrypoint": "C:/Program Files/IndexedDemo/demo.exe",
        "workingDirectory": "C:/Program Files/IndexedDemo",
    },
    "exports": [],
    "provenance": {"sources": []},
}
FIXTURE = "tests/fixtures/indexed-demo.cage.yaml"


def _make_bundle(tmp: str | Path) -> Path:
    return create_bundle(Manifest.from_dict(APP), Path(tmp), dry_run=True)


class ArtifactIndexModuleTests(unittest.TestCase):
    def test_parallel_registration_preserves_each_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            index_path = default_index_path(tmp)
            bundles = [
                create_bundle(Manifest.from_dict({**APP, "version": f"1.2.{i}"}), Path(tmp), dry_run=True)
                for i in range(8)
            ]
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda bundle: register_bundle(bundle, index_path=index_path), bundles))
            self.assertEqual(len(list_artifacts(index_path)["artifacts"]["indexed-demo"]), len(bundles))

    def test_register_bundle_writes_index_entry_with_latest_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(tmp)
            index_path = Path(tmp) / ".cage" / "artifacts.json"

            entry = register_bundle(bundle, index_path=index_path)
            index = json.loads(index_path.read_text(encoding="utf-8"))

        self.assertEqual(entry["application"], {"name": "indexed-demo", "version": "1.2.3"})
        self.assertEqual(index["schemaVersion"], ARTIFACT_INDEX_SCHEMA_VERSION)
        self.assertEqual(index["latest"]["indexed-demo"], "1.2.3")
        self.assertEqual(index["artifacts"]["indexed-demo"]["1.2.3"]["bundle"], str(bundle))
        self.assertEqual(index["artifacts"]["indexed-demo"]["1.2.3"]["runtime"]["resolvedVersion"], "11.0")
        self.assertEqual(index["artifacts"]["indexed-demo"]["1.2.3"]["verification"]["valid"], True)

    def test_resolve_artifact_supports_latest_and_specific_versions(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = _make_bundle(tmp)
            index_path = register_bundle(bundle, index_path=Path(tmp) / ".cage" / "artifacts.json")["indexPath"]

            latest = resolve_artifact("indexed-demo", index_path=index_path)
            versioned = resolve_artifact("indexed-demo@1.2.3", index_path=index_path)

        self.assertEqual(latest["bundle"], str(bundle))
        self.assertEqual(versioned["bundle"], str(bundle))
        self.assertEqual(versioned["application"]["version"], "1.2.3")

    def test_default_index_path_lives_under_output_directory(self):
        self.assertEqual(
            default_index_path(Path("dist")),
            Path("dist").resolve() / ".cage" / "artifacts.json",
        )

    def test_bundle_and_index_use_canonical_output_root_through_symlinked_parent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_output = root / "real-output"
            real_output.mkdir()
            linked_output = root / "linked-output"
            linked_output.symlink_to(real_output, target_is_directory=True)

            bundle = _make_bundle(linked_output)
            index_path = default_index_path(linked_output)
            entry = register_bundle(bundle, index_path=index_path)

            self.assertEqual(bundle, real_output / "indexed-demo-1.2.3")
            self.assertEqual(index_path, real_output / ".cage" / "artifacts.json")
            self.assertEqual(Path(entry["bundle"]), bundle)
            self.assertTrue(verify_bundle(bundle)["valid"])


class ArtifactIndexCLITests(unittest.TestCase):
    def test_build_registers_bundle_and_artifacts_list_outputs_index(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "dist"
            build = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "build",
                    FIXTURE,
                    "--dry-run",
                    "--output",
                    str(output),
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            build_payload = json.loads(build.stdout)
            index_path = output / ".cage" / "artifacts.json"
            self.assertEqual(build_payload["artifactIndex"], str(index_path))
            self.assertTrue(index_path.exists())

            listed = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "artifacts",
                    "list",
                    "--index",
                    str(index_path),
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(listed.returncode, 0, listed.stderr)
        payload = json.loads(listed.stdout)
        self.assertEqual(payload["schemaVersion"], ARTIFACT_INDEX_SCHEMA_VERSION)
        self.assertIn("indexed-demo", payload["artifacts"])

    def test_cli_resolve_and_run_plan_accept_app_name_but_oci_rejects_dry_run_bundle(self):
        root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "dist"
            build = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "build",
                    FIXTURE,
                    "--dry-run",
                    "--output",
                    str(output),
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            index_path = output / ".cage" / "artifacts.json"

            resolved = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "artifacts",
                    "resolve",
                    "indexed-demo",
                    "--index",
                    str(index_path),
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            run = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "run",
                    "indexed-demo",
                    "--artifact-index",
                    str(index_path),
                    "--dry-run",
                    "--graphics",
                    "headless",
                    "--engine",
                    "docker",
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )
            export = subprocess.run(
                [
                    sys.executable,
                    "cmd/cage.py",
                    "export",
                    "oci",
                    "indexed-demo",
                    "--artifact-index",
                    str(index_path),
                    "--tag",
                    "local/indexed-demo:1.2.3",
                    "--dry-run",
                ],
                cwd=root,
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(export.returncode, 5, export.stderr)
        self.assertTrue(json.loads(resolved.stdout)["bundle"].endswith("indexed-demo-1.2.3"))
        self.assertEqual(json.loads(run.stdout)["schemaVersion"], "cage.run-plan/v0")
        self.assertIn("not runnable", export.stderr)


if __name__ == "__main__":
    unittest.main()
