"""Tests for Cage installability and console entrypoints."""
from __future__ import annotations

from email import message_from_bytes
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class InstallPackagingTests(unittest.TestCase):

    def test_pyproject_defines_cage_console_script(self):
        data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(data["project"]["name"], "cage")
        self.assertEqual(data["project"]["scripts"]["cage"], "cage.cli:main")
        includes = set(data["tool"]["setuptools"]["packages"]["find"]["include"])
        for package in ["cage*", "core*", "runtime*", "artifact*", "builder*", "container*"]:
            self.assertIn(package, includes)
        self.assertIn("catalog.json", data["tool"]["setuptools"]["package-data"]["runtime"])
        self.assertNotIn("License :: OSI Approved :: MIT License", data["project"].get("classifiers", []))

    def test_package_cli_module_is_importable(self):
        from cage.cli import build_parser, main

        parser = build_parser()
        self.assertEqual(parser.prog, "cage")
        self.assertTrue(callable(main))

    def test_python_module_entrypoint_prints_help(self):
        proc = subprocess.run(
            [sys.executable, "-m", "cage", "--help"],
            cwd=ROOT,
            text=True,
            capture_output=True,
            timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("usage: cage", proc.stdout)
        self.assertIn("bundle", proc.stdout)


class DistributionTests(unittest.TestCase):
    """Build a single clean sdist and test the wheel a consumer can build from it."""

    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.work = Path(temporary.name)
        source = cls.work / "source"
        shutil.copytree(ROOT, source, ignore=shutil.ignore_patterns(
            ".git", ".venv", ".cage", ".cage-module-cache", "sources", "__pycache__",
            "build", "dist", "*.egg-info",
        ))
        subprocess.run(
            [sys.executable, "-I", "-c", "from setuptools.build_meta import build_sdist; build_sdist('dist')"],
            cwd=source, check=True, timeout=120,
        )
        cls.sdist, = (source / "dist").glob("cage-*.tar.gz")
        subprocess.run(
            [sys.executable, "-I", "-m", "pip", "wheel", "--no-index", "--no-build-isolation",
             "--no-deps", "--no-cache-dir", str(cls.sdist)],
            cwd=cls.work, check=True, timeout=120,
        )
        cls.wheel, = cls.work.glob("cage-*.whl")

    def test_source_and_wheel_contents(self):
        with tarfile.open(self.sdist) as archive:
            source = {name.partition("/")[2] for name in archive.getnames()}
        with zipfile.ZipFile(self.wheel) as archive:
            wheel = set(archive.namelist())
        required = {"artifact/shared_flatpak.py", "artifact/shared_runtime.py", "builder/desktop_construction.py",
                    "runtime/shared_flatpak/__init__.py", "runtime/shared_flatpak/launch.py",
                    "runtime/vendor/fex-2610-cage1/source.json",
                    "runtime/vendor/wine-opengl/source.json", "runtime/patches/wine-wow64-explicit-flush.patch",
                    "core/chocolatey/assets/cage-chocolatey-smoke.0.1.0.nupkg"}
        required.update(path.relative_to(ROOT).as_posix() for path in (ROOT / "runtime/legacy").glob("*.json"))
        for names in (source, wheel):
            self.assertFalse(required - names)
            self.assertNotIn("core/chocolatey/assets.py", names)
            self.assertNotIn("runtime/vendor/fex-2610-cage1/libarm64ecfex.dll.xz", names)
            self.assertNotIn("scripts/qualify_specialist.py", names)
            self.assertNotIn("scripts/test-shared-flatpak.py", names)
        self.assertIn("scripts/rebuild-fex-shutdown.py", source)
        for path in ("scripts/rebuild-wine-opengl.py", "tests/probes/wine_opengl_flush.c", "docs/arm64-opengl.md"):
            self.assertIn(path, source)
        self.assertIn("tests/fixtures/chocolatey-feed/build_smoke_package.py", source)

    def test_wheel_contains_complete_selkies_overlay(self):
        with zipfile.ZipFile(self.wheel) as archive:
            for path in (ROOT / "container/selkies/root").rglob("*"):
                if path.is_file():
                    name = path.relative_to(ROOT).as_posix()
                    self.assertIn(name, archive.namelist())
                    self.assertEqual(archive.read(name), path.read_bytes())

    def test_wheel_includes_source_release_notices(self):
        with zipfile.ZipFile(self.wheel) as archive:
            names = archive.namelist()
            info = next(name for name in names if name.endswith(".dist-info/METADATA"))
            metadata = message_from_bytes(archive.read(info))
            self.assertEqual(metadata["License-Expression"], "GPL-3.0-only")
            self.assertIn("Development Status :: 4 - Beta", metadata.get_all("Classifier"))
            licenses = metadata.get_all("License-File")
            self.assertIn("COPYING", licenses)
            self.assertIn("THIRD_PARTY_ACKNOWLEDGEMENTS.md", licenses)
            self.assertIn("docs/licensing/mono-source-notices/Scoop-Shim-LICENSE.txt", licenses)
            self.assertNotIn("LICENSES/HISTORICAL-MIT.md", licenses)
            self.assertTrue(all(info.rsplit("/", 1)[0] + "/licenses/" + name in names for name in licenses))

    def test_installed_wheel_outside_checkout(self):
        subprocess.run(
            [sys.executable, "-I", "-m", "pip", "install", "--no-index", "--no-deps",
             "--target", "installed", str(self.wheel)],
            cwd=self.work, check=True, timeout=120,
        )
        code = """
from pathlib import Path
import runpy
import sys
root = Path("installed").resolve()
sys.path.insert(0, str(root))
from artifact import shared_flatpak, shared_runtime
from builder import desktop_construction
from cage import cli
from runtime.shared_flatpak import launch
for module in (shared_flatpak, shared_runtime, desktop_construction, cli, launch):
    assert Path(module.__file__).resolve().is_relative_to(root), module.__file__
shared_flatpak._stage_launcher(Path("staged"))
shared_flatpak._stage_launcher(Path("mono"), mono=True)
assert not list(Path("staged").rglob("*.nupkg"))
assert [p.name for p in Path("mono").rglob("*.nupkg")] == ["cage-chocolatey-smoke.0.1.0.nupkg"]
runpy.run_module("cage", run_name="__main__")
"""
        result = subprocess.run([sys.executable, "-I", "-c", code, "--help"],
                                cwd=self.work, text=True, capture_output=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("usage: cage", result.stdout)
        staged = self.work / "staged"
        self.assertTrue((staged / "bin/cage-desktop-launch").stat().st_mode & 0o111)
        self.assertEqual((staged / "share/licenses/cage/COPYING").read_bytes(), (ROOT / "COPYING").read_bytes())
        # Match the sandbox entrypoint. No site packages or checkout imports.
        for folder in (staged, self.work / "mono"):
            for producer in ("container", "cage", "foundations"):
                self.assertFalse((folder / "libexec/cage" / producer).exists())
            subprocess.run(
                [sys.executable, "-I", "-S", "-c", "import sys; sys.path.insert(0, 'libexec/cage'); "
                 "from runtime.shared_flatpak.launch import main; assert callable(main); "
                 "from runtime.shared_flatpak.chocolatey import child; "
                 "from builder.executor import _write_host_chocolatey_package_evidence"],
                cwd=folder, check=True, timeout=30,
            )
        with (self.work / "installed/runtime/shared_flatpak/launch.py").open("ab") as launcher:
            launcher.write(b"\n# changed after installation\n")
        check = """
import sys
from pathlib import Path
from unittest import TestCase
sys.path.insert(0, str(Path("installed").resolve()))
from artifact import shared_flatpak
from runtime.desktop_launch import DesktopError
with TestCase().assertRaisesRegex(DesktopError, "wheel has been modified"):
    shared_flatpak._stage_launcher(Path("modified"))
"""
        subprocess.run([sys.executable, "-I", "-c", check], cwd=self.work, check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
