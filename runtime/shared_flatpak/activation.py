"""Portal document handoff. Only the lifecycle owner starts Wine."""
import os
from pathlib import Path
import re
import select
import socket
import stat
import struct
import subprocess
import time

from artifact import storage
from runtime import desktop_launch as cage
from runtime.shared_flatpak import workspace

LIMIT = 16384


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
        if client.recv(65) != release:
            raise cage.DesktopError("Close the running version before updating")
        # Never hold the policy lock while waiting for the owner's check.
        check(existing=True, operation=lambda: client.sendall(raw))
        if client.recv(2) != b"Y":
            raise cage.DesktopError("Activation refused")
    return 0


def session(root, release, args, folder, verify):
    """Own a bounded socket only while the validated generation is live."""
    def run(command, *, finish=None, **options):
        path = root / "activation.sock"
        if os.path.lexists(path):
            entry = path.lstat()
            if not stat.S_ISSOCK(entry.st_mode) or entry.st_uid != os.getuid() or entry.st_nlink != 1:
                raise cage.DesktopError("Unexpected session endpoint")
            path.unlink()
        children = []
        record = cage._read_generations(root)
        prefix = Path(options["env"]["WINEPREFIX"])

        def dispatch(values):
            request(values)
            route, *items = values
            if cage._read_generations(root) != record:
                raise cage.DesktopError("Generation changed")
            drives = cage._real_path(prefix, "dosdevices")
            if (drives / "z:").readlink() != Path("/") or (folder and (drives / "d:").readlink() != folder):
                raise cage.DesktopError("Changed Wine mapping")
            paths = documents(items, folder)
            children.append(verify(prefix, lambda: subprocess.Popen([*command, *paths], **options)))

        with connection() as listener:
            _endpoint(listener.bind, path)
            bound = path.lstat()
            path.chmod(0o600)
            listener.listen(8)
            primary = None
            try:
                dispatch(args)
                primary = children[0]
                while children:
                    ready, _, _ = select.select([listener], [], [], .15)
                    for proc in children.copy():
                        if proc.poll() is not None:
                            children.remove(proc)
                    if listener in ready and children:
                        with listener.accept()[0] as client:
                            client.settimeout(.5)
                            try:
                                peer(client)
                                client.sendall(release)
                                values = client.recv(LIMIT + 1).decode().split("\0")
                                dispatch(values)
                                client.sendall(b"Y")
                            except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, storage.StorageError):
                                pass  # No untrusted arguments in diagnostics.
                return primary.returncode
            finally:
                # Listener failure must never trigger shutdown over a live editor.
                listener.close()
                for proc in children:
                    proc.wait()
                try:
                    if path.is_socket() and os.path.samestat(path.lstat(), bound):
                        path.unlink()
                finally:
                    # Only an admitted session owns a server to shut down.
                    if primary is not None and finish:
                        finish()
    return run
