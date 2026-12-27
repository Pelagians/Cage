"""Linux-only activation trial. Real sockets, locks and short-lived child processes."""
import contextlib
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from artifact import storage
from runtime import desktop_launch as cage
from runtime.shared_flatpak import activation as trial


@unittest.skipUnless(sys.platform.startswith("linux"), "Flatpak pilot")
class ActivationTest(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(scratch.cleanup)
        self.root = root = Path(scratch.name)
        self.folder = self.root / "doc/id/grant"
        self.folder.mkdir(parents=True)
        self.endpoint = root / "activation.sock"
        self.release = b"a" * 64
        self.prefix = root / "prefix"
        self.drives = self.prefix / "dosdevices"
        self.drives.mkdir(parents=True)
        (self.drives / "z:").symlink_to("/")
        (self.drives / "d:").symlink_to(self.folder)
        env = patch.dict(os.environ, XDG_RUNTIME_DIR=str(self.root))
        env.start()
        self.addCleanup(env.stop)

    def test_grants(self):
        separate = self.root / "doc/other/--help.txt"
        separate.parent.mkdir()
        mapped = self.folder / "two words café.txt"
        for file in (separate, mapped):
            file.write_bytes(b"one")
        def paths(*files):
            return trial.documents([str(f) for f in files], self.folder)
        self.assertEqual(paths(mapped, separate),
                         [r"D:\two words café.txt", "Z:" + str(separate).replace("/", "\\")])
        with mapped.open("rb") as reader:
            separate.write_bytes(b"two")
            separate.replace(mapped)
            self.assertEqual(mapped.read_bytes(), b"two")
            self.assertEqual(paths(mapped), [r"D:\two words café.txt"])
            self.assertEqual(reader.read(), b"one")
        link = self.folder / "link.txt"
        link.symlink_to(mapped)
        for refused in (link, separate, self.root, self.folder, self.root / "doc/id", self.root / "secret"):
            with self.assertRaises(cage.DesktopError):
                paths(refused)

    def test_minimal_vocabulary(self):
        for args in ([], ["editor", "--help"], ["companion", "/a", "/b"], ["launch", "/bin/sh"],
                     ["editor", "/a/../b"], ["editor", "/" + "x" * trial.LIMIT],
                     ["editor", "/a\0b"], ["editor"] + ["/a"] * 33,
                     ["companion"], ["callback", "cage19://return/" + "f"*32], ["rollback"], ["update"]):
            with self.assertRaises(cage.DesktopError):
                trial.request(args)

    @contextlib.contextmanager
    def owner(self, *, expected_status=0):
        root = self.root
        children = []
        program = root / "child.py"
        program.write_text("""
from pathlib import Path
import sys
import time
with Path('received').open('a') as log:
    log.write('started\\n')
while not Path('stop').exists():
    if len(sys.argv) == 1 and Path('close-primary').exists():
        raise SystemExit(7)
    time.sleep(.02)
""")
        def validate(prefix, operation):
            if (root / "broken").exists():
                raise storage.StorageError("bad record")
            child = operation()
            children.append(child)
            return child
        def run():
            with cage.lifecycle_lock(root) as fd:
                session = trial.session(root, self.release, ["editor"], self.folder, validate)
                result.append(session([sys.executable, str(program)], env=dict(os.environ, WINEPREFIX=str(self.prefix)),
                                      cwd=root, pass_fds=(fd,)))
        result = []
        thread = threading.Thread(target=run)
        thread.start()
        try:
            for _ in range(200):
                if (root / "received").exists():
                    break
                time.sleep(.01)
            self.assertTrue((root / "received").exists())
            yield children
        finally:
            (root / "stop").touch()
            thread.join(timeout=4)
            self.assertEqual(result, [expected_status])

    def test_secondary_keeps_session_alive_and_primary_exit_status(self):
        document = self.folder / "note.txt"
        document.touch()

        def open_document():
            return trial.forward(self.endpoint, self.release, ["editor", str(document)],
                                 check=lambda existing, operation: operation())

        with self.owner(expected_status=7) as children:
            self.assertEqual(open_document(), 0)
            primary, secondary = children
            (self.root / "close-primary").touch()
            self.assertEqual(primary.wait(timeout=3), 7)
            self.assertIsNone(secondary.poll())
            # The secondary window still owns a live session until the final close.
            self.assertEqual(open_document(), 0)
        self.assertEqual(secondary.returncode, 0)
        self.assertFalse(self.endpoint.exists())

    def test_stale_socket_busy_clients_and_bad_inputs(self):
        with trial.connection() as stale:
            stale.bind(str(self.endpoint))
        def send(release, args):
            return trial.forward(self.endpoint, release, args, check=lambda existing, operation: operation())
        with self.owner():
            with self.assertRaises(cage.DesktopError):
                with cage.lifecycle_lock(self.root):
                    self.fail("second owner")
            with trial.connection() as dropped:
                dropped.connect(str(self.endpoint))
            for raw in (b"editor\0\xff", b"callback\0cage19://return/" + b"0"*32):
                with trial.connection() as malformed:
                    malformed.connect(str(self.endpoint))
                    self.assertEqual(malformed.recv(64), self.release)
                    malformed.send(raw)
                    self.assertFalse(malformed.recv(1))
            for release, args in ((b"b"*64, ["editor"]), (self.release, ["editor", "/etc/passwd"])):
                with self.assertRaises(cage.DesktopError):
                    send(release, args)
            (self.root / "broken").touch()
            with self.assertRaises(cage.DesktopError):
                send(self.release, ["editor"])
            (self.root / "broken").unlink()
            drive = self.drives / "z:"
            drive.unlink()
            drive.symlink_to(self.root)
            with self.assertRaises(cage.DesktopError):
                send(self.release, ["editor"])
            drive.unlink()
            drive.symlink_to("/")
            def deny(*, existing, operation):
                self.assertTrue(existing)
                raise cage.DesktopError("policy changed")
            with self.assertRaisesRegex(cage.DesktopError, "policy changed"):
                trial.forward(self.endpoint, self.release, ["editor"], check=deny)
            self.assertEqual(send(self.release, ["editor"]), 0)
        self.assertEqual((self.root / "received").read_text().splitlines(), ["started"] * 2)
        self.assertFalse(self.endpoint.exists())

    def test_unowned_endpoint(self):
        self.endpoint.write_bytes(b"keep")
        session = trial.session(self.root, self.release, ["editor"], self.folder, None)
        with self.assertRaises(cage.DesktopError):
            session([])
        self.assertEqual(self.endpoint.read_bytes(), b"keep")

    def test_listener_failure_waits_for_live_window(self):
        run = trial.session(self.root, self.release, ["editor"], self.folder, lambda prefix, operation: operation())
        child = "import time, pathlib; time.sleep(.15); pathlib.Path('finished').touch()"
        with patch.object(trial.select, "select", side_effect=OSError), self.assertRaises(OSError):
            run([sys.executable, "-c", child], cwd=self.root, env=dict(os.environ, WINEPREFIX=str(self.prefix)))
        self.assertTrue((self.root / "finished").exists())
        self.assertFalse(self.endpoint.exists())

    def test_long_application_state_path(self):
        base = self.root / ("long-application-id" * 7)
        base.mkdir()
        path = base / "activation.sock"
        with trial.connection() as listener, trial.connection() as client:
            trial._endpoint(listener.bind, path)
            listener.listen(1)
            trial._endpoint(client.connect, path)
            with listener.accept()[0] as peer:
                trial.peer(peer)
