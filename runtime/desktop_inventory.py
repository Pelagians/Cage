"""Standard-library integrity checks shared by desktop exports and Flatpak preparation."""
import hashlib
import json
import os
from pathlib import Path
import stat


class DesktopError(ValueError):
    pass


def digest_json(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _members(root):
    def fail(error):
        raise error

    for directory, folders, files in os.walk(root, onerror=fail):
        for name in folders + files:
            yield Path(directory) / name


def inventory_tree(root, *, state_snapshot=False):
    """Hash all bytes and metadata, rejecting special files and escaping links."""
    root = Path(root)
    if root.is_symlink() or not root.is_dir():
        raise DesktopError(f"payload root must be a real directory: {root}")
    result = []
    for path in sorted(_members(root)):
        info = path.lstat()
        item = {"path": path.relative_to(root).as_posix(), "mode": stat.S_IMODE(info.st_mode)}
        if info.st_mode & 0o6000:
            raise DesktopError(f"set-ID payload member: {path}")
        if stat.S_ISLNK(info.st_mode):
            target = os.readlink(path)
            if not state_snapshot and (os.path.isabs(target) or not path.resolve().is_relative_to(root.resolve())):
                raise DesktopError(f"escaping payload symlink: {path}")
            if not state_snapshot and not path.exists():
                raise DesktopError(f"dangling payload symlink: {path}")
            item.update(type="symlink", target=target)
        elif stat.S_ISDIR(info.st_mode):
            item["type"] = "directory"
        elif stat.S_ISREG(info.st_mode):
            h = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    h.update(chunk)
            item.update(type="file", bytes=info.st_size, sha256=h.hexdigest())
        else:
            raise DesktopError(f"special payload member: {path}")
        result.append(item)
    return result


def _real_path(root, relative):
    parts = Path(relative).parts
    if not parts or Path(relative).is_absolute() or any(p in {".", ".."} for p in parts):
        raise DesktopError("unsafe generation path")
    path = Path(root)
    if path.is_symlink():
        raise DesktopError("linked state root")
    for part in parts:
        path /= part
        if path.is_symlink():
            raise DesktopError("linked generation or migration path; data retained")
    return path
