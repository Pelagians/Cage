"""Bounded icon discovery over an inventory of installed Windows files."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath
import posixpath
import re
import struct

from core.windows_paths import component_key, split_path

IMAGE_TYPES = {".ico", ".png", ".svg", ".webp", ".jpg", ".jpeg", ".bmp", ".icns"}
FOLDERS = {"", "icons", "resources", "assets", "assets/icons", "resources/icons"}
GENERIC = {"icon", "appicon", "gameicon", "application", "logo"}


@dataclass(frozen=True, order=True)
class Candidate:
    priority: int
    path: str
    method: str
    index: int = 0


def _local_link(data, link):
    """Read local LinkInfo and counted StringData, never invoke the shell.

    https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-shllink/6813269d-0cc8-4be2-933f-e96e8e3412dc
    """
    if data[:20] != bytes.fromhex("4c000000 01140200 00000000 c0000000 00000046"):
        raise ValueError("invalid shell link header")
    flags, = struct.unpack_from("<I", data, 20)
    index, = struct.unpack_from("<i", data, 56)
    offset = 76
    if flags & 1:  # LinkTargetIDList
        offset += 2 + struct.unpack_from("<H", data, offset)[0]
    target = None
    if flags & 2:
        length, header, kind, _, base, _, suffix = struct.unpack_from("<7I", data, offset)
        if not 28 <= header <= length <= len(data) - offset or kind != 1:
            raise ValueError("unsupported link location")
        block = data[offset:offset + length]
        wide = header >= 36 and struct.unpack_from("<I", block, 28)[0]
        if wide:
            base, suffix = struct.unpack_from("<II", block, 28)

        def string(pos):
            if not header <= pos < length:
                raise ValueError("invalid link string offset")
            if wide:
                end = next((i for i in range(pos, length - 1, 2) if block[i:i+2] == b"\0\0"), None)
                if end is None:
                    raise ValueError("unterminated link string")
                return block[pos:end].decode("utf-16-le")
            return block[pos:block.index(b"\0", pos)].decode("cp1252")

        target = string(base)
        tail = string(suffix) if suffix else ""
        if tail and not target.casefold().endswith(tail.casefold()):
            target = target.rstrip("\\/") + "/" + tail.lstrip("\\/")
        offset += length
    fields = {}
    for bit in (4, 8, 16, 32, 64):
        if flags & bit:
            count, = struct.unpack_from("<H", data, offset)
            offset += 2
            end = offset + count * (2 if flags & 128 else 1)
            if end > len(data):
                raise ValueError("short link field")
            fields[bit] = data[offset:end].decode("utf-16-le" if flags & 128 else "cp1252")
            offset = end

    def absolute(value, parent):
        value = value.strip('"').replace("\\", "/")
        if not value or value.startswith("/") or "%" in value:
            raise ValueError("unsupported shortcut path")
        path = posixpath.normpath(posixpath.join(parent, value) if ":" not in value else value)
        drive, parts = split_path(path)
        if drive != "C":
            raise ValueError("foreign drive")
        return "C:/" + "/".join(parts)

    target = absolute(target or fields[8], posixpath.dirname(link))
    icon = absolute(fields[64], posixpath.dirname(target))
    return target, icon, index


def candidates(entrypoint, desktop, files, read):
    """Use only names from the verified prefix or the portable source mapping."""
    launch = entrypoint.replace("\\", "/")
    folder, filename = posixpath.split(launch.casefold())
    # Common portable layouts put the executable a level below the artwork.
    root = folder
    if posixpath.basename(folder) in {"bin", "win32", "win64", "x64", "x86"} and folder.count("/") >= 3:
        root = posixpath.dirname(folder)
    names = {PurePosixPath(filename).stem, desktop["name"].casefold(), posixpath.basename(root)}
    names = {re.sub(r"[\W_]", "", name) for name in names}
    result = [Candidate(1, launch, "executable")]
    excluded = []
    links = []
    for path, size in files.items():
        lower = path.casefold()
        if lower.endswith(".lnk") and size <= 65536 and re.match(
                r"c:/(?:users/[^/]+/(?:desktop|appdata/roaming/microsoft/windows/start menu)|"
                r"programdata/microsoft/windows/start menu)/", lower):
            links.append(path)
        base = folder if lower.startswith(folder + "/") else root
        if not base or not lower.startswith(base + "/"):
            continue
        parent, leaf = posixpath.split(lower[len(base)+1:])
        stem, ext = posixpath.splitext(leaf)
        # Include nested ICOs under the app, never a broad search of the drive.
        if parent not in FOLDERS and (ext != ".ico" or base.count("/") < 2 or parent.count("/") >= 4):
            continue
        if lower == launch.casefold():
            continue
        if re.match(r"(?:unins|setup|install|update|crash|repair)", stem):
            if len(excluded) < 16:
                excluded.append(path)
            continue
        if ext not in IMAGE_TYPES:
            continue
        key = re.sub(r"[\W_]", "", stem)
        if key in names:
            result.append(Candidate(2 if ext == ".ico" else 3, path, "matching-name"))
        elif key in GENERIC:
            result.append(Candidate(4, path, "application-artwork"))
        elif ext == ".ico":
            result.append(Candidate(5, path, "other-icon"))
    for link in sorted(links)[:64]:
        try:
            target, path, index = _local_link(read(link), link)
            if component_key(target) == component_key(launch):
                result.append(Candidate(0, path, "shortcut", index))
        except (OSError, KeyError, ValueError, struct.error):
            continue
    return sorted(set(result)), sorted(excluded)
