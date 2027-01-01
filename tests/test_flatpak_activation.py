"""Linux-only activation trial. Real sockets, locks and short-lived child processes."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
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
from runtime.shared_flatpak import activation as trial, launch, policy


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
                    self.assertEqual(malformed.recv(1), b"N")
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

    @contextlib.contextmanager
    def gated(self, validate=lambda prefix, operation: operation()):
        """Each real child awaits an independent decision after exec."""
        program = """
import socket
with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as gate:
    gate.settimeout(10)
    gate.connect('gate')
    result = gate.recv(1)
    if result == b'Y':
        gate.send(b'entered')
        result = gate.recv(1)
    raise SystemExit(result[0] if result else 1)
"""
        with trial.connection() as gate, ThreadPoolExecutor(6) as pool, contextlib.ExitStack() as clients:
            gate.bind(str(self.root / "gate"))
            gate.settimeout(5)
            gate.listen()
            finish = threading.Event()
            run = trial.session(self.root, self.release, ["editor"], self.folder, validate)
            owner = pool.submit(run, [sys.executable, "-c", program], cwd=self.root, finish=finish.set,
                                env=dict(os.environ, WINEPREFIX=str(self.prefix)))

            def accept():
                client = clients.enter_context(gate.accept()[0])
                client.settimeout(5)
                return client

            def submit():
                return pool.submit(trial.forward, self.endpoint, self.release, ["editor"],
                                   check=lambda existing, operation: operation())

            primary = accept()
            yield submit, accept
            self.assertFalse(finish.is_set())
            primary.send(bytes([27]))
            self.assertEqual(owner.result(5), 27)
            self.assertTrue(finish.is_set())

    def test_forward_observes_exits_without_serializing_requests(self):
        with patch.object(trial, "OBSERVE", 10), self.gated() as (submit, accept):
            request = submit()
            refused = accept()
            second = submit()
            accept().send(bytes([0]))
            self.assertEqual(second.result(5), 0)
            self.assertFalse(request.done())
            refused.send(bytes([1]))
            with self.assertRaises(trial.ActivationError):
                request.result(5)
            # Even an intentional exit cannot tell us if the operation succeeded.
            retry = submit()
            admitted = accept()
            admitted.send(b"Y")
            self.assertEqual(admitted.recv(32), b"entered")
            admitted.send(bytes([29]))
            with self.assertRaisesRegex(trial.ActivationError, "Check whether"):
                retry.result(5)

    def test_late_failure_does_not_block_owner_or_policy(self):
        shown = threading.Event()
        close = threading.Event()
        policy_root = self.root / "policy"

        def record(sequence, operation=None):
            value = policy.runtime_policy(sequence, [], approved={}, retired={})
            return policy._record(policy_root, value, "b" * 64, learn=not operation, operation=operation)

        def notify(message, *, timeout):
            shown.set()
            close.wait(10)

        record(1)
        with patch.object(trial, "dialog", side_effect=notify), patch.object(trial, "OBSERVE", 0), \
                self.gated(lambda prefix, op: record(1, op)) as (submit, accept):
            try:
                operation = submit()
                launcher = accept()
                self.assertEqual(operation.result(5), 0)
                launcher.send(bytes([1]))
                self.assertTrue(shown.wait(5))
                another = submit()
                held = accept()
                self.assertEqual(another.result(5), 0)
                record(2)
                with self.assertRaisesRegex(trial.ActivationError, "refused"):
                    submit().result(5)
                held.send(bytes([0]))
            finally:
                close.set()

    def test_closed_stderr_preserves_pending_result_and_refusal_dialog(self):
        reader, writer = os.pipe()
        os.close(reader)
        with (io.TextIOWrapper(os.fdopen(writer, "wb", 0), write_through=True) as broken,
              contextlib.redirect_stderr(broken), patch.object(trial, "OBSERVE", 0),
              self.gated() as (submit, accept)):
            pending = submit()
            child = accept()
            self.assertEqual(pending.result(4), 0)
            child.send(bytes([0]))
            with (patch.object(launch, "inside", side_effect=trial.ActivationError("refused")),
                  patch.object(trial, "dialog") as notify):
                self.assertEqual(launch.main(), 1)
                notify.assert_called_once_with("refused")

    def test_full_stderr_does_not_block_owner_or_caller(self):
        import fcntl
        shown = threading.Event()
        with (patch.object(trial, "dialog", side_effect=lambda *args, **kw: shown.set()),
              patch.object(trial, "OBSERVE", 0), self.gated() as (submit, accept)):
            first = submit()
            child = accept()
            self.assertEqual(first.result(4), 0)
            reader, writer = os.pipe()
            with (os.fdopen(reader, "rb", 0) as drain, os.fdopen(writer, "w", 1) as full,
                  contextlib.redirect_stderr(full)):
                size = fcntl.fcntl(writer, fcntl.F_GETPIPE_SZ)
                self.assertEqual(os.write(writer, b"x" * size), size)
                try:
                    child.send(bytes([1]))
                    self.assertTrue(shown.wait(4))
                    second = submit()
                    window = accept()
                    self.assertEqual(second.result(4), 0)
                    window.send(bytes([0]))
                    self.assertTrue(os.get_blocking(writer))
                finally:
                    drain.read(size)

    def test_socket_diagnostic_preserves_inherited_flags(self):
        import socket
        reader, writer = socket.socketpair()
        with reader, writer:
            with writer.makefile("w") as stream, contextlib.redirect_stderr(stream):
                trial.diagnostic("pending")
                reader.settimeout(2)
                self.assertEqual(reader.recv(32), b"pending\n")
                previous = socket.getdefaulttimeout()
                try:
                    socket.setdefaulttimeout(1)
                    trial.diagnostic("optional")
                finally:
                    socket.setdefaulttimeout(previous)
                self.assertTrue(os.get_blocking(writer.fileno()))

    def test_missing_diagnostics_do_not_replace_the_error(self):
        with (patch.object(launch, "inside", side_effect=trial.ActivationError("refused")),
              patch.dict(os.environ, DISPLAY=":1", DBUS_SESSION_BUS_ADDRESS="test"),
              patch.object(trial.subprocess, "run", side_effect=trial.subprocess.TimeoutExpired("zenity", 1)) as show):
            for stream in (None, io.StringIO()):
                with contextlib.redirect_stderr(stream):
                    self.assertEqual(launch.main(), 1)
            self.assertEqual(show.call_count, 2)
            with patch.dict(os.environ, DBUS_SESSION_BUS_ADDRESS=""):
                trial.dialog("refused")
            self.assertEqual(show.call_count, 2)

    def test_dialog_does_not_require_an_error_icon(self):
        with (patch.dict(os.environ, DISPLAY=":1", DBUS_SESSION_BUS_ADDRESS="test"),
              patch.object(trial.subprocess, "run", side_effect=OSError) as show):
            trial.dialog(trial.EXIT_NOTICE)
        self.assertIn("--icon-name=", show.call_args.args[0])
        self.assertIn("--no-markup", show.call_args.args[0])

    def test_reply_loss_never_resends(self):
        with trial.connection() as peer, ThreadPoolExecutor(1) as pool:
            peer.bind(str(self.endpoint))
            peer.listen()
            peer.settimeout(5)
            result = pool.submit(trial.forward, self.endpoint, self.release, ["editor"],
                                 check=lambda existing, operation: operation())
            with peer.accept()[0] as client:
                client.settimeout(5)
                client.sendall(self.release)
                self.assertEqual(client.recv(32), b"editor")
            with self.assertRaisesRegex(trial.ActivationError, "Could not confirm"):
                result.result(5)
            self.assertFalse(trial.select.select([peer], [], [], 0)[0])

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
