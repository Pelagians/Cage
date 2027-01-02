"""Read the default Windows icon without launching the application."""
from __future__ import annotations

from io import BytesIO
import struct
import zlib

from compat.static_analysis import pe_resource_directory


ICON = '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128"><rect x="8" y="8" width="112" height="112" rx="20" fill="#245b78"/><path d="M38 30h40l16 16v52H38z" fill="#fff"/><path d="M48 58h34M48 70h34M48 82h24" stroke="#245b78" stroke-width="5"/></svg>\n'


def pe_frames(data, index=0):
    """Resolve an RT_GROUP_ICON by ordinal, or by resource ID for negative shortcut indices."""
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
    groups = list(entries(types[14]))
    group = resource(dict(groups)[-index] if index < 0 else groups[index][1])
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
