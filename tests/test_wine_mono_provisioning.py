"""Filesystem-only tests; no Wine, MSI, container, or network execution."""

import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
MODULE = ROOT / "container/runtimes/wine/mono/provision.py"
spec = importlib.util.spec_from_file_location("cage_mono_provision", MODULE)
mono = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mono)


def pe(machine):
    value = bytearray(128)
    value[:2] = b"MZ"
    struct.pack_into("<I", value, 60, 64)
    value[64:68] = b"PE\0\0"
    struct.pack_into("<H", value, 68, machine)
    return bytes(value)


class WineMonoProvisioningTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mono-unit-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.lock = mono.read_lock()
        self.contents = {
            "bin/libmono-2.0-x86.dll": pe(0x14C),
            "bin/libmono-2.0-x86_64.dll": pe(0x8664),
            "lib/mono/4.5/mscorlib.dll": b"synthetic managed metadata",
            "support/winemono-support.msi": b"synthetic support database",
            "LICENSE": b"synthetic license",
        }

    def archive(self, extra=(), contents=None):
        entries = []
        contents = self.contents if contents is None else contents
        for name, data in contents.items():
            info = tarfile.TarInfo(self.lock["topLevelDirectory"] + "/" + name)
            info.size = len(data)
            info.mode = 0o6777  # normalized; no set-ID/group/world write copied
            entries.append((info, data))
        entries.extend(extra)
        path = self.root / "payload.tar.xz"
        with tarfile.open(path, "w:xz") as stream:
            for info, data in entries:
                stream.addfile(info, io.BytesIO(data) if info.isfile() else None)
        lock = copy.deepcopy(self.lock)
        lock.update(archiveBytes=path.stat().st_size,
                    archiveSha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                    archiveMembers=len(entries),
                    logicalBytes=sum(i.size for i, _ in entries))
        return path, lock

    def test_stages_intact_files_with_normalized_permissions_and_manifest(self):
        path, lock = self.archive()
        before = path.stat().st_atime_ns
        out = self.root / "mono"
        receipt = mono.stage(path, out, lock)
        self.assertEqual(path.stat().st_atime_ns, before)
        self.assertFalse(receipt["WineOrMsiExecuted"])
        self.assertEqual(len(receipt["members"]), len(self.contents))
        for name, data in self.contents.items():
            target = out / lock["topLevelDirectory"] / name
            self.assertEqual(target.read_bytes(), data)
            self.assertEqual(target.stat().st_mode & 0o7777, 0o755)
            self.assertEqual(int(target.stat().st_mtime), lock["sourceDateEpoch"])

    def test_existing_output_rejected(self):
        path, lock = self.archive()
        out = self.root / "mono"
        out.mkdir()
        with self.assertRaisesRegex(ValueError, "absent"):
            mono.stage(path, out, lock)

    def test_archive_symlink_rejected_without_target_read(self):
        path, lock = self.archive()
        link = self.root / "linked"
        link.symlink_to(path.name)
        with self.assertRaises(ValueError):
            mono.stage(link, self.root / "mono", lock)

    def test_wrong_hash_rejected_before_output(self):
        path, lock = self.archive()
        lock["archiveSha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "hash"):
            mono.stage(path, self.root / "mono", lock)
        self.assertFalse((self.root / "mono").exists())

    def test_traversal_and_absolute_paths_rejected(self):
        for number, name in enumerate(("../escape", "/escape", "wine-mono-10.4.1/../escape")):
            info = tarfile.TarInfo(name)
            path, lock = self.archive([(info, b"")])
            with self.assertRaises(ValueError):
                mono.stage(path, self.root / str(number), lock)

    def test_links_devices_and_duplicate_headers_rejected(self):
        for number, kind in enumerate((tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE)):
            info = tarfile.TarInfo("wine-mono-10.4.1/unwanted")
            info.type = kind
            info.linkname = "/unqualified"
            path, lock = self.archive([(info, b"")])
            with self.assertRaises(ValueError):
                mono.stage(path, self.root / str(number), lock)
        info = tarfile.TarInfo("wine-mono-10.4.1/LICENSE")
        path, lock = self.archive([(info, b"")])
        with self.assertRaises(ValueError):
            mono.stage(path, self.root / "duplicate", lock)

    def test_required_file_and_architecture_rejected(self):
        contents = dict(self.contents)
        del contents["support/winemono-support.msi"]
        path, lock = self.archive(contents=contents)
        with self.assertRaisesRegex(ValueError, "missing"):
            mono.stage(path, self.root / "missing", lock)
        contents = dict(self.contents, **{"bin/libmono-2.0-x86_64.dll": pe(0x14C)})
        path, lock = self.archive(contents=contents)
        with self.assertRaisesRegex(ValueError, "architecture"):
            mono.stage(path, self.root / "wrong-architecture", lock)

    def test_hard_member_and_logical_bounds_rejected(self):
        path, lock = self.archive()
        lock["maximumMembers"] = 1
        with self.assertRaisesRegex(ValueError, "member"):
            mono.stage(path, self.root / "members", lock)
        path, lock = self.archive()
        lock["maximumLogicalBytes"] = 1
        with self.assertRaisesRegex(ValueError, "logical"):
            mono.stage(path, self.root / "logical", lock)

    def test_output_manifest_reproducible(self):
        path, lock = self.archive()
        a = mono.stage(path, self.root / "first", lock)
        b = mono.stage(path, self.root / "second", lock)
        self.assertEqual(mono.canonical(a), mono.canonical(b))

    def test_extraction_preserves_compressed_stream_order(self):
        path, lock = self.archive()
        calls = []
        original = tarfile.TarFile.extractfile

        def observe(stream, member):
            calls.append(member.name)
            return original(stream, member)

        with patch.object(tarfile.TarFile, "extractfile", observe):
            mono.stage(path, self.root / "mono", lock)
        self.assertEqual(calls, [lock["topLevelDirectory"] + "/" + n for n in self.contents])

    def test_optional_overlay_has_no_default_base_and_executes_no_wine(self):
        main = (ROOT / "container/runtimes/wine/Dockerfile").read_text()
        overlay = (ROOT / "container/runtimes/wine/mono/Dockerfile").read_text()
        self.assertNotIn("mono/provision.py", main)
        self.assertNotIn("mscoree=d", main + overlay)
        self.assertFalse(any(line.startswith("RUN ") for line in overlay.splitlines()))
        lock = json.loads((ROOT / "container/runtimes/wine/mono/lock.json").read_text())
        self.assertIn("\nARG CAGE_WINE_BASE_IMAGE\n", overlay)
        self.assertEqual(lock["version"], "10.4.1")


if __name__ == "__main__":
    unittest.main()
