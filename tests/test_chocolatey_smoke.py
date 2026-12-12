"""Chocolatey local package lifecycle and diagnostic contracts."""
from __future__ import annotations

import io
from email import message_from_bytes
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

from core.chocolatey.assets import asset_sha256, load_asset, load_asset_bytes
from core.manifest import Manifest, load_manifest

ROOT = Path(__file__).resolve().parents[1]
SMOKE_NUPKG = "cage-chocolatey-smoke.0.1.0.nupkg"
RUNTIME = {
    "id": "cfw-runtime-test",
    "url": "https://example.invalid/cfw-runtime-prefix.tar.gz",
    "evidenceUrl": "https://example.invalid/runtime.json",
    "manifestUrl": "https://example.invalid/cfw-runtime-manifest.json",
    "manifestSha256": "c" * 64,
    "wineImage": "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64,
    "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
}


def _steps():
    manifest = Manifest.from_dict({
        "schemaVersion": "cage.app/v0",
        "name": "smoke-test",
        "version": "1.0.0",
        "runtime": {"provider": "wine", "version": "11.0"},
        "modules": [{
            "type": "chocolatey",
            "install": {"packages": ["7zip"], "runtimeArtifact": dict(RUNTIME)},
        }],
        "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
    })
    return manifest.modules[0].foundation_steps() + manifest.modules[0].build()


class ChocolateySmokePackageTests(unittest.TestCase):
    def test_packaged_smoke_nupkg_matches_committed_source(self):
        package = load_asset_bytes(SMOKE_NUPKG)
        self.assertRegex(asset_sha256(SMOKE_NUPKG), r"^[0-9a-f]{64}$")
        expected_members = {
            "cage-chocolatey-smoke.nuspec",
            "tools/chocolateyInstall.ps1",
            "tools/chocolateyUninstall.ps1",
        }
        with zipfile.ZipFile(io.BytesIO(package)) as archive:
            names = set(archive.namelist())
            self.assertEqual(names, expected_members)
            archived = {name: archive.read(name) for name in expected_members}

        fixture_root = ROOT / "tests/fixtures/chocolatey-feed"
        fixture_source = fixture_root / "source"
        source_members = {
            "cage-chocolatey-smoke.nuspec": fixture_source / "cage-chocolatey-smoke.nuspec",
            "tools/chocolateyInstall.ps1": fixture_source / "tools/chocolateyInstall.ps1",
            "tools/chocolateyUninstall.ps1": fixture_source / "tools/chocolateyUninstall.ps1",
        }
        for name, source in source_members.items():
            with self.subTest(name=name):
                self.assertEqual(archived[name], source.read_bytes())

        fixture_package = fixture_root / SMOKE_NUPKG
        self.assertEqual(package, fixture_package.read_bytes())
        builder = runpy.run_path(str(fixture_root / "build_smoke_package.py"))
        with tempfile.TemporaryDirectory() as temporary:
            rebuilt = Path(temporary) / SMOKE_NUPKG
            builder["build"](rebuilt)
            self.assertEqual(package, rebuilt.read_bytes())

        install = archived["tools/chocolateyInstall.ps1"].decode("utf-8")
        uninstall = archived["tools/chocolateyUninstall.ps1"].decode("utf-8")
        self.assertIn("chocolateyInstaller.psm1", install)
        self.assertIn("Get-ToolsLocation", install)
        self.assertIn("chocolatey-smoke.sentinel", install)
        self.assertIn("CAGE_CHOCOLATEY_SMOKE", install)
        self.assertIn("PSVersion", install)
        self.assertIn("ProcessPath", install)
        self.assertIn("Is64BitProcess", install)
        self.assertIn("CAGE_CHOCOLATEY_SMOKE_RUN_ID", install)
        self.assertIn("RunId", install)
        self.assertIn("Remove-Item", uninstall)
        self.assertIn("uninstall-proof", uninstall)
        self.assertIn("RunId", uninstall)

    def test_built_wheel_contains_smoke_fixture_and_source_release_notices(self):
        with tempfile.TemporaryDirectory() as temporary:
            temporary_path = Path(temporary)
            source_copy = temporary_path / "source"
            shutil.copytree(
                ROOT,
                source_copy,
                ignore=shutil.ignore_patterns(
                    ".cage", "sources",
                    ".git", ".venv", "build", "dist", "*.egg-info", "__pycache__"
                ),
            )
            uv = shutil.which("uv")
            command = (
                [uv, "build", "--wheel", "--out-dir", str(temporary_path), str(source_copy)]
                if uv
                else [
                    sys.executable,
                    "-m",
                    "pip",
                    "wheel",
                    str(source_copy),
                    "--no-deps",
                    "--wheel-dir",
                    temporary,
                ]
            )
            subprocess.run(command, cwd=ROOT, check=True, capture_output=True, text=True)
            wheels = list(Path(temporary).glob("*.whl"))
            self.assertEqual(len(wheels), 1)
            with zipfile.ZipFile(wheels[0]) as wheel:
                names = wheel.namelist()
                self.assertIn(f"core/chocolatey/assets/{SMOKE_NUPKG}", names)
                self.assertNotIn("core/chocolatey/assets.py", names)
                self.assertNotIn("runtime/vendor/fex-2610-cage1/libarm64ecfex.dll.xz", names)
                self.assertIn("runtime/vendor/fex-2610-cage1/source.json", names)
                info = next(name for name in names if name.endswith(".dist-info/METADATA"))
                metadata = message_from_bytes(wheel.read(info))
                self.assertEqual(metadata["License-Expression"], "GPL-3.0-only")
                self.assertIn("Development Status :: 4 - Beta", metadata.get_all("Classifier"))
                licenses = metadata.get_all("License-File")
                self.assertIn("COPYING", licenses)
                self.assertIn("THIRD_PARTY_ACKNOWLEDGEMENTS.md", licenses)
                self.assertIn("docs/licensing/mono-source-notices/Scoop-Shim-LICENSE.txt", licenses)
                self.assertNotIn("LICENSES/HISTORICAL-MIT.md", licenses)
                self.assertTrue(all(info.rsplit("/", 1)[0] + "/licenses/" + name in names for name in licenses))

    def test_local_lifecycle_step_precedes_user_package_install(self):
        steps = _steps()
        descriptions = [step.description for step in steps]
        smoke_index = descriptions.index("Prove Chocolatey local package lifecycle")
        package_index = descriptions.index("Install Chocolatey packages: 7zip")
        self.assertLess(smoke_index, package_index)
        smoke = "\n".join(steps[smoke_index].commands)
        self.assertIn(SMOKE_NUPKG, smoke)
        self.assertIn("--source \"$smoke_feed\"", smoke)
        self.assertIn('"${choco_package_launcher[@]}" install \\\n  cage-chocolatey-smoke', smoke)
        self.assertIn('"${choco_package_launcher[@]}" uninstall \\\n  cage-chocolatey-smoke', smoke)
        self.assertIn("CFW_CHOCOLATEY_QUERY_LAUNCHER", smoke)
        self.assertIn("CFW_CHOCOLATEY_PACKAGE_LAUNCHER", smoke)
        self.assertIn('"${choco_package_launcher[@]}" install', smoke)
        self.assertIn('"${choco_package_launcher[@]}" uninstall', smoke)
        self.assertIn("CAGE_CHOCOLATEY_SMOKE_SETTLE_TIMEOUT:-120s", smoke)
        self.assertIn('uninstall_proof.get("markerRemoved") is True', smoke)
        self.assertIn('"$marker_query_after_rc"', smoke)
        self.assertIn("marker_removed_rc, marker_query_after_rc, uninstall_proof_rc", smoke)
        self.assertIn("markerRegistryQueryAfterUninstall", smoke)
        self.assertIn("uninstallSettle", smoke)
        self.assertEqual(smoke.count("--use-system-powershell"), 3)
        self.assertIn("chocolatey-smoke.sentinel", smoke)
        self.assertIn("CAGE_CHOCOLATEY_SMOKE", smoke)
        self.assertIn("chocolatey-smoke.json", smoke)
        self.assertIn("choco --version after uninstall", smoke)
        self.assertIn("initialStateClean", smoke)
        self.assertNotIn("community.chocolatey.org", smoke)

    def test_bootstrap_only_fixture_uses_the_released_default_runtime(self):
        manifest = load_manifest(ROOT / "tests/fixtures/chocolatey-bootstrap-smoke.cage.yaml")
        steps = manifest.modules[0].foundation_steps() + manifest.modules[0].build()
        descriptions = [step.description for step in steps]

        self.assertEqual(manifest.modules[0].install, {"packages": []})
        self.assertIn("Seed CFW prepared prefix", descriptions)
        self.assertIn("Prove Chocolatey local package lifecycle", descriptions)
        self.assertFalse(any(name.startswith("Install Chocolatey packages:") for name in descriptions))

        workflow = (ROOT / ".github/workflows/chocolatey-smoke.yml").read_text(encoding="utf-8")
        self.assertIn("CAGE_RUNTIME_IMAGE: cage-wine-cfw-candidate:${{ github.sha }}", workflow)
        self.assertIn("podman build", workflow)
        self.assertIn("--test-legacy-prepared-prefix", workflow)
        self.assertNotIn("if: needs.runtime-profile.outputs.qualified == 'true'", workflow)
        self.assertNotIn("if: steps.runtime.outputs.available == 'true'", workflow)
        self.assertIn("validate_profile(DEFAULT_CFW_RUNTIME_ARTIFACT)", workflow)
        self.assertNotIn("runtime-profile:", workflow)
        self.assertIn("CFW runtime evidence", workflow)
        self.assertIn("chocolatey-diagnostic.json", workflow)
        self.assertIn("chocolatey-feature-policy.json", workflow)
        self.assertIn("chocolatey-smoke.json", workflow)
        self.assertLess(
            workflow.index("echo '--- build tail ---'"),
            workflow.index("echo '--- wineboot ---'"),
        )
        self.assertLess(
            workflow.index("echo '--- wineboot ---'"),
            workflow.index("echo '--- Chocolatey version log ---'"),
        )
        self.assertLess(
            workflow.index("echo '--- Chocolatey version log ---'"),
            workflow.index("echo '--- CFW runtime manifest ---'"),
        )
        self.assertIn('tail -30 "$bundle/logs/chocolatey-diagnostics/choco-version.log"', workflow)
        self.assertIn('tail -40 "$bundle/logs/chocolatey-diagnostics/choco-live-process-tree.log"', workflow)
        self.assertIn("Upload lifecycle evidence", workflow)
        self.assertIn("dist/*/metadata/chocolatey-*.json", workflow)
        self.assertIn("dist/*/metadata/cfw-runtime*.json", workflow)
        self.assertNotIn("/tmp/cage-lifecycle-bundle.tar.gz", workflow)
        self.assertNotIn("            dist\n            /tmp/cage-chocolatey-smoke.log", workflow)
        self.assertNotIn("KB3AIK_EN.iso", workflow)
        self.assertNotIn("wmf-dpx-extract.log", workflow)
        self.assertNotIn("powershell-engine.json", workflow)

    def test_lifecycle_outer_timeouts_cover_cumulative_inner_probes(self):
        steps = {step.description: step for step in _steps()}
        self.assertEqual(steps["Diagnose Chocolatey readiness"].timeout, 600)
        self.assertEqual(steps["Verify Chocolatey external-host policy"].timeout, 360)
        self.assertEqual(steps["Prove Chocolatey local package lifecycle"].timeout, 1800)

    def test_runtime_profile_includes_smoke_package_hash(self):
        record = "\n".join(_steps()[0].commands)
        self.assertIn(asset_sha256(SMOKE_NUPKG), record)


class ChocolateyDiagnosticTierTests(unittest.TestCase):
    def test_verification_has_required_advisory_and_failure_only_tiers(self):
        verify = load_asset("verify-chocolatey.sh")
        self.assertIn('"required"', verify)
        self.assertIn('"advisory"', verify)
        self.assertIn('"failureOnly"', verify)
        self.assertIn('"failedChecks"', verify)
        self.assertIn('"returnCodes"', verify)
        self.assertIn('"chocoVersion": int(version_rc)', verify)
        self.assertIn('"chocoVersionSettle": int(version_settle_rc)', verify)
        self.assertIn('CAGE_CHOCOLATEY_VERIFY_TIMEOUT:-300s', verify)
        self.assertIn('CAGE_CHOCOLATEY_VERIFY_SETTLE_TIMEOUT:-120s', verify)
        self.assertIn("timeout --kill-after=15s", verify)
        self.assertIn("wineserver -w", verify)
        self.assertIn("cage_chocolatey_collect_failure_diagnostics", verify)
        self.assertIn('if [ "$required_status" != "passed" ]', verify)
        helper = load_asset("failure-diagnostics.sh")
        self.assertIn("CAGE_CHOCOLATEY_FAILURE_INVENTORY_TIMEOUT", helper)
        self.assertIn("/proc", helper)
        self.assertIn("choco-live-process-tree.log", helper)
        self.assertNotIn("ps -eo", helper)

    def test_failure_collector_retains_both_snapshots_and_bounded_inventories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            prefix = root / "prefix"
            choco = prefix / "drive_c/ProgramData/chocolatey"
            choco.mkdir(parents=True)
            (choco / "choco.exe").write_bytes(b"choco")
            (choco / "extra.txt").write_text("extra")
            binary = root / "bin"
            binary.mkdir()
            wine = binary / "wine"
            wine.write_text("#!/bin/sh\necho fake-wine\nexit 1\n")
            wine.chmod(0o755)
            metadata = root / "bundle/metadata/diagnostic.json"
            metadata.parent.mkdir(parents=True)
            metadata.write_text('{"status":"failed"}')
            helper = root / "failure-diagnostics.sh"
            helper.write_text(load_asset("failure-diagnostics.sh"))
            result = subprocess.run(
                ["bash", "-c", 'source "$1"; cage_chocolatey_collect_failure_diagnostics "$2" test',
                 "bash", str(helper), str(metadata)],
                env={**os.environ, "PATH": f"{binary}:{os.environ['PATH']}",
                     "WINEPREFIX": str(prefix), "CAGE_BUNDLE_MOUNT": str(root / "bundle"),
                     "CFW_CHOCOLATEY_WINDOWS_PATH": r"C:\ProgramData\chocolatey\choco.exe",
                     "CFW_CHOCOLATEY_PREFIX_PATH": str(choco / "choco.exe"),
                     "CFW_CHOCOLATEY_QUERY_LAUNCHER": "wine",
                     "CAGE_CHOCOLATEY_LIVE_SNAPSHOT_DELAY": "0",
                     "CAGE_CHOCOLATEY_FAILURE_INVENTORY_TIMEOUT": "5s",
                     "CAGE_CHOCOLATEY_FAILURE_INVENTORY_LIMIT": "1"},
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            evidence = json.loads(metadata.read_text())["tiers"]["failureOnly"]
            self.assertTrue(all(evidence["checks"].values()), evidence)
            logs = root / "bundle/logs/chocolatey-diagnostics"
            for name in ("choco-live-process-tree.log", "process-tree.log", "promoted-files.log", "prefix-files.log"):
                self.assertTrue((logs / name).is_file(), name)
            for name in ("promoted-files.log", "prefix-files.log"):
                self.assertIn("[truncated after 1 files]", (logs / name).read_text())

    def test_advisory_checks_do_not_determine_overall_status(self):
        verify = load_asset("verify-chocolatey.sh")
        self.assertIn('"status": "passed" if not failed else "failed"', verify)
        self.assertNotIn('"status": "passed" if all(checks.values()) else "failed"', verify)

    def test_package_policy_uses_command_confirmation_only(self):
        policy = load_asset("feature-policy.sh")
        package = load_asset("install-package.sh")
        self.assertNotIn("feature disable", policy)
        self.assertNotIn("feature enable", policy)
        self.assertNotIn("{{POWERSHELL_HOST_POLICY}}", policy)
        self.assertNotIn("{{ALLOW_GLOBAL_CONFIRMATION_POLICY}}", policy)
        self.assertIn("feature-list.log", policy)
        self.assertIn("^powershellHost\\|(disabled|false)", policy)
        self.assertIn("^allowGlobalConfirmation\\|(disabled|false)", policy)
        self.assertNotIn("disable-powershellHost.log", policy)
        self.assertIn("cage_chocolatey_collect_failure_diagnostics", policy)
        self.assertIn("allowGlobalConfirmation", policy)
        self.assertIn('"${choco_launcher[@]}" install', package)
        self.assertIn("{{PACKAGE_ARGS}} -y --use-system-powershell", package)
        self.assertIn("chocolatey-feature-policy.json", package)

    def test_package_evidence_helper_observes_exact_nuspec_versions(self):
        helper = ROOT / "core/chocolatey/assets/package-evidence.py"
        with tempfile.TemporaryDirectory() as temporary:
            lib = Path(temporary) / "lib"
            package_dir = lib / "7zip"
            package_dir.mkdir(parents=True)
            (package_dir / "7zip.nuspec").write_text(
                "<package><metadata><id>7zip</id><version>24.09</version></metadata></package>",
                encoding="utf-8",
            )
            (package_dir / "7zip.24.09.nupkg").write_bytes(b"exact package bytes")
            output = Path(temporary) / "evidence.json"
            result = subprocess.run(
                [sys.executable, str(helper), "--lib", str(lib), "--output", str(output),
                 "--requested", json.dumps(["7zip"]), "--install-rc", "0", "--settle-rc", "0",
                 "--source-url", "https://community.chocolatey.org/api/v2/"],
                check=False, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            evidence = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(evidence["schemaVersion"], "cage.chocolatey-package-evidence/v0")
        self.assertEqual(evidence["status"], "passed")
        package = evidence["requested"][0]
        self.assertEqual(package["id"], "7zip")
        self.assertTrue(package["observed"])
        self.assertEqual(package["version"], "24.09")
        self.assertEqual(package["nuspecPath"], "7zip/7zip.nuspec")
        self.assertEqual(package["nupkgPath"], "7zip/7zip.24.09.nupkg")
        self.assertRegex(package["nuspecSha256"], r"^[0-9a-f]{64}$")
        self.assertRegex(package["nupkgSha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(evidence["sourceUrl"], "https://community.chocolatey.org/api/v2/")
        self.assertEqual(evidence["checks"], {"requestedPackages": True})
        self.assertEqual(evidence["returnCodes"], {"install": 0, "settle": 0, "query": 0})

    def test_package_evidence_helper_rejects_ambiguous_nuspecs(self):
        helper = ROOT / "core/chocolatey/assets/package-evidence.py"
        with tempfile.TemporaryDirectory() as temporary:
            lib = Path(temporary) / "lib"
            package_dir = lib / "7zip"
            package_dir.mkdir(parents=True)
            for name, version in (("one.nuspec", "24.09"), ("two.nuspec", "25.01")):
                (package_dir / name).write_text(
                    f"<package><metadata><id>7zip</id><version>{version}</version></metadata></package>",
                    encoding="utf-8",
                )
            (package_dir / "7zip.24.09.nupkg").write_bytes(b"exact package bytes")
            output = Path(temporary) / "evidence.json"
            result = subprocess.run(
                [sys.executable, str(helper), "--lib", str(lib), "--output", str(output),
                 "--requested", json.dumps(["7zip"]), "--install-rc", "0", "--settle-rc", "0",
                 "--source-url", "https://community.chocolatey.org/api/v2/"],
                check=False, capture_output=True, text=True,
            )
            evidence = json.loads(output.read_text(encoding="utf-8"))

        self.assertEqual(result.returncode, 1)
        self.assertEqual(evidence["status"], "failed")
        self.assertEqual(evidence["requested"], [{"id": "7zip", "observed": False, "version": None}])


if __name__ == "__main__":
    unittest.main()
