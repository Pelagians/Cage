"""Portal document handoff. Only the lifecycle owner starts Wine."""
from contextlib import suppress
import os
from pathlib import Path
import re
import select
import socket
import stat
import struct
import subprocess
import sys
import threading
import time

from artifact import storage
from runtime import desktop_launch as cage
from runtime.shared_flatpak import workspace

LIMIT = 16384
OBSERVE = 1  # Bound the caller's wait, never infer application readiness from elapsed time.
MAX_CHILDREN = 32
UNCERTAIN = "Could not confirm the additional launch. Check the running application before trying again."
EXIT_NOTICE = ("The additional launch exited with a nonzero status. Check whether it opened before trying again. "
               "If the application was updated, close it and reopen it.")


class ActivationError(cage.DesktopError):
    """Safe to show without disclosing the request or child output."""


def diagnostic(message):
    """Best effort only. Never change the flags of inherited stderr."""
    with suppress(AttributeError, OSError, TypeError, ValueError, OverflowError, RuntimeError):
        fd = sys.stderr.fileno()
        data = (message + "\n").encode()
        mode = os.fstat(fd).st_mode
        if stat.S_ISSOCK(mode):
            # A process-wide socket timeout would make fromfd set O_NONBLOCK on the shared socket.
            if socket.getdefaulttimeout() is not None:
                return
            with socket.fromfd(fd, socket.AF_UNIX, socket.SOCK_STREAM) as stream:
                stream.send(data, socket.MSG_DONTWAIT)
        elif stat.S_ISREG(mode):
            os.write(fd, data)  # Keep the shared file offset.
        else:
            # A dup would share O_NONBLOCK with Wine and the parent launcher.
            flags = os.O_WRONLY | os.O_NONBLOCK | os.O_NOCTTY
            with os.fdopen(os.open(f"/proc/self/fd/{fd}", flags), "wb", buffering=0) as stream:
                stream.write(data)


def dialog(message, *, timeout=120):
    if os.environ.get("DISPLAY") and os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        try:
            # An icon loader can itself require the nested sandbox that just failed.
            subprocess.run(["/usr/bin/zenity", "--error", "--icon-name=", "--no-markup", "--text=" + message],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout)
        except (OSError, subprocess.SubprocessError):
            pass


def _reply(client, result):
    with client, suppress(OSError):
        client.sendall(result)
        return True
    return False


def request(args):
    if not args or len(args) > 33 or not all(isinstance(arg, str) for arg in args):
        raise cage.DesktopError("Invalid activation")
    route, *files = args
    if route != "editor":
        raise cage.DesktopError("Unknown or ambiguous destination")
    else:
        for name in files:
            if not name.startswith("/") or ".." in Path(name).parts or "\0" in name:
                raise cage.DesktopError("Invalid document")
    raw = b"\0".join(arg.encode() for arg in args)
    if len(raw) > LIMIT:
        raise cage.DesktopError("Oversized activation")
    return raw


def documents(files, folder):
    result = []
    for name in files:
        base, path = workspace.portal_path(Path(name))
        if not path.is_relative_to(base):
            raise cage.DesktopError("Expected a document grant")
        relative = path.relative_to(base)
        mapped = folder is not None and path.is_relative_to(folder)
        if (not relative.parts or (not mapped and len(relative.parts) != 2) or not re.fullmatch("[A-Za-z0-9_-]+", relative.parts[0])
                or cage._real_path(base, relative) != path or not path.is_file()):
            raise cage.DesktopError("Missing or invalid grant")
        translated, = cage.document_arguments([str(path)])
        result.append("D:\\" + str(path.relative_to(folder)).replace("/", "\\") if mapped else translated)
    return result


def connection():
    return socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)


def peer(sock):
    _, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    if uid != os.getuid():
        raise cage.DesktopError("Foreign process")


def _endpoint(operation, path):
    # sockaddr_un is size limited even for valid long Flatpak IDs.
    fd = os.open(path.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        operation(f"/proc/self/fd/{fd}/{path.name}")
    finally:
        os.close(fd)


def forward(path, release, args, *, check):
    raw = request(args)
    deadline = time.monotonic() + 10
    with connection() as client:
        client.settimeout(2)
        while True:
            try:
                _endpoint(client.connect, path)
                break
            except (ConnectionRefusedError, FileNotFoundError):
                if time.monotonic() > deadline:
                    raise cage.DesktopError("Session busy or interrupted")
                time.sleep(.1)
        peer(client)
        owner = client.recv(65)
        if not owner:
            raise ActivationError("The running application closed before receiving the request.")
        if owner != release:
            raise ActivationError("The running version is different. Close it and reopen the application.")
        # One packet under the policy lock. Never wait for the owner inside check().
        client.setblocking(False)
        try:
            check(existing=True, operation=lambda: client.sendall(raw))
            client.settimeout(OBSERVE + 3)
            result = client.recv(2)
        except OSError as exc:
            raise ActivationError(UNCERTAIN) from exc
        if result == b"N":
            raise ActivationError("The running application refused the request. Close it and reopen it.")
        if result == b"E":
            raise ActivationError(EXIT_NOTICE)
        if result == b"P":
            diagnostic("Additional launch pending. The running application will monitor it.")
        elif result != b"Y":
            raise ActivationError(UNCERTAIN)
    return 0


def session(root, release, args, folder, verify):
    """Own a bounded socket only while the validated generation is live."""
    def run(command, *, finish=None, prefix=None, **options):
        path = root / "activation.sock"
        if os.path.lexists(path):
            entry = path.lstat()
            if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_nlink != 1:
                raise cage.DesktopError("Unexpected session endpoint")
            path.unlink()
        children = []
        generation = Path(options["env"]["WINEPREFIX"])
        prefix = prefix or generation

        def dispatch(values):
            request(values)
            drives = cage._real_path(prefix, "dosdevices")
            if (drives / "z:").readlink() != Path("/") or (folder and (drives / "d:").readlink() != folder):
                raise cage.DesktopError("Changed Wine mapping")
            paths = documents(values[1:], folder)
            children.append(verify(generation, lambda: subprocess.Popen([*command, *paths], **options)))

        with connection() as listener:
            _endpoint(listener.bind, path)
            bound = path.lstat()
            path.chmod(0o600)
            listener.listen(8)
            primary = notice = None
            pending = {}

            def running(proc):
                nonlocal notice
                status = proc.poll()
                if proc in pending:
                    client, deadline = pending[proc]
                    if status is None and time.monotonic() < deadline:
                        return True
                    del pending[proc]
                    result = b"P" if status is None else b"E" if status else b"Y"
                    if _reply(client, result):
                        return status is None
                if proc is not primary and status:
                    # No caller left to report this exit. Coalesce dialogs without blocking the owner.
                    diagnostic(EXIT_NOTICE)
                    if notice is None or not notice.is_alive():
                        with suppress(OSError, RuntimeError):
                            # Let the warning survive a closing owner, but bound its remaining sandbox lifetime.
                            notice = threading.Thread(target=dialog, args=(EXIT_NOTICE,), kwargs={"timeout": 15})
                            notice.start()
                return status is None

            try:
                dispatch(args)
                primary = children[0]
                while children:
                    ready, _, _ = select.select([listener], [], [], .15)
                    children[:] = [proc for proc in children if running(proc)]
                    if listener in ready and children:
                        client, _ = listener.accept()
                        client.settimeout(.5)
                        try:
                            peer(client)
                            client.sendall(release)
                            values = client.recv(LIMIT + 1).decode().split("\0")
                            if len(children) >= MAX_CHILDREN:
                                raise cage.DesktopError("Too many launches")
                            dispatch(values)
                        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError,
                                storage.StorageError, subprocess.SubprocessError):
                            _reply(client, b"N")
                        else:
                            pending[children[-1]] = client, time.monotonic() + OBSERVE
                return primary.returncode
            finally:
                # Listener failure must never trigger shutdown over a live editor.
                listener.close()
                for client, _ in pending.values():
                    client.close()
                pending.clear()
                for proc in children:
                    proc.wait()
                    running(proc)
                try:
                    if path.is_socket() and os.path.samestat(path.lstat(), bound):
                        path.unlink()
                finally:
                    # Only an admitted session owns a server to shut down.
                    if primary is not None and finish:
                        finish()
    return run
