"""Windows component lookup for a Cage-owned drive tree."""
from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path
import argparse
import base64
import hashlib
import os
import re
import shlex
import shutil
import stat
import tempfile


class WindowsPathError(ValueError):
    """The path cannot be resolved unambiguously inside the declared drive."""


_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])\Z", re.ASCII | re.IGNORECASE)
# Round-tripping BMP pairs present in Wine 11.0's invariant NLS that were
# missing from the Unicode databases of Python 3.11–3.13.
_WINE11_UPPER = dict(zip(
    "\u019b\u0264\u1c8a\ua7cd\ua7cf\ua7d3\ua7d5\ua7db",
    "\ua7dc\ua7cb\u1c89\ua7cc\ua7ce\ua7d2\ua7d4\ua7da",
    strict=True,
))


def component_key(name: str) -> str:
    """Use ordinal, round-tripping BMP uppercase, as in Wine's l_intl.nls.

    Wine compares one UTF-16 unit at a time. Expansions, linguistic aliases,
    supplementary-plane casing and Unicode normalization don't participate.
    The supplementary case pairs keep the supported Python versions consistent.
    """
    if name.isascii():
        return name.upper()
    result = []
    for char in name:
        if char in _WINE11_UPPER:
            result.append(_WINE11_UPPER[char])
            continue
        upper = char.upper()
        if len(upper) != 1:
            # Greek characters with prosgegrammeni have a simple case pair
            # even though their full uppercase expands to two characters.
            upper = char.title()
        if ord(char) <= 0xffff and len(upper) == 1 and upper.lower() == char:
            result.append(upper)
        else:
            result.append(char)
    return "".join(result)


def validate_component(name: str) -> None:
    if (
        not name or name.endswith((" ", "."))
        or any(char in '<>:"/\\|?*' or ord(char) < 32 or 0xd800 <= ord(char) <= 0xdfff
               for char in name)
        or _DEVICE.fullmatch(name.partition(".")[0].rstrip(" "))
    ):
        raise WindowsPathError(f"unsafe Windows path component: {name!r}")


def split_path(value: str) -> tuple[str, tuple[str, ...]]:
    """Parse an absolute drive path. The caller explicitly supplies the drive root."""
    match = re.fullmatch(r"([A-Za-z]):[\\/](.*)", value, re.DOTALL)
    if not match:
        raise WindowsPathError(f"expected an absolute Windows drive path: {value!r}")
    tail = match[2].replace("\\", "/")
    parts = tuple(tail.split("/")) if tail else ()
    for part in parts:
        validate_component(part)
    return match[1].upper(), parts


def _drive_root(path: Path) -> Path:
    path = path.absolute()
    if any(part.is_symlink() for part in (path, *path.parents)):
        raise WindowsPathError("Windows drive root traverses a symlink")
    if not path.is_dir():
        raise WindowsPathError("Windows drive root is missing or is not a directory")
    return path


def resolve_drive(
    root: Path,
    parts: tuple[str, ...],
    *,
    case_sensitive: Collection[tuple[str, ...]] = (),
) -> Path:
    """Preserve existing spelling; a missing suffix uses the requested spelling."""
    current = _drive_root(root)
    canonical: tuple[str, ...] = ()
    for index, requested in enumerate(parts):
        validate_component(requested)
        if not current.is_dir():
            raise WindowsPathError(f"Windows path parent is not a directory: {current.name!r}")
        if canonical in case_sensitive:
            matches = [child for child in current.iterdir() if child.name == requested]
        else:
            key = component_key(requested)
            matches = [child for child in current.iterdir() if component_key(child.name) == key]
        if len(matches) > 1:
            names = ", ".join(repr(child.name) for child in sorted(matches))
            raise WindowsPathError(f"ambiguous Windows component {requested!r}: {names}")
        if not matches:
            suffix = parts[index:]
            for part in suffix:
                validate_component(part)
            return current.joinpath(*suffix)
        current = matches[0]
        mode = current.lstat().st_mode
        if not (stat.S_ISDIR(mode) or stat.S_ISREG(mode)):
            raise WindowsPathError(f"Windows path traverses a link or special file: {current.name!r}")
        canonical += (current.name,)
    return current


@dataclass(frozen=True)
class DriveAudit:
    collisions: list[list[str]]
    unsafe: list[str]


def audit_drive(root: Path, *, case_sensitive: Collection[tuple[str, ...]] = ()) -> DriveAudit:
    """Inventory case collisions, non-Windows names and links without following them."""
    root = _drive_root(root)
    collisions = []
    unsafe = []
    pending = [(root, ())]
    while pending:
        directory, relative = pending.pop()
        groups: dict[str, list[str]] = {}
        for entry in sorted(directory.iterdir()):
            parts = (*relative, entry.name)
            name = "/".join(parts)
            key = entry.name if relative in case_sensitive else component_key(entry.name)
            groups.setdefault(key, []).append(name)
            mode = entry.lstat().st_mode
            try:
                validate_component(entry.name)
            except WindowsPathError:
                unsafe.append(name)
            else:
                if stat.S_ISDIR(mode):
                    pending.append((entry, parts))
                elif not stat.S_ISREG(mode):
                    unsafe.append(name)
        collisions.extend(group for group in groups.values() if len(group) > 1)
    return DriveAudit(sorted(collisions), sorted(unsafe))


def prefix_target(prefix: Path, value: str) -> Path:
    drive, parts = split_path(value)
    if drive != "C":
        raise WindowsPathError("expected a path on the prefix's C:/ drive")
    return resolve_drive(prefix / "drive_c", parts)


def build_resolve(value: str) -> str:
    """Assign a path before use; resolution failure aborts the shell operation."""
    return ('cage_windows_path="$(python3 "${CAGE_BUNDLE_MOUNT:-/opt/cage}/build/windows_paths.py" resolve '
            + shlex.quote(value) + ')"')


def build_resolve_media(value: str, mount: str) -> str:
    return ('cage_windows_path="$(python3 "${CAGE_BUNDLE_MOUNT:-/opt/cage}/build/windows_paths.py" resolve-media '
            + shlex.join([value, mount]) + ')"')


def _copy_file(source: Path, target: Path) -> None:
    # Replace the entry, so an existing hardlink does not redirect the write.
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".cage-copy-", delete=False) as staged:
        path = Path(staged.name)
    try:
        shutil.copy2(source, path)
        path.replace(target)
    finally:
        path.unlink(missing_ok=True)


def copy_into_drive(
    root: Path, parts: tuple[str, ...], source: Path, *, merge: bool = False,
    exclusions: tuple[str, ...] = (), sha256: str | None = None,
) -> None:
    """Copy one source into an owned drive without introducing ambiguous names."""
    if any(path.is_symlink() for path in (source, *source.absolute().parents)):
        raise WindowsPathError("Windows copy source traverses a symlink")
    if any(name in {"", ".", ".."} or "/" in name or "\\" in name or "\0" in name for name in exclusions):
        raise WindowsPathError("unsafe exclusion name")
    target = resolve_drive(root, parts)
    if sha256:
        if not source.is_file():
            raise WindowsPathError("a checksum requires a regular Windows copy source")
        with source.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != sha256:
                raise WindowsPathError("Windows copy source checksum mismatch")
    if source.is_dir():
        if source.resolve().is_relative_to(target) or target.is_relative_to(source.resolve()):
            raise WindowsPathError("Windows copy source and destination trees overlap")
        audit = audit_drive(source)
        if audit.collisions or audit.unsafe:
            raise WindowsPathError(f"unsafe Windows source tree: {audit}")
    elif not source.is_file() or merge or exclusions:
        raise WindowsPathError("expected a regular file, or a directory for merge/exclusions")

    # Preflight every overlap before the first merge write. New subtrees are
    # already validated and can be copied in one operation.
    copies = [(source, target)]
    if merge:
        pending = copies
        copies = []
        while pending:
            original, destination = pending.pop()
            if destination.exists() and original.is_dir() != destination.is_dir():
                raise WindowsPathError(f"file/directory collision at {destination.name!r}")
            if original.is_dir() and destination.exists():
                pending.extend((child, resolve_drive(destination, (child.name,)))
                               for child in sorted(original.iterdir(), reverse=True))
            else:
                copies.append((original, destination))

    target.parent.mkdir(parents=True, exist_ok=True)
    if not merge and target.is_dir():
        shutil.rmtree(target)
    for original, destination in copies:
        if original.is_dir():
            if destination.is_file():
                destination.unlink()
            shutil.copytree(original, destination)
        else:
            _copy_file(original, destination)
    for name in exclusions:
        # Exclusions are always literal, including characters like '*'.
        child = target / name
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink(missing_ok=True)


def _main() -> None:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("resolve").add_argument("path")
    media = commands.add_parser("resolve-media")
    media.add_argument("path")
    media.add_argument("mount", type=Path)
    copy = commands.add_parser("copy")
    copy.add_argument("source", type=Path)
    copy.add_argument("path")
    copy.add_argument("--merge", action="store_true")
    copy.add_argument("--sha256")
    copy.add_argument("--exclude", action="append", default=[])
    write = commands.add_parser("write")
    write.add_argument("path")
    write.add_argument("data")
    args = parser.parse_args()
    prefix = Path(os.environ["WINEPREFIX"])
    try:
        if args.operation == "resolve":
            print(prefix_target(prefix, args.path))
            return
        drive, parts = split_path(args.path)
        if args.operation == "resolve-media":
            mapping = prefix / "dosdevices" / f"{drive.lower()}:"
            if not ("D" <= drive <= "Y") or mapping.parent.is_symlink() \
                    or os.readlink(mapping) != str(args.mount):
                raise WindowsPathError("Wine media drive does not match the declared mount")
            print(resolve_drive(args.mount, parts))
            return
        if drive != "C" or not parts:
            raise WindowsPathError("expected a path below the prefix's C:/ drive")
        if args.operation == "write":
            data = base64.b64decode(args.data, validate=True)
            if len(data) > 64 * 1024:
                raise WindowsPathError("inline file exceeds 64 KiB")
            target = prefix_target(prefix, args.path)
            if target.is_dir():
                raise WindowsPathError("inline file target is a directory")
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".cage-write-", delete=False) as stream:
                staged = Path(stream.name)
                try:
                    stream.write(data)
                    stream.close()
                    staged.replace(target)
                finally:
                    staged.unlink(missing_ok=True)
            return
        copy_into_drive(prefix / "drive_c", parts, args.source, merge=args.merge,
                        exclusions=tuple(args.exclude), sha256=args.sha256)
    except (OSError, WindowsPathError) as error:
        parser.exit(73, f"[cage] {error}\n")


if __name__ == "__main__":
    _main()
