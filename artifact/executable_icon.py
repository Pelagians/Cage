"""Read the default Windows icon without launching the application."""
from __future__ import annotations

import hashlib
from io import BytesIO
import mmap
import struct
import zipfile
import zlib

from compat.static_analysis import MAX_FILE, pe_resource_directory
from core.windows_paths import split_path


ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><rect x="8" y="8" width="112" height="112" rx="20" fill="#245b78"/><path d="M38 30h40l16 16v52H38z" fill="#fff"/><path d="M48 58h34M48 70h34M48 82h24" stroke="#245b78" stroke-width="5"/></svg>\n'


def _frames(data):
    """Resolve RT_GROUP_ICON index zero and its RT_ICON references only."""
    base, start, extent = pe_resource_directory(data)

    def read(offset, length):
        if offset < 0 or offset + length > extent:
            raise ValueError("icon outside PE resources")
        return data[start + offset:start + offset + length]

    def entries(offset, *, directories=True):
        named, ids = struct.unpack("<HH", read(offset + 12, 4))
        if not 0 < named + ids <= 4096:
            raise ValueError("invalid resource count")
        table = read(offset + 16, (named + ids) * 8)
        for key, link in struct.iter_unpack("<II", table):
            if bool(link & 0x80000000) != directories:
                raise ValueError("unexpected resource depth")
            yield key, link & 0x7fffffff

    def resource(offset):
        # Each language table describes the same logical resource.
        _, leaf = next(entries(offset, directories=False))
        rva, length = struct.unpack("<II", read(leaf, 8))
        if length > 1024 * 1024:
            raise ValueError("oversized icon resource")
        return read(rva - base, length)

    types = dict(entries(0))
    _, first = next(entries(types[14]))
    group = resource(first)
    reserved, kind, count = struct.unpack_from("<HHH", group)
    if reserved or kind != 1 or not 1 <= count <= 64:
        raise ValueError("invalid icon group")
    icons = dict(entries(types[3]))
    if len(group) < 6 + count * 14:
        raise ValueError("truncated icon group")
    frames = {}
    # GRPICONDIRENTRY contains the same first 12 bytes as an ICO directory
    # entry, followed by a resource ID instead of an image file offset.
    records = struct.iter_unpack("<BBBBHHIH", group[6:6 + count * 14])
    # Prefer the highest bit depth when a size occurs more than once.
    for record in sorted(records, key=lambda row: row[5], reverse=True):
        width, height, _, _, _, _, length, ident = record
        size = width or 256
        if width != height or size in frames or ident not in icons:
            continue
        try:
            payload = resource(icons[ident])
            if len(payload) == length:
                frames[size] = _decode(size, record, payload)
        except (ValueError, OSError, SyntaxError, struct.error, IndexError, zlib.error):
            continue
    return frames


def _decode(size, record, payload):
    from PIL import Image

    # Check the actual image dimensions before allowing the decoder to allocate.
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        if payload[12:16] != b"IHDR" or struct.unpack_from(">II", payload, 16) != (size, size):
            raise ValueError("unexpected PNG dimensions")
    elif struct.unpack_from("<Iii", payload) != (40, size, size * 2):
        raise ValueError("unsupported icon bitmap")
    ico = struct.pack("<HHHBBBBHHII", 0, 1, 1, *record[:-1], 22) + payload
    with Image.open(BytesIO(ico), formats=["ICO"]) as image:
        rgba = image.convert("RGBA")
        if rgba.getbbox() is None:
            raise ValueError("empty icon")
        rgba.info.clear()
        return rgba


def _pngs(data):
    from PIL import Image

    frames = _frames(data)
    if not frames:
        return {}
    largest = frames[max(frames)]
    for size in (64, 128, 256):
        if size not in frames:
            frames[size] = largest.resize((size, size), Image.Resampling.LANCZOS)
    result = {}
    for size in frames.keys() & {16, 22, 24, 32, 36, 48, 64, 72, 96, 128, 192, 256}:
        stream = BytesIO()
        frames[size].save(stream, "PNG")
        result[size] = stream.getvalue()
    return result


def executable_icons(path, *, manifest=None):
    """Best-effort publisher artwork from a verified seed or pinned portable input."""
    try:
        if manifest is not None and manifest.sources[0].type == "archive":
            _, folder = split_path(manifest.modules[0].mappings[0]["target"])
            _, entry = split_path(manifest.launch.entrypoint)
            member = "/".join(entry[len(folder):])
            with zipfile.ZipFile(path) as archive:
                info = archive.getinfo(member)
                if info.file_size > MAX_FILE:
                    return {}
                data = archive.read(info)
            if hashlib.sha256(data).hexdigest() != manifest.modules[-1].file["sha256"]:
                return {}
            return _pngs(data)
        with path.open("rb") as stream, mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as data:
            return _pngs(data)
    except (ImportError, OSError, ValueError, KeyError, struct.error, zipfile.BadZipFile, RuntimeError, zlib.error, EOFError):
        return {}
