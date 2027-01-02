"""Select and account for artwork identically in both desktop exporters."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from itertools import groupby
import json
from pathlib import Path
import posixpath
import stat
import struct
import zipfile
import zlib

from artifact.executable_icon import ICON
from artifact.icon_discovery import Candidate, candidates
from artifact.icon_render import Artwork, render
from core.icon_sources import MAX_ARTWORK, MAX_BINARY, check_digest, external, external_artwork, read_artwork
from core.windows_paths import component_key, split_path
from runtime.desktop_launch import DesktopError, inventory_tree

BAD_ICON = (ValueError, OSError, KeyError, IndexError, OverflowError, SyntaxError, ImportError,
            struct.error, zlib.error, EOFError, zipfile.BadZipFile, RuntimeError)


@dataclass
class Selection:
    artwork: Artwork | None
    selected: dict
    choices: list
    excluded: list

    def report(self):
        return dict(selected=self.selected, candidates=[row for row, _ in self.choices], excluded=self.excluded)


def _decode(data, spec):
    try:
        from PIL import Image
        try:
            return render(data, spec)
        except Image.DecompressionBombError as exc:
            raise ValueError("artwork exceeds the pixel limit") from exc
    except BAD_ICON as exc:
        raise DesktopError(f"cannot decode desktop.icon: {exc}") from exc


def publisher_source(manifest, workspace, *, prepare=False):
    spec = manifest.desktop.get("icon")
    if not external(spec):
        return None
    if manifest.icon_source is None:
        return publisher_artwork(spec, workspace, workspace, prepare=prepare)[0]
    _decode(manifest.icon_source, spec)
    return manifest.icon_source


def publisher_artwork(spec, recipe_dir, workspace, *, prepare=False):
    try:
        data, digest = external_artwork(spec, recipe_dir, workspace, prepare=prepare)
        _decode(data, spec)
        return data, digest
    except (ValueError, OSError) as exc:
        raise DesktopError(f"desktop.icon: {exc}") from exc


def _select(desktop, entrypoint, files, read, artwork=None, *, inspect=False):
    spec = desktop.get("icon")
    names = {}
    for path in files:
        key = component_key(path)
        names[key] = path if key not in names else None

    def get(path):
        actual = names.get(component_key(path))
        if actual is None:
            raise DesktopError(f"missing or ambiguous installed icon: {path}")
        return read(actual)

    options, excluded = [], []
    if not spec or inspect:
        options, excluded = candidates(entrypoint, desktop, files, get)
    if spec:
        options.insert(0, Candidate(-1, spec.get("path") or spec["url"], "recipe", spec.get("index", 0)))
    choices, seen = [], {}
    budget = 320 * 1024**2
    selected = None
    ambiguous = False
    remaining = 32
    for rank, group in groupby(options, key=lambda option: option.priority):
        group = list(group)
        truncated = len(group) > remaining
        if not remaining:
            break
        before = len(choices)
        for candidate in group[:remaining]:
            remaining -= 1
            explicit = candidate.method == "recipe"
            key = (component_key(candidate.path), candidate.index)
            if key in seen:
                # One of two conflicting shortcuts may have named the executable
                # itself. Its default group is still the tie-breaker.
                if ambiguous and rank == 1:
                    selected = seen[key]
                continue
            try:
                if explicit and external(spec):
                    if artwork is None:
                        raise DesktopError("no prepared icon source")
                    data = artwork
                else:
                    path = names.get(component_key(candidate.path))
                    if path and files[path] > budget:
                        raise DesktopError("icon discovery byte limit")
                    data = get(candidate.path)
                budget -= len(data)
                options_for_image = spec if explicit else ({"index": candidate.index} if candidate.index else {})
                digest = check_digest(spec if explicit else {}, data)
                decoded = _decode(data, options_for_image)
                info = dict(method=candidate.method, source=candidate.path, index=candidate.index,
                            priority=candidate.priority, sha256=digest, format=decoded.format,
                            dimensions=[list(pair) for pair in decoded.dimensions], sizes=sorted(decoded.pngs))
                seen[key] = (info, decoded)
                choices.append(seen[key])
            except BAD_ICON as exc:
                if explicit:
                    raise DesktopError(f"desktop.icon {candidate.path}: {exc}") from exc
                excluded.append(candidate.path)
        valid = choices[before:]
        if not selected and valid and (not ambiguous or rank == 1):
            if len(valid) == 1 and not truncated:
                selected = valid[0]
            else:
                ambiguous = True
        if not inspect and (selected or (ambiguous and rank >= 1)):
            break
    if selected:
        return Selection(selected[1], selected[0], choices, excluded)
    fallback = dict(method="fallback", source="Cage", format="SVG", sha256=sha256(ICON.encode()).hexdigest(),
                    dimensions=[[128, 128]], sizes=[])
    return Selection(None, fallback, choices, excluded)


def installed_icon(seed, plan, *, inventory=None, source=None, inspect=False):
    if inventory is None:
        inventory = inventory_tree(seed)
    files = {"C:/" + row["path"][8:]: row["bytes"] for row in inventory
             if row["type"] == "file" and row["path"].startswith("drive_c/")}

    def read(name):
        _, parts = split_path(name)
        path = seed / "drive_c"
        for part in parts:
            path /= part
            if path.is_symlink():
                raise DesktopError("linked icon path")
        return read_artwork(path, MAX_BINARY if path.suffix.lower() in (".exe", ".dll") else MAX_ARTWORK)

    if external(plan["desktop"].get("icon")):
        try:
            if source is None:
                raise ValueError("missing icon source")
            source = read_artwork(source, MAX_BINARY)
        except (OSError, ValueError) as exc:
            raise DesktopError(f"desktop.icon snapshot unavailable: {exc}") from exc
    result = _select(plan["desktop"], plan["launch"]["entrypoint"], files, read, source, inspect=inspect)
    if "icon" in plan and plan["icon"] != result.selected:
        raise DesktopError("desktop icon changed after planning")
    return result


def staged_artwork(destination, plan, source):
    """Resolve the same verified seed in an AppDir or a Flatpak build tree."""
    inventory = destination / "seed-inventory.json"
    rows = json.loads(inventory.read_text()) if inventory.exists() else None
    return installed_icon(destination / "seed", plan, inventory=rows, source=source).artwork


def portable_icon(manifest, portable, source):
    """Resolve archive members without unpacking the app or trusting an unpinned executable."""
    launch = manifest.launch.entrypoint.replace("\\", "/")
    desktop = manifest.desktop
    if portable is None or source is not None:
        return _select(desktop, launch, {}, None, source)
    if manifest.sources[0].type != "archive":
        return _select(desktop, launch, {launch: portable.stat().st_size},
                       lambda _: read_artwork(portable, MAX_BINARY))
    mapping = manifest.modules[0].mappings[0]
    _, parts = split_path(mapping["target"])
    base = "C:/" + "/".join(parts) + "/"
    try:
        with zipfile.ZipFile(portable) as archive:
            if len(archive.infolist()) > 4096:
                raise ValueError("too many portable files")
            files = {}
            for member in archive.infolist():
                if member.is_dir() or member.filename.split("/", 1)[0] in mapping.get("exclude", []):
                    continue
                name = base + member.filename
                if (name in files or stat.S_ISLNK(member.external_attr >> 16)
                        or set(member.filename.split("/")) & {"", ".", ".."} or "\\" in member.filename):
                    raise ValueError("ambiguous portable icon path")
                files[name] = member.file_size

            def read(name):
                size = files[name]
                if size > (64 * 1024**2 if name.lower().endswith((".exe", ".dll")) else MAX_ARTWORK):
                    raise ValueError("oversized portable icon")
                data = archive.read(name[len(base):])
                if component_key(name) == component_key(launch):
                    check_digest(manifest.modules[-1].file, data)
                return data

            return _select(desktop, launch, files, read)
    except BAD_ICON as exc:
        if desktop.get("icon"):
            raise DesktopError(f"portable desktop.icon: {exc}") from exc
        return _select(desktop, launch, {}, None)


def preview(selection, output):
    from PIL import Image, ImageDraw
    choices = selection.choices.copy()
    if selection.artwork is None:
        choices.insert(0, (selection.selected, render(ICON.encode(), {})))
    width = min(len(choices), 4)
    sheet = Image.new("RGB", (width * 224, ((len(choices) + 3) // 4) * 204), "#eff2f5")
    draw = ImageDraw.Draw(sheet)
    for i, (row, icon) in enumerate(choices):
        x, y = i % 4 * 224, i // 4 * 204
        active = row == selection.selected
        draw.rounded_rectangle((x+6, y+6, x+217, y+197), 10, fill="white",
                               outline="#137f62" if active else "#d8dce0", width=3 if active else 1)
        with Image.open(BytesIO(icon.pngs[128])) as frame:
            sheet.paste(frame, (x+48, y+16), frame)
        title = ("Selected · " if active else "") + row["method"]
        draw.text((x+14, y+151), title, fill="#137f62" if active else "#203044")
        draw.text((x+14, y+171), posixpath.basename(row["source"])[:30], fill="#43566b")
    with Path(output).open("xb") as stream:
        sheet.save(stream, "PNG")
