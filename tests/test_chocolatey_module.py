"""Chocolatey prepared-runtime module tests."""
from __future__ import annotations

import io
from unittest.mock import patch

from artifact.bundle import create_bundle
from builder.executor import execute_inside_container

import os
import json
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path

from core.manifest import Manifest
from core.build_step import BuildStep
from builder.pipeline import generate_build_script

_RUNTIME = {
    "id": "foundation-test",
    "url": "https://example.invalid/foundation-prefix.tar.gz",
    "evidenceUrl": "https://example.invalid/runtime.json",
    "schemaVersion": "cage.foundation-profile/v1",
    "manifestUrl": "https://example.invalid/foundation-manifest.json",
    "manifestSha256": "c" * 64,
    "wineImage": "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64,
    "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
}


def _manifest(packages=None, *, include_runtime=True, provenance=None, **module_overrides):
    install = {"packages": packages if packages is not None else ["7zip"]}
    runtime_override = module_overrides.pop("runtimeArtifact", None)
    if runtime_override is not None:
        install["runtimeArtifact"] = runtime_override
    elif include_runtime:
        install["runtimeArtifact"] = dict(_RUNTIME)
    module = {"type": "chocolatey", "install": install}
    module.update(module_overrides)
    return Manifest.from_dict({
        "schemaVersion": "cage.app/v0",
        "name": "test",
        "version": "1.0.0",
        "runtime": {"provider": "wine", "version": "11.0"},
        "modules": [module],
        "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
        "provenance": provenance or {},
    })


def _all_commands(steps) -> str:
    return "\n".join("\n".join(step.commands) for step in steps)


def _commands_for(steps, description: str) -> str:
    matches = [step for step in steps if step.description == description]
    if len(matches) != 1:
        raise AssertionError(f"expected one step named {description!r}, found {len(matches)}")
    return "\n".join(matches[0].commands)


class ChocolateyModuleUnitTests(unittest.TestCase):
    def test_metadata_matches_bound_foundation_implementation(self):
        from core.chocolatey.assets.runtime_artifact import (
            MONO_CHOCOLATEY_FILES, OPEN_SHIM_PROVIDER, XDT_ASSEMBLY_FILES,
        )
        from core.modules.chocolatey import ChocolateyModule
        from foundations.runner_contracts import promoted_definitions

        target = next(row["target"] for row in promoted_definitions()
                      if row["target"]["family"] == "wine")
        key = "a" * 64
        mono = {**_RUNTIME, "id": f"cage-local-{key}", "wineImage": target["image"],
                "wineVersions": [f"wine-{target['wineVersion']}"],
                "url": "file:///opt/cage-foundation/foundation-prefix.tar.gz",
                "evidenceUrl": "file:///opt/cage-foundation/foundation-evidence.json",
                "manifestUrl": "file:///opt/cage-foundation/foundation-manifest.json",
                "runnerTarget": target, "runnerBindingSha256": "b" * 64,
                "sessionContract": target["sessionContract"], "constructionSha256": key,
                "shimProvider": OPEN_SHIM_PROVIDER,
                "chocolateyFiles": dict.fromkeys(MONO_CHOCOLATEY_FILES | XDT_ASSEMBLY_FILES, "c" * 64)}
        for profile, provider in ((mono, "cage.mono-chocolatey-scoop/v1"),
                                  (_RUNTIME, "cage.framework-foundation"), (None, None)):
            with self.subTest(provider=provider):
                module = ChocolateyModule(install={"packages": ["jq"], "runtimeArtifact": profile})
                foundation = module.foundation_steps()
                receipt = json.loads(shlex.split(foundation[0].commands[0])[-1])
                self.assertEqual(receipt["prefixFoundation"], provider)
                for step in [*foundation, *module.build()]:
                    self.assertEqual(step.metadata["runtimeProvider"], provider)

    def test_empty_modules_parse(self):
        manifest = Manifest.from_dict({
            "schemaVersion": "cage.app/v0",
            "name": "test",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "latest"},
            "modules": [],
            "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
        })
        self.assertEqual(manifest.modules, [])

    def test_chocolatey_preserves_package_intent_and_provenance(self):
        manifest = _manifest(
            ["7zip", "notepadplusplus"],
            provenance={"test": "value"},
        )
        self.assertEqual(manifest.modules[0].install["packages"], ["7zip", "notepadplusplus"])
        self.assertEqual(manifest.provenance, {"test": "value"})

    def test_chocolatey_rejects_case_insensitive_duplicate_packages(self):
        with self.assertRaisesRegex(Exception, "must not contain duplicates"):
            _manifest(["7zip", "7ZIP"])

    def test_chocolatey_claims_prepared_runtime_capabilities(self):
        capabilities = _manifest().modules[0].capabilities()
        self.assertEqual(capabilities, {
            "package-manager": "chocolatey",
            "prefix-foundation": "cage-foundation",
        })

    def test_chocolatey_rejects_obsolete_bootstrap_field(self):
        with self.assertRaisesRegex(Exception, "unknown module field.*bootstrap"):
            _manifest(bootstrap="legacy-profile")

    def test_chocolatey_rejects_ambiguous_legacy_source_field(self):
        with self.assertRaisesRegex(Exception, "unknown module field.*source"):
            _manifest(source="https://example.invalid/legacy-feed")

    def test_chocolatey_package_source_is_explicit_and_serialized(self):
        feed = "https://example.invalid/chocolatey-feed"
        module = _manifest(packageSource=feed).modules[0]

        self.assertEqual(module.to_dict()["packageSource"], feed)
        install = _commands_for(module.build(), "Install Chocolatey packages: 7zip")
        self.assertIn(feed, install)

    def test_package_evidence_reads_chocolateys_actual_lib_directory(self):
        install = _commands_for(
            _manifest(["7zip.install"]).modules[0].build(),
            "Install Chocolatey packages: 7zip.install",
        )

        self.assertIn('lib_dir="$(dirname "$choco_exe")/lib"', install)
        self.assertNotIn('lib_dir="$(dirname "$choco_exe")/../lib"', install)

    def test_chocolatey_rejects_unsafe_package_source_urls(self):
        for value in (
            "https://",
            "https://user:password@example.invalid/feed",
            "https://example.invalid/feed\nsecond-line",
            "https://example.invalid/$(touch-pwned)",
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(Exception, "packageSource"):
                    _manifest(packageSource=value)

    def test_chocolatey_rejects_malformed_https_hosts(self):
        for value in (
            "https://exa mple.invalid/feed",
            "https://example..invalid/feed",
            "https://-example.invalid/feed",
            "https://example.invalid./feed",
        ):
            with self.subTest(value=value):
                with self.assertRaisesRegex(Exception, "packageSource"):
                    _manifest(packageSource=value)

    def test_chocolatey_builds_one_prefix_seed_boundary(self):
        module = _manifest(["7zip", "notepadplusplus"]).modules[0]
        steps = module.foundation_steps() + module.build()
        descriptions = [step.description for step in steps]
        script = _all_commands(steps)
        self.assertEqual(descriptions, [
            "Record Chocolatey foundation profile",
            "Seed Chocolatey foundation",
            "Diagnose Chocolatey readiness",
            "Verify Chocolatey external-host policy",
            "Prove Chocolatey local package lifecycle",
            "Install Chocolatey packages: 7zip notepadplusplus",
        ])
        seed = next(step for step in steps if step.description == "Seed Chocolatey foundation")
        self.assertEqual(seed.kind, "prefix-seed")
        self.assertIn(_RUNTIME["url"], script)
        self.assertIn(_RUNTIME["evidenceUrl"], script)
        self.assertIn(_RUNTIME["manifestUrl"], script)
        self.assertIn(_RUNTIME["manifestSha256"], script)
        self.assertIn(_RUNTIME["wineImage"], script)
        self.assertIn("runtime_artifact.py", script)
        self.assertIn("cage.framework-foundation", script)
        self.assertNotIn("KB3AIK_EN.iso", script)
        self.assertNotIn("Win7AndW2K8R2-KB3191566-x64.zip", script)
        self.assertNotRegex(script, r"PowerShell-[0-9]+(?:\.[0-9]+)+-win-x64\.msi")
        self.assertNotIn("Install Synchro PowerShell layer", descriptions)
        self.assertNotIn("Install Windows PowerShell 5.1 backend", descriptions)

    def test_timed_seed_interface_is_sourced_after_foundation(self):
        from builder.pipeline import build_plan
        plan = build_plan(_manifest())
        seed_index = next(i for i, op in enumerate(plan) if op["kind"] == "prefix-seed")
        adopt_index = next(i for i, op in enumerate(plan) if op["kind"] == "prefix-adopt")
        self.assertLess(seed_index, adopt_index)
        self.assertEqual(plan[seed_index]["timeout"], 1800)
        self.assertIn('source "$foundation_interface_file"', "\n".join(plan[adopt_index]["commands"]))

    def test_runtime_artifact_is_strictly_verified(self):
        steps = _manifest().modules[0].foundation_steps()
        seed = _commands_for(steps, "Seed Chocolatey foundation")
        helper = (Path(__file__).resolve().parents[1] / "core/chocolatey/assets/runtime_artifact.py").read_text(encoding="utf-8")
        self.assertIn("cage_fetch_verified", seed)
        self.assertIn("sha256sum", seed)
        self.assertIn("foundation evidence status is not passed", helper)
        self.assertIn("cage.detached-foundation-manifest/v1", helper)
        self.assertIn("foundation manifest identity mismatch", helper)
        self.assertIn("foundation archive does not match manifest", helper)
        self.assertIn("foundation evidence does not match manifest", helper)
        self.assertIn("requiredProofs", helper)
        self.assertIn("interfaces", helper)
        self.assertNotIn('REQUIRED_CHECKS = {', helper)
        self.assertIn("unexpected foundation provider", helper)
        self.assertIn("does not declare compatibility", helper)
        self.assertIn(".cage-prefix-seeded", seed)

    def test_unbound_foundation_has_a_nonexecuting_seed_placeholder(self):
        steps = _manifest(include_runtime=False).modules[0].foundation_steps()
        seed = next(step for step in steps if step.kind == "prefix-seed")
        script = "\n".join(seed.commands)
        self.assertEqual(seed.description, "Require a bound Chocolatey foundation")
        self.assertIn("no Chocolatey foundation is bound", script)
        self.assertIn("exit 65", script)
        self.assertFalse(seed.metadata["runtimeAvailable"])

    def test_runtime_artifact_rejects_incomplete_hash(self):
        manifest = _manifest()
        manifest.modules[0].install["runtimeArtifact"]["manifestSha256"] = "abc"
        with self.assertRaises(Exception) as ctx:
            manifest.modules[0].build()
        self.assertIn("complete lowercase sha256", str(ctx.exception))

    def test_runtime_artifact_requires_digest_pinned_wine_image(self):
        manifest = _manifest()
        manifest.modules[0].install["runtimeArtifact"]["wineImage"] = "ghcr.io/pelagians/cage-wine:11.0"
        with self.assertRaises(Exception) as ctx:
            manifest.modules[0].build()
        self.assertIn("digest-pinned", str(ctx.exception))

    def test_runtime_artifact_rejects_unsafe_profile_fields_during_manifest_parse(self):
        cases = (
            ("id", "../../escape"),
            ("id", "runtime$(touch /tmp/pwned)"),
            ("url", "https://example.invalid/$(touch /tmp/pwned)"),
            ("evidenceUrl", "file:///tmp/evidence\nsecond-line"),
            ("manifestUrl", "/tmp/manifest;touch-pwned"),
            ("wineVersions", ["wine-11.0$(touch /tmp/pwned)"]),
        )
        for field, value in cases:
            runtime = dict(_RUNTIME)
            runtime[field] = value
            with self.subTest(field=field, value=value):
                with self.assertRaises(Exception):
                    _manifest(runtimeArtifact=runtime)

    def test_rendered_seed_embeds_encoded_profile_not_raw_urls(self):
        steps = _manifest().modules[0].foundation_steps()
        seed = _commands_for(steps, "Seed Chocolatey foundation")
        self.assertIn("CAGE_FOUNDATION_PROFILE_BASE64", seed)
        self.assertIn("CAGE_FOUNDATION_HELPER_BASE64", seed)
        self.assertNotIn(_RUNTIME["url"], seed)
        self.assertNotIn(_RUNTIME["manifestUrl"], seed)

    def test_unbound_recipe_does_not_select_or_serialize_a_foundation(self):
        from runtime.providers import required_foundation_image

        manifest = _manifest(include_runtime=False)
        self.assertIsNone(required_foundation_image(manifest))
        self.assertNotIn("runtimeArtifact", manifest.to_dict()["modules"][0]["install"])

    def test_multiple_chocolatey_modules_seed_once_and_install_in_order(self):
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "duplicate-foundation",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [
                {"type": "chocolatey", "install": {"packages": ["7zip"], "runtimeArtifact": dict(_RUNTIME)}},
                {"type": "chocolatey", "install": {"packages": ["git"], "runtimeArtifact": dict(_RUNTIME)}},
            ],
        }
        from builder.pipeline import build_plan
        plan = build_plan(Manifest.from_dict(data))
        self.assertEqual(sum(op["kind"] == "prefix-seed" for op in plan), 1)
        self.assertEqual([op["moduleIndex"] for op in plan if op["kind"] == "wine-run" and op.get("moduleType") == "chocolatey"], [1, 2])

    def test_package_install_uses_canonical_choco_and_disabled_internal_host(self):
        steps = _manifest(["7zip", "notepadplusplus"]).modules[0].build()
        package = _commands_for(steps, "Install Chocolatey packages: 7zip notepadplusplus")
        policy = _commands_for(_manifest(["7zip", "notepadplusplus"]).modules[0].foundation_steps(), "Verify Chocolatey external-host policy")
        self.assertIn("CAGE_CHOCOLATEY_PREFIX_PATH", package)
        self.assertIn("CAGE_CHOCOLATEY_WINDOWS_PATH", package)
        self.assertIn("community.chocolatey.org/api/v2", package)
        self.assertIn("--source-url", package)
        self.assertNotIn("ProgramData/tools/chocolateyInstall/choco.exe", package)
        self.assertIn("CAGE_CHOCOLATEY_PACKAGE_LAUNCHER", package)
        self.assertIn('"${choco_launcher[@]}" install', package)
        self.assertIn("7zip notepadplusplus -y --use-system-powershell", package)
        self.assertIn("policy_status", package)
        self.assertNotIn("feature disable", policy)
        self.assertIn("powershellHost\\|(disabled|false)", policy)

    def test_chocolatey_diagnostic_precedes_package_install(self):
        steps = _manifest(["7zip"]).modules[0].build()
        diagnostic = _commands_for(_manifest(["7zip"]).modules[0].foundation_steps(), "Diagnose Chocolatey readiness")
        package = _commands_for(steps, "Install Chocolatey packages: 7zip")
        self.assertIn("metadata/chocolatey-diagnostic.json", diagnostic)
        self.assertIn("canonicalChocoExists", diagnostic)
        self.assertIn("chocoVersion", diagnostic)
        self.assertIn("sourceList", diagnostic)
        self.assertIn("cage_chocolatey_collect_failure_diagnostics", diagnostic)
        self.assertIn("choco_diag_status", package)

    def test_package_install_embeds_requested_package_evidence_helper(self):
        steps = _manifest(["7zip", "notepadplusplus"]).modules[0].build()
        package_step = next(step for step in steps if step.description == "Install Chocolatey packages: 7zip notepadplusplus")
        package = "\\n".join(package_step.commands)
        self.assertIn("IyEvdXNyL2Jpbi9lbnYgcHl0aG9uMwo", package)
        self.assertIn("chocolatey-package-evidence.json", package)
        self.assertIn('install_rc="$?"', package)
        self.assertIn("settle_rc", package)
        self.assertIn("query_rc", package)
        self.assertFalse(package.rstrip().endswith('exit "$query_rc"'))
        self.assertIn('if [ "$query_rc" -ne 0 ]; then', package)
        self.assertIn("Chocolatey package install and evidence completed", package)

    def test_successful_package_install_does_not_exit_before_bundle_export(self):
        script = generate_build_script(_manifest(["7zip"]))
        completion = 'echo "[cage] Chocolatey package install and evidence completed"'
        export = 'echo "[cage] Exporting bundle"'

        self.assertIn(completion, script)
        self.assertIn(export, script)
        self.assertLess(script.index(completion), script.index(export))
        package_section = script[script.index('# Install Chocolatey packages: 7zip'):script.index(export)]
        self.assertFalse(package_section.rstrip().endswith('exit "$query_rc"'))

    def test_package_free_install_does_not_embed_package_evidence(self):
        steps = _manifest([]).modules[0].build()
        script = _all_commands(steps)
        self.assertNotIn("chocolatey-package-evidence.json", script)

    def test_runtime_artifact_requires_producer_declared_environment(self):
        runtime = dict(_RUNTIME)
        runtime.pop("environment")
        with self.assertRaisesRegex(Exception, "runtimeArtifact.environment"):
            _manifest([], runtimeArtifact=runtime)

    def test_historical_profile_rejects_non_wine_11(self):
        runtime = dict(_RUNTIME)
        runtime["wineVersions"] = ["wine-9.0"]
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "wrong-wine",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "9.0"},
            "modules": [{"type": "chocolatey", "install": {
                "packages": [], "runtimeArtifact": runtime,
            }}],
        }
        with self.assertRaisesRegex(Exception, "detached Chocolatey foundation requires exactly one Wine 11"):
            Manifest.from_dict(data)

    def test_multiple_chocolatey_modules_require_one_identical_foundation_artifact(self):
        first = dict(_RUNTIME)
        second = {**_RUNTIME, "id": "foundation-other", "manifestSha256": "e" * 64}
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "conflicting-foundation",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [
                {"type": "chocolatey", "install": {"packages": ["7zip"], "runtimeArtifact": first}},
                {"type": "chocolatey", "install": {"packages": ["git"], "runtimeArtifact": second}},
            ],
        }
        with self.assertRaisesRegex(Exception, "conflicting foundations"):
            Manifest.from_dict(data)

    def test_chocolatey_rejects_option_like_package_names(self):
        for package in ("-s", "--source"):
            with self.subTest(package=package), self.assertRaisesRegex(Exception, "must begin with"):
                _manifest([package])

    def test_chocolatey_assets_inherit_producer_dll_policy(self):
        assets = Path(__file__).resolve().parents[1] / "core/chocolatey/assets"
        for name in ("verify-chocolatey.sh", "feature-policy.sh", "smoke-lifecycle.sh", "install-package.sh"):
            with self.subTest(name=name):
                self.assertNotIn("unset WINEDLLOVERRIDES", (assets / name).read_text(encoding="utf-8"))

    def test_chocolatey_commands_use_windows_working_directory_without_desktop_preloads(self):
        assets = Path(__file__).resolve().parents[1] / "core/chocolatey/assets"
        for name in ("verify-chocolatey.sh", "feature-policy.sh", "smoke-lifecycle.sh", "install-package.sh"):
            with self.subTest(name=name):
                source = (assets / name).read_text(encoding="utf-8")
                self.assertIn('choco_working_directory="$wine_prefix/drive_c"', source)
                self.assertIn('cd "$choco_working_directory"', source)
                self.assertIn("unset LD_PRELOAD", source)

    def test_chocolatey_rejects_shell_like_package_names(self):
        with self.assertRaises(Exception) as ctx:
            _manifest(["7zip; rm -rf /"])
        self.assertIn("must begin with a letter or number", str(ctx.exception))

    def test_chocolatey_rejects_non_string_package_names(self):
        with self.assertRaises(Exception) as ctx:
            _manifest(["7zip", 42])
        self.assertIn("install.packages", str(ctx.exception))

    def test_chocolatey_accepts_custom_package_source_url(self):
        manifest = _manifest(packageSource="https://custom.choco.source/")
        script = _all_commands(manifest.modules[0].build())
        self.assertIn(" -s 'https://custom.choco.source/'", script)

    def test_standalone_powershell_compatibility_is_not_a_cage_module(self):
        manifest_data = {
            "schemaVersion": "cage.app/v0",
            "name": "test",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "powershell-wrapper", "version": "7"}],
            "launch": {"entrypoint": "C:/App.exe"},
        }
        with self.assertRaises(Exception) as ctx:
            Manifest.from_dict(manifest_data)
        self.assertIn("unknown module type", str(ctx.exception))

    def test_direct_script_module_still_accepts_arbitrary_commands(self):
        manifest = Manifest.from_dict({
            "schemaVersion": "cage.app/v0",
            "name": "test",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "latest"},
            "modules": [{"type": "script", "run": "choco install 7zip; rm -rf /", "outputs": ["/etc/vendor"]}],
            "launch": {"entrypoint": "C:/Program Files/App/App.exe"},
        })
        self.assertEqual(len(manifest.modules), 1)
        self.assertTrue(manifest.modules[0].build()[0].unsafe)



def _foundation_runtime():
    return {
        "id": "foundation-test",
        "url": "https://example.invalid/foundation-prefix.tar.gz",
        "evidenceUrl": "https://example.invalid/runtime.json",
        "schemaVersion": "cage.foundation-profile/v1",
        "manifestUrl": "https://example.invalid/foundation-manifest.json",
        "manifestSha256": "a" * 64,
        "wineImage": "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64,
        "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
        "sessionContract": "cage.selkies-wayland/v1",
    }


class FoundationBoundaryTests(unittest.TestCase):
    def test_foundation_runtime_rejects_cage_compatibility_mutation(self):
        manifest_data = {
            "schemaVersion": "cage.app/v0", "name": "foundation-app", "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "compatibility": {"windowsVersion": "win7"},
            "modules": [{
                "type": "chocolatey",
                "install": {"packages": [], "runtimeArtifact": _foundation_runtime()},
            }],
        }
        with self.assertRaisesRegex(Exception, "cannot declare Cage compatibility policy"):
            Manifest.from_dict(manifest_data)

    def test_foundation_runtime_rejects_compatibility_mutating_modules(self):
        for module in (
            {"type": "winetricks", "verbs": ["corefonts"]},
            {"type": "script", "run": "winecfg -v win7", "outputs": ["/etc/vendor"]},
        ):
            manifest_data = {
                "schemaVersion": "cage.app/v0", "name": "foundation-app", "version": "1.0.0",
                "runtime": {"provider": "wine", "version": "11.0"},
                "modules": [
                    {"type": "chocolatey", "install": {
                        "packages": [], "runtimeArtifact": _foundation_runtime(),
                    }},
                    module,
                ],
            }
            with self.subTest(module=module["type"]), self.assertRaisesRegex(
                Exception, "cannot combine with compatibility-mutating module"
            ):
                Manifest.from_dict(manifest_data)

    def test_foundation_runtime_rejects_mutable_or_mismatched_container_image(self):
        pinned_image = "ghcr.io/pelagians/cage-wine@sha256:" + "d" * 64
        manifest_data = {
            "schemaVersion": "cage.app/v0", "name": "foundation-app", "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{
                "type": "chocolatey",
                "install": {
                    "packages": [],
                    "runtimeArtifact": {
                        "id": "foundation-test",
                        "url": "https://example.invalid/foundation-prefix.tar.gz",
                        "evidenceUrl": "https://example.invalid/runtime.json",
                        "schemaVersion": "cage.foundation-profile/v1",
                        "manifestUrl": "https://example.invalid/foundation-manifest.json",
                        "manifestSha256": "a" * 64,
                        "wineImage": pinned_image,
                        "wineVersions": ["wine-11.0"], "environment": {"WINEDLLOVERRIDES": ""},
                        "sessionContract": "cage.selkies-wayland/v1",
                    },
                },
            }],
        }
        manifest = Manifest.from_dict(manifest_data)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle = create_bundle(manifest, tmp / "dist", dry_run=False)
            with self.assertRaisesRegex(RuntimeError, "does not match foundation image"):
                execute_inside_container(
                    manifest,
                    bundle,
                    engine="podman",
                    image_ref="ghcr.io/pelagians/cage-wine:11.0",
                    workspace=tmp,
                )

    def test_foundation_build_container_receives_producer_declared_environment(self):
        manifest_data = {
            "schemaVersion": "cage.app/v0", "name": "foundation-app", "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{
                "type": "chocolatey",
                "install": {"packages": [], "runtimeArtifact": _foundation_runtime()},
            }],
        }
        manifest = Manifest.from_dict(manifest_data)
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle = create_bundle(manifest, tmp / "dist", dry_run=False)

            class Completed:
                returncode = 1
                stdout = ""
                stderr = "expected test failure"

            with patch("builder.executor._run_container_command", return_value=Completed()) as run, \
                 patch("sys.stderr", io.StringIO()):
                execute_inside_container(manifest, bundle, engine="podman", workspace=tmp)

        argv = run.call_args.args[0]
        self.assertIn("WINEDLLOVERRIDES=", argv)

if __name__ == "__main__":
    unittest.main()
