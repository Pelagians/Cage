"""Plan and materialize a normalized copy of a quiescent Windows drive tree."""
from __future__ import annotations

from collections.abc import Collection
import hashlib
import os
from pathlib import Path
import shutil
import stat

from .windows_paths import WindowsPathError, audit_drive, component_key


def _file_identity(path: Path) -> tuple[str, int, int]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise WindowsPathError(f"expected a regular file: {path}")
        return hashlib.file_digest(stream, "sha256").hexdigest(), info.st_size, stat.S_IMODE(info.st_mode)


def plan_normalization(root: Path, *, case_sensitive: Collection[tuple[str, ...]] = ()) -> dict:
    audit = audit_drive(root, case_sensitive=case_sensitive)
    if audit.unsafe:
        return {"operations": [], "conflicts": [], "unsafePaths": audit.unsafe}

    operations = []
    conflicts = []
    pending = [((root,), ())]
    while pending:
        sources, relative = pending.pop()
        if any(source.relative_to(root).parts in case_sensitive for source in sources):
            if len(sources) != 1:
                conflicts.append({"paths": [source.relative_to(root).as_posix() for source in sources],
                                  "reason": "case-sensitive directory participates in a merge"})
                continue
            key = str
        else:
            key = component_key
        groups: dict[str, list[Path]] = {}
        for directory in sources:
            for entry in directory.iterdir():
                groups.setdefault(key(entry.name), []).append(entry)
        for group in sorted(groups.values(), key=lambda group: min(entry.name for entry in group)):
            entries = sorted(group, key=lambda entry: (entry.name, entry))
            canonical = (*relative, entries[0].name)
            original = [entry.relative_to(root).as_posix() for entry in entries]
            operation = {"sources": original, "destination": "/".join(canonical)}
            if any(entry.relative_to(root).parts in case_sensitive and entry.name != canonical[-1]
                   for entry in entries):
                conflicts.append({"paths": original, "reason": "case-sensitive directory would be renamed"})
                continue
            kinds = {stat.S_IFMT(entry.lstat().st_mode) for entry in entries}
            if kinds == {stat.S_IFDIR}:
                modes = {stat.S_IMODE(entry.lstat().st_mode) for entry in entries}
                if len(modes) != 1:
                    conflicts.append({"paths": original, "reason": "directory access modes differ"})
                    continue
                operations.append({**operation, "kind": "directory", "mode": modes.pop()})
                pending.append((tuple(entries), canonical))
            elif kinds == {stat.S_IFREG}:
                identities = {_file_identity(entry) for entry in entries}
                if len(identities) == 1:
                    digest, size, mode = identities.pop()
                    operations.append({**operation, "kind": "file", "sha256": digest, "bytes": size, "mode": mode})
                else:
                    conflicts.append({"paths": original, "reason": "file bytes or access modes differ"})
            else:
                conflicts.append({"paths": original, "reason": "file/directory collision or unsafe object"})
    return {"operations": sorted(operations, key=lambda row: row["destination"]),
            "conflicts": sorted(conflicts, key=lambda row: row["paths"]), "unsafePaths": []}


def materialize_normalization(
    root: Path, output: Path, plan: dict, *, case_sensitive: Collection[tuple[str, ...]] = (),
) -> None:
    if plan["conflicts"] or plan["unsafePaths"]:
        raise WindowsPathError("cannot normalize a drive with unresolved conflicts or unsafe paths")
    output = Path(os.path.abspath(output))
    if (output.is_relative_to(root.resolve()) or
            any(path.is_symlink() for path in (output, *output.parents))):
        raise WindowsPathError("normalized output must be a separate unlinked tree")
    output.mkdir(mode=0o700)
    directories = []
    try:
        for operation in plan["operations"]:
            target = output / operation["destination"]
            if operation["kind"] == "directory":
                target.mkdir(mode=0o700)
                directories.append((target, operation["mode"]))
                continue
            source = root / operation["sources"][0]
            fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb") as original, target.open("xb") as copy:
                if not stat.S_ISREG(os.fstat(original.fileno()).st_mode):
                    raise WindowsPathError(f"source changed during normalization: {source}")
                shutil.copyfileobj(original, copy)
                os.fchmod(copy.fileno(), operation["mode"])
            if _file_identity(target) != (operation["sha256"], operation["bytes"], operation["mode"]):
                raise WindowsPathError(f"source changed during normalization: {source}")
        if plan_normalization(root, case_sensitive=case_sensitive) != plan:
            raise WindowsPathError("source changed during normalization")
        for directory, mode in reversed(directories):
            directory.chmod(mode & 0o777)
    except BaseException:
        shutil.rmtree(output)
        raise
