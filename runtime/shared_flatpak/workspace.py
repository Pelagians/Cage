"""Opt-in editor workspace. Called only with the lifecycle lock and Wine stopped."""
from contextlib import suppress
import ctypes
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess

from artifact import storage
from core.sources import sha256_file
from runtime import desktop_launch as cage

DOCUMENTS = "drive_c/users/Public/Documents"


def select_directory():
    result = subprocess.run(["zenity", "--file-selection", "--directory",
                             "--title=Select a writable folder for the application documents"],
                            env=dict(os.environ, GTK_USE_PORTAL="1"), capture_output=True, text=True)
    if result.returncode:
        raise cage.DesktopError("No workspace selected. Open the app again to retry.")
    return Path(result.stdout.removesuffix("\n"))


def portal_path(target):
    base = Path(os.environ["XDG_RUNTIME_DIR"]) / "doc"
    # Flatpak can expose the app's FUSE subtree through this exact runtime alias.
    # Never resolve symlinks within the grant or accept arbitrary namespace aliases.
    if (base == Path("/run/user") / str(os.getuid()) / "doc" and base.is_symlink()
            and base.readlink() == Path("../../flatpak/doc")):
        mounted = Path("/run/flatpak/doc")
        if target.is_relative_to(base):
            target = mounted / target.relative_to(base)
        base = mounted
    return base, target


def directory(target):
    base, target = portal_path(target)
    if (not base.is_absolute() or target.parent.parent != base or not re.fullmatch("[A-Za-z0-9_-]+", target.parent.name)
            or target.name in {"", ".", ".."} or storage.real_path(target) != target
            or not target.is_dir() or not os.access(target, os.R_OK | os.W_OK | os.X_OK)):
        raise cage.DesktopError("Restore the writable Documents portal folder. No fallback directory was created.")
    return target


def checked_target(record):
    target = directory(Path(record["target"]))
    nonce = record["nonce"]
    if not re.fullmatch("[0-9a-f]{32}", nonce):
        raise cage.DesktopError("Invalid workspace marker")
    marker = cage._real_path(target, ".cage-" + nonce)
    if not marker.is_file() or marker.stat().st_nlink != 1 or marker.read_bytes() != nonce.encode():
        raise cage.DesktopError("Restore the original workspace and its marker. Documents retained.")
    return target


def verify(root, prefix, expected):
    record = storage.read_json(root / "workspace.json")
    link = cage._migration_path(prefix, DOCUMENTS, True, expected)
    if "pending" in record or checked_target(record) != expected or not link.is_symlink():
        raise cage.DesktopError("Changed document mapping. Restore the original workspace.")


def publish(fd, temporary, name):
    # Linux RENAME_NOREPLACE. Refuse unsupported filesystems, never fall back to replacement.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(fd, os.fsencode(temporary), fd, os.fsencode(name), 1):
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), name)
    os.fsync(fd)


def bind(root, active, *, check):
    """Keep a single grant across generations. A disconnected mount must not become an empty folder."""
    receipt = cage._real_path(root, "workspace.json")
    prefix = cage._real_path(root, active)
    link = cage._real_path(prefix, Path(DOCUMENTS).parent) / "Documents"
    backup = cage._real_path(root, "previous-documents")
    if not receipt.exists():
        if link.is_symlink() or backup.exists():
            raise cage.DesktopError("Missing workspace receipt. Restore the previous mapping.")
        target = directory(select_directory())
        check()
        nonce = os.urandom(16).hex()
        with (target / (".cage-" + nonce)).open("xb") as marker:
            marker.write(nonce.encode())
            marker.flush()
            os.fsync(marker.fileno())
        cage._sync_directory(target)
        cage._write_state_record(receipt, dict(target=str(target), nonce=nonce, pending=active))
    record = storage.read_json(receipt)
    target = checked_target(record)
    if "pending" in record:
        if record["pending"] != active:
            raise cage.DesktopError("Finish the pending document import first.")
        link.parent.mkdir(parents=True, exist_ok=True)
        if not link.is_symlink() and link.exists():
            if not link.is_dir() or backup.exists():
                raise cage.DesktopError("Ambiguous local documents. Both versions retained.")
            if any(link.iterdir()):
                record["imported"] = recover_documents(link, target, check=check)
                cage._write_state_record(receipt, record)
                checked_target(record)
                link.rename(backup)
                cage._sync_directory(root)
            else:
                link.rmdir()
        if not link.is_symlink():
            link.symlink_to(target)
        cage._sync_directory(link.parent)
        if link.readlink() == target:
            del record["pending"]
            cage._write_state_record(receipt, record)
    if not link.is_symlink() or os.readlink(link) != str(target):
        raise cage.DesktopError("Changed document mapping. Restore the original workspace.")
    return target


def recover_documents(source, destination, *, check):
    """Exceptional local files only. Keep originals and never walk a granted tree recursively."""
    changes, recovered = [], []
    if not source.exists():
        return []

    def fail(error):
        raise error

    grant = destination.stat() if destination.is_dir() else None
    for directory_name, folders, files in os.walk(source, onerror=fail):
        folder = Path(directory_name)
        if any((folder / name).is_symlink() for name in folders):
            raise cage.DesktopError("Linked folder retained. Recovery paused.")
        for name in sorted(files):
            src = folder / name
            if src.suffix.lower() in {".exe", ".dll", ".com", ".msi", ".lnk", ".bat", ".cmd", ".ps1"}:
                raise cage.DesktopError("Move program files out of local Documents before importing.")
            info = src.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise cage.DesktopError("Linked or special document retained. Recovery paused.")
            dst = cage._real_path(destination, src.relative_to(source))
            digest = sha256_file(src)
            changes.append((src, dst, digest))
    if not changes:
        return []
    # Consent may take arbitrarily long. Resolve conflicts only afterwards.
    question = "Import saved local documents into the selected workspace?"
    if subprocess.call(["zenity", "--question", "--title=the application", "--ok-label=Recover",
                        "--cancel-label=Later", "--text=" + question +
                        "\nConflicting copies get a new name. Originals are retained."]):
        raise cage.DesktopError("Recovery paused. Open the application to try again.")
    check()
    if grant is None:
        raise cage.DesktopError("Workspace unavailable")
    for src, dst, digest in changes:
        parent = destination
        for component in dst.parent.relative_to(destination).parts:
            if parent.is_dir() and any(p.name.casefold() == component.casefold() and p.name != component
                                       for p in parent.iterdir()):
                raise cage.DesktopError("Ambiguous folder name. Originals retained.")
            parent /= component
        names = {p.name.casefold(): p for p in parent.iterdir()} if parent.exists() else {}
        target, number = dst, 0
        while target.name.casefold() in names:
            existing = names[target.name.casefold()]
            if (existing == target and not existing.is_symlink() and existing.is_file()
                    and existing.stat().st_nlink == 1 and sha256_file(existing) == digest):
                break
            number += 1
            target = dst.with_name(f"{dst.stem} (recovered {number}){dst.suffix}")
        else:
            # Reopen after the prompt. Do not copy through a substituted parent.
            with storage.directory_fd(target.parent, create_under=destination, expected=grant) as fd:
                with storage.directory_fd(src.parent) as origin:
                    raw = os.open(src.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=origin)
                with os.fdopen(raw, "rb") as old:
                    info = os.fstat(raw)
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise cage.DesktopError("Document changed. Originals retained.")
                    _copy_document(old, fd, target.name, digest)
        recovered.append(dict(source=str(src.relative_to(source)), target=str(target.relative_to(destination)),
                                  sha256=digest))
    return recovered


def _copy_document(source, fd, name, digest):
    temporary = ".cage-partial-" + os.urandom(16).hex()
    with open(temporary, "xb", opener=lambda n, flags: os.open(n, flags, 0o600, dir_fd=fd)) as new:
        owned = os.fstat(new.fileno())
        try:
            shutil.copyfileobj(source, new)
            new.flush()
            os.fsync(new.fileno())
            entry = storage._entry(fd, temporary)
            if entry["stat"][:2] != [owned.st_dev, owned.st_ino] or entry.get("sha256") != digest:
                raise cage.DesktopError("Recovered document changed. Originals retained.")
            publish(fd, temporary, name)
        except BaseException:
            # Keep the original descriptor open so its inode cannot be reused.
            with suppress(FileNotFoundError):
                current = os.stat(temporary, dir_fd=fd, follow_symlinks=False)
                if os.path.samestat(owned, current) and current.st_nlink == 1:
                    os.unlink(temporary, dir_fd=fd)
            raise
