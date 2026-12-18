"""Tests for Cage bundle inspect/verify commands."""
from __future__ import annotations
import copy
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from tests.bundle_fixtures import synthetic_foundation_profile

from pathlib import Path

from artifact.bundle import create_bundle
from artifact.inspection import inspect_bundle, verify_bundle
from core.manifest import Manifest
from runtime.launcher import build_run_plan


VALID = {
    "schemaVersion": "cage.app/v0",
    "name": "sample",
    "version": "1.0.0",
    "runtime": {"provider": "wine", "version": "9.0"},
    "modules": [
        {"type": "winetricks", "verbs": ["corefonts"]},
        {"type": "extract", "source": "file://app.zip", "target": "C:/Program Files/App"},
    ],
    "launch": {
        "entrypoint": "C:/Program Files/App/App.exe",
        "args": [],
        "env": {},
        "workingDirectory": "C:/Program Files/App",
    },
    "provenance": {"sources": []},
}


class BundleInspectionTests(unittest.TestCase):

    @patch("runtime.launcher.normalize_engine", side_effect=lambda engine: engine)
    def test_bundle_mount_uses_selinux_relabel_only_for_podman(self, _normalize_engine):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            for engine, options in (("podman", "ro,z"), ("docker", "ro")):
                with self.subTest(engine=engine):
                    plan = build_run_plan(bundle, graphics="headless", engine=engine, allow_non_runnable=True)
                    mount = f"{bundle.resolve()}:/opt/cage/bundle:{options}"
                    self.assertEqual(plan["container"]["bundleMount"], mount)
                    self.assertIn(mount, plan["container"]["argv"])

    def test_historical_archive_runner_bundle_is_rejected(self):
        cases = (
            ("manifest.cage.json", "runtime", "runner", "pol-4.3"),
            ("metadata/graph.json", "builderRuntime", "runnerSource", "archive"),
            ("metadata/graph.json", "runnerRuntime", "runnerUrl", "https://example.invalid/wine.tar.gz"),
            ("runtime/runtime.json", None, "runnerSha256", "a" * 64),
        )
        for filename, section, key, value in cases:
            with self.subTest(filename=filename, section=section), tempfile.TemporaryDirectory() as tmp:
                bundle = self._bundle(tmp)
                path = bundle / filename
                record = json.loads(path.read_text())
                fields = record[section] if section else record
                fields[key] = value
                path.write_text(json.dumps(record))
                result = verify_bundle(bundle)
                self.assertFalse(result["valid"])
                self.assertFalse(result["runnable"])
                self.assertTrue(any("historical archive-runner" in error for error in result["errors"]))

    def _bundle(self, tmp: str) -> Path:
        return create_bundle(Manifest.from_dict(VALID), Path(tmp), dry_run=True)

    def test_inspect_bundle_returns_runtime_graph_and_file_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            summary = inspect_bundle(bundle)

        self.assertEqual(summary["schemaVersion"], "cage.bundle-inspection/v0")
        self.assertEqual(summary["application"], {"name": "sample", "version": "1.0.0"})
        self.assertEqual(summary["runtime"]["runner"]["image"], "ghcr.io/pelagians/cage-wine:9.0")
        self.assertEqual(summary["graph"]["schemaVersion"], "cage.execution-graph/v0")
        self.assertEqual(summary["graph"]["nodes"], 11)
        self.assertEqual(summary["graph"]["edges"], 12)
        self.assertTrue(summary["files"]["metadata/graph.json"]["exists"])
        self.assertTrue(summary["provenance"]["dryRun"])

    def test_verify_bundle_accepts_valid_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            result = verify_bundle(bundle)

        self.assertEqual(result["schemaVersion"], "cage.bundle-verification/v0")
        self.assertTrue(result["valid"])
        self.assertEqual(result["errors"], [])
        self.assertTrue(any(check["id"] == "required-files" and check["ok"] for check in result["checks"]))
        self.assertTrue(any(check["id"] == "graph-runtime-match" and check["ok"] for check in result["checks"]))

    def test_verify_bundle_rejects_runtime_image_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            graph_path = bundle / "metadata" / "graph.json"
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            graph["runnerRuntime"]["image"] = "ghcr.io/pelagians/cage-wine:tampered"
            graph_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")

            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])
        check = next(check for check in result["checks"] if check["id"] == "graph-runtime-match")
        self.assertFalse(check["ok"])
        self.assertIn("image", "; ".join(result["errors"]))

    def _ordered_foundation_bundle(self, temporary):
        profile = synthetic_foundation_profile()
        return create_bundle(Manifest.from_dict({
            "schemaVersion": "cage.app/v0", "name": "ordered-foundation", "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "chocolatey", "install": {"packages": [package], "runtimeArtifact": profile}}
                        for package in ("7zip", "git")],
            "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
        }), Path(temporary), dry_run=True)

    def test_ordered_chocolatey_modules_share_one_verifiable_trust_root(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle = self._ordered_foundation_bundle(temporary)
            result = verify_bundle(bundle)
        self.assertTrue(result["valid"], result["errors"])

    def test_ordered_chocolatey_trust_root_rejects_missing_or_conflicting_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            bundle = self._ordered_foundation_bundle(temporary)
            path = bundle / "manifest.cage.json"
            original = json.loads(path.read_text())
            for changes in (None, {"manifestSha256": "a" * 64},
                            {"sessionContract": None}, {"wineImage": "ghcr.io/pelagians/cage-wine@sha256:" + "e" * 64},
                            {"url": "https://invalid_host/runtime"}):
                with self.subTest(changes=changes):
                    record = copy.deepcopy(original)
                    install = record["modules"][1]["install"]
                    if changes is None:
                        install.pop("runtimeArtifact")
                    else:
                        install["runtimeArtifact"].update(changes)
                    path.write_text(json.dumps(record))
                    result = verify_bundle(bundle)
                    trust = next(check for check in result["checks"] if check["id"] == "foundation-trust-root")
                    self.assertFalse(trust["ok"])

    def test_verify_bundle_rejects_coherent_runtime_image_tampering_against_foundation_pin(self):
        pinned = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
        tampered = "ghcr.io/pelagians/cage-wine@sha256:" + "e" * 64
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "foundation-bundle",
            "version": "1.0.0",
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
                    "wineImage": pinned,
                    "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
                },
            }}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(data), Path(tmp), dry_run=True)
            runtime_path = bundle / "runtime/runtime.json"
            graph_path = bundle / "metadata/graph.json"
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            runtime["ociImage"] = tampered
            runtime["digest"] = "e" * 64
            for key in ("builderRuntime", "runnerRuntime"):
                graph[key]["image"] = tampered
                graph[key]["ociImage"] = tampered
                graph[key]["digest"] = "e" * 64
            runtime_path.write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
            graph_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")

            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])
        check = next(check for check in result["checks"] if check["id"] == "foundation-trust-root")
        self.assertFalse(check["ok"])

    def test_verify_bundle_rejects_coherent_runtime_environment_tampering(self):
        pinned = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "foundation-environment",
            "version": "1.0.0",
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
                    "wineImage": pinned,
                    "wineVersions": ["wine-11.0"],
                    "environment": {"WINEDLLOVERRIDES": ""},
                },
            }}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(data), Path(tmp), dry_run=True)
            runtime_path = bundle / "runtime/runtime.json"
            graph_path = bundle / "metadata/graph.json"
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            runtime["environment"] = {"WINEDLLOVERRIDES": "tampered"}
            graph["builderRuntime"]["environment"] = {"WINEDLLOVERRIDES": "tampered"}
            graph["runnerRuntime"]["environment"] = {"WINEDLLOVERRIDES": "tampered"}
            runtime_path.write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
            graph_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")

            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])
        check = next(check for check in result["checks"] if check["id"] == "foundation-trust-root")
        self.assertFalse(check["ok"])

    def test_verify_bundle_rejects_graph_launch_environment_tampering(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            graph_path = bundle / "metadata/graph.json"
            launch_path = bundle / "launch/entrypoint.json"
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            launch = json.loads(launch_path.read_text(encoding="utf-8"))
            graph["launch"]["env"] = {"WINEDLLOVERRIDES": "mscoree=n"}
            launch["env"] = {"WINEDLLOVERRIDES": "mscoree=n"}
            graph_path.write_text(json.dumps(graph), encoding="utf-8")
            launch_path.write_text(json.dumps(launch), encoding="utf-8")
            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])
        check = next(check for check in result["checks"] if check["id"] == "launch-match")
        self.assertFalse(check["ok"])

    def test_pinned_foundation_profile_rejects_coherent_tampering(self):
        pinned = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
        artifact = {
            "id": "foundation-default",
            "url": "https://example.invalid/runtime.tar.gz",
            "evidenceUrl": "https://example.invalid/runtime.json",
            "schemaVersion": "cage.foundation-profile/v1",
            "manifestUrl": "https://example.invalid/manifest.json",
            "manifestSha256": "c" * 64,
            "wineImage": pinned,
            "wineVersions": ["wine-11.0"],
            "environment": {"WINEDLLOVERRIDES": ""},
        }
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "default-foundation",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "chocolatey", "install": {"packages": [], "runtimeArtifact": artifact}}],
        }
        with tempfile.TemporaryDirectory() as tmp:
            bundle = create_bundle(Manifest.from_dict(data), Path(tmp), dry_run=True)
            serialized = json.loads((bundle / "manifest.cage.json").read_text(encoding="utf-8"))
            self.assertEqual(serialized["modules"][0]["install"]["runtimeArtifact"], artifact)
            runtime_path = bundle / "runtime/runtime.json"
            graph_path = bundle / "metadata/graph.json"
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            graph = json.loads(graph_path.read_text(encoding="utf-8"))
            tampered = "ghcr.io/pelagians/cage-wine@sha256:" + "e" * 64
            runtime.update({"ociImage": tampered, "digest": "e" * 64})
            for key in ("builderRuntime", "runnerRuntime"):
                graph[key].update({"image": tampered, "ociImage": tampered, "digest": "e" * 64})
            runtime_path.write_text(json.dumps(runtime, indent=2) + "\n", encoding="utf-8")
            graph_path.write_text(json.dumps(graph, indent=2) + "\n", encoding="utf-8")

            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])

    def test_unbound_foundation_is_valid_only_as_non_runnable_dry_run_placeholder(self):
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "missing-foundation",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "chocolatey", "install": {"packages": []}}],
        }
        for dry_run, expected_valid in ((True, True), (False, False)):
            with self.subTest(dry_run=dry_run), tempfile.TemporaryDirectory() as tmp:
                bundle = create_bundle(Manifest.from_dict(data), Path(tmp), dry_run=dry_run)
                result = verify_bundle(bundle)
                self.assertEqual(result["valid"], expected_valid)
                self.assertFalse(result["runnable"])

    def test_verify_bundle_rejects_missing_graph(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            (bundle / "metadata" / "graph.json").unlink()
            result = verify_bundle(bundle)

        self.assertFalse(result["valid"])
        self.assertIn("missing required file: metadata/graph.json", result["errors"])

    def test_cli_bundle_inspect_and_verify(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            inspect_proc = subprocess.run(
                [sys.executable, "-m", "cage", "bundle", "inspect", str(bundle)],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(inspect_proc.returncode, 0, inspect_proc.stderr)
            summary = json.loads(inspect_proc.stdout)
            self.assertEqual(summary["application"]["name"], "sample")

            verify_proc = subprocess.run(
                [sys.executable, "-m", "cage", "bundle", "verify", str(bundle)],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(verify_proc.returncode, 0, verify_proc.stderr)
            self.assertTrue(json.loads(verify_proc.stdout)["valid"])

    def test_cli_bundle_verify_exits_nonzero_for_invalid_bundle(self):
        with tempfile.TemporaryDirectory() as tmp:
            bundle = self._bundle(tmp)
            (bundle / "metadata" / "graph.json").unlink()
            proc = subprocess.run(
                [sys.executable, "-m", "cage", "bundle", "verify", str(bundle)],
                cwd=Path(__file__).resolve().parents[1],
                text=True,
                capture_output=True,
                check=False,
            )

        self.assertEqual(proc.returncode, 1)
        self.assertFalse(json.loads(proc.stdout)["valid"])


if __name__ == "__main__":
    unittest.main()
