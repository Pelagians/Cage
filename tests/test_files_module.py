"""Tests for files module build() method."""
import unittest
import hashlib
import shutil
import os
import subprocess
import tempfile
from unittest.mock import patch
from pathlib import Path

from core.manifest import Manifest, ManifestError, load_manifest
from core.sources import verify_manifest_sources
from core.modules import parse_module, FilesModule, ModuleError
from builder.pipeline import generate_build_script


class FilesModuleUnitTests(unittest.TestCase):
    """Unit tests for files module parsing and build()."""

    def test_parse_files_module(self):
        """Test parsing a files module definition."""
        module = parse_module({
            "type": "files",
            "mappings": [
                {"source": "./config", "target": "C:/app/config"},
                {"source": "./data", "target": "C:/app/data", "mode": "merge"},
            ]
        }, 0)
        
        self.assertIsInstance(module, FilesModule)
        self.assertEqual(module.type, "files")
        self.assertEqual(len(module.mappings), 2)
        self.assertEqual(module.mappings[0]["source"], "./config")
        self.assertEqual(module.mappings[0]["target"], "C:/app/config")
        self.assertEqual(module.mappings[1]["mode"], "merge")

    def test_parse_module_rejects_non_object_module(self):
        with self.assertRaises(ModuleError) as ctx:
            parse_module("files", 0)

        self.assertIn("modules[0] must be an object", str(ctx.exception))

    def test_parse_install_rejects_unknown_config_field(self):
        with self.assertRaises(ModuleError) as ctx:
            parse_module({
                "type": "install",
                "source": "setup.exe",
                "config": "unsupported.xml",
            }, 0)

        self.assertIn("modules[0].config", str(ctx.exception))

    def test_parse_files_mapping_rejects_unknown_field(self):
        with self.assertRaises(ModuleError) as ctx:
            parse_module({
                "type": "files",
                "mappings": [
                    {"source": "./config", "target": "C:/app/config", "owner": "ignored"},
                ],
            }, 0)

        self.assertIn("modules[0].mappings[0].owner", str(ctx.exception))

    def test_parse_files_mapping_rejects_invalid_mode(self):
        with self.assertRaises(ModuleError) as ctx:
            parse_module({
                "type": "files",
                "mappings": [
                    {"source": "./config", "target": "C:/app/config", "mode": "link"},
                ],
            }, 0)

        self.assertIn("modules[0].mappings[0].mode", str(ctx.exception))

    def test_files_module_requires_mappings(self):
        """Test that files module requires mappings field."""
        module = FilesModule(type="files", mappings=None)
        with self.assertRaises(ModuleError) as ctx:
            module.build()
        self.assertIn("mappings", str(ctx.exception))

    def test_files_module_mapping_requires_source(self):
        """Test that each mapping requires source field."""
        module = FilesModule(
            type="files",
            mappings=[{"target": "C:/app/config"}]
        )
        with self.assertRaises(ModuleError) as ctx:
            module.build()
        self.assertIn("source", str(ctx.exception))

    def test_files_module_mapping_requires_target(self):
        """Test that each mapping requires target field."""
        module = FilesModule(
            type="files",
            mappings=[{"source": "./config"}]
        )
        with self.assertRaises(ModuleError) as ctx:
            module.build()
        self.assertIn("target", str(ctx.exception))

    def test_files_module_build_generates_commands(self):
        """Test that files module generates copy commands."""
        module = FilesModule(
            type="files",
            mappings=[
                {"source": "./config", "target": "C:/app/config"},
                {"source": "./data", "target": "C:/app/data", "mode": "merge"},
            ]
        )
        steps = module.build()
        
        self.assertGreater(len(steps), 0)
        # Check that build steps contain copy commands
        all_commands = " ".join(" ".join(step.commands) for step in steps)
        self.assertIn("config", all_commands)
        self.assertIn("data", all_commands)

    def test_copy_replaces_target_and_merge_preserves_other_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source ' quoted"
            source.mkdir()
            (source / "new.txt").write_text("new")
            prefix = root / "prefix"
            copy_target = prefix / "drive_c/App Copy"
            merge_target = prefix / "drive_c/App Merge"
            for target in (copy_target, merge_target):
                target.mkdir(parents=True)
                (target / "old.txt").write_text("old")
            (merge_target / "NEW.TXT").write_text("old version")
            module = FilesModule(mappings=[
                {"source": "./source ' quoted", "target": "C:/app copy", "mode": "copy"},
                {"source": "./source ' quoted", "target": "C:\\app merge", "mode": "merge"},
            ])
            with patch("core.sources.container_source_path", side_effect=lambda source: str(root / source)):
                script = "set -e\n" + "\n".join(module.build()[0].commands)
            subprocess.run(["bash", "-c", script], env=_build_env(root, prefix), check=True)
            self.assertFalse((copy_target / "old.txt").exists())
            self.assertTrue((copy_target / "new.txt").exists())
            self.assertTrue((merge_target / "old.txt").exists())
            self.assertEqual((merge_target / "NEW.TXT").read_text(), "new")
            self.assertFalse((merge_target / "new.txt").exists())

    def test_mapping_hash_is_verified_and_bad_hash_blocks_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.txt"
            source.write_text("input")
            digest = hashlib.sha256(source.read_bytes()).hexdigest()
            data = {"schemaVersion": "cage.app/v0", "name": "files", "version": "1",
                    "runtime": {"provider": "wine", "version": "latest"},
                    "modules": [{"type": "files", "mappings": [
                        {"source": "input.txt", "target": "C:/App/input.txt", "sha256": digest}]}]}
            manifest = Manifest.from_dict(data)
            integrity = verify_manifest_sources(manifest, workspace=root)
            self.assertTrue(integrity["valid"])
            self.assertEqual(integrity["summary"]["verified"], 1)
            source.write_text("changed")
            self.assertFalse(verify_manifest_sources(manifest, workspace=root)["valid"])
            with patch("core.sources.container_source_path", return_value=str(source)):
                script = "set -e\n" + "\n".join(manifest.modules[0].build()[0].commands)
            (root / "prefix/drive_c").mkdir(parents=True)
            result = subprocess.run(["bash", "-c", script], env=_build_env(root, root / "prefix"))
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / "prefix/drive_c/App/input.txt").exists())

    def test_windows_target_rejects_prefix_traversal(self):
        module = FilesModule(mappings=[{"source": "file", "target": "C:/../outside"}])
        with self.assertRaisesRegex(ModuleError, "unsafe path"):
            module.build()


class FilesModuleManifestTests(unittest.TestCase):
    """Integration tests for files module in full manifest."""

    def test_files_module_in_manifest(self):
        """Test that files module works in a full manifest."""
        data = {
            "schemaVersion": "cage.app/v0",
            "name": "files-test",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "latest"},
            "modules": [
                {
                    "type": "files",
                    "mappings": [
                        {"source": "./config", "target": "C:/app/config"},
                    ]
                }
            ]
        }
        manifest = Manifest.from_dict(data)
        self.assertEqual(len(manifest.modules), 1)
        self.assertEqual(manifest.modules[0].type, "files")
        
        # Test build() method
        steps = manifest.modules[0].build()
        self.assertGreater(len(steps), 0)

    def test_inline_files_use_exact_bytes_and_build_metadata(self):
        from builder.pipeline import build_plan

        content = '<config name="Résumé $(exit 99)">\n</config>\n'
        mapping = {"target": r"C:\SETUP\config.xml", "content": content}
        data = {"schemaVersion": "cage.app/v0", "name": "inline", "version": "1",
                "runtime": {"provider": "wine", "version": "11.0"},
                "modules": [{"type": "files", "mappings": [mapping]}]}
        manifest = Manifest.from_dict(data)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prefix = root / "prefix"
            (prefix / "drive_c/Setup").mkdir(parents=True)
            self.assertTrue(verify_manifest_sources(manifest, workspace=root)["valid"])
            plan = next(step for step in build_plan(manifest) if step.get("moduleType") == "files")
            self.assertEqual(plan["inputs"], [])
            self.assertEqual(plan["metadata"]["generatedFiles"][0]["sha256"], hashlib.sha256(content.encode()).hexdigest())
            subprocess.run(["bash", "-eu", "-c", "\n".join(plan["commands"])],
                           env=_build_env(root, prefix), check=True)
            self.assertEqual((prefix / "drive_c/Setup/config.xml").read_bytes(), content.encode())
        for extra in ({"source": "file.xml"}, {"mode": "merge"}, {"content": "x" * (64 * 1024 + 1)}):
            with self.assertRaises(ModuleError):
                parse_module({"type": "files", "mappings": [mapping | extra]})

    def test_build_script_leaves_dll_policy_for_launch(self):
        manifest = Manifest.from_dict({
            "schemaVersion": "cage.app/v0",
            "name": "compat-demo",
            "version": "1.0.0",
            "runtime": {"provider": "wine", "version": "9.0"},
            "modules": [],
            "compatibility": {
                "windowsVersion": "win10",
                "dllPolicy": {"mscoree": "disabled", "d3d11": "native,builtin"},
            },
            "launch": {"entrypoint": "C:/app/demo.exe"},
        })

        script = generate_build_script(manifest)

        self.assertIn("unset WINEDLLOVERRIDES", script)
        self.assertNotIn("export WINEDLLOVERRIDES=", script)
        self.assertIn("winecfg -v 'win10'", script)



class FilesExclusionTests(unittest.TestCase):
    def test_exclusion_removes_only_literal_child_after_copy(self):
        import os
        import subprocess
        import tempfile
        from pathlib import Path
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source = root / 'source'
            (source / 'updater').mkdir(parents=True)
            (source / 'updater/GUP.exe').write_bytes(b'updater')
            (source / 'App.exe').write_bytes(b'application')
            module = parse_module({'type': 'files', 'mappings': [
                {'source': 'sources/test/media', 'target': 'C:/App', 'mode': 'merge', 'exclude': ['updater']}]})
            with patch('core.sources.container_source_path', return_value=str(source)):
                step = module.build()[0]
            prefix = root / 'prefix'
            (prefix / "drive_c").mkdir(parents=True)
            subprocess.run(['bash', '-eu', '-c', '\n'.join(step.commands)], env=_build_env(root, prefix), check=True)
            self.assertTrue((prefix / 'drive_c/App/App.exe').is_file())
            self.assertFalse((prefix / 'drive_c/App/updater').exists())
            self.assertTrue((source / 'updater/GUP.exe').is_file())

    def test_exclusions_reject_paths_globs_are_literal(self):
        for excluded in ('../outside', '/absolute', '.', '..', 'path/to/file', 'path\\file', ''):
            with self.subTest(excluded=excluded), self.assertRaises(ModuleError):
                parse_module({'type': 'files', 'mappings': [
                    {'source': 'input', 'target': 'C:/App', 'exclude': [excluded]}]})
        module = parse_module({'type': 'files', 'mappings': [
            {'source': 'input', 'target': 'C:/App', 'exclude': ['*.exe']}]})
        self.assertIn("'--exclude=*.exe'", '\n'.join(module.build()[0].commands))


def _build_env(root, prefix):
    from core import windows_paths

    (root / "build").mkdir()
    shutil.copyfile(windows_paths.__file__, root / "build/windows_paths.py")
    return {**os.environ, "WINEPREFIX": str(prefix), "CAGE_BUNDLE_MOUNT": str(root)}


if __name__ == "__main__":
    unittest.main()
