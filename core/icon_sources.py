"""Desktop icon inputs. Only explicit source preparation may use the network."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

from core.windows_paths import split_path

MAX_ARTWORK = 16 * 1024**2
MAX_BINARY = 256 * 1024**2


def _https(url):
    parsed = urlsplit(url)
    if (any(c.isspace() for c in url) or parsed.port == 0 or parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.password is not None or parsed.fragment or "\\" in url):
        raise ValueError("desktop.icon requires an HTTPS URL without credentials or fragments")


class _IconRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def normalize_icon(value):
    spec = {"path": value} if isinstance(value, str) else value
    if not isinstance(spec, dict) or set(spec) - {"path", "url", "sha256", "fit", "padding", "background", "index"}:
        raise ValueError("desktop.icon expects a path or icon options")
    if ("path" in spec) == ("url" in spec):
        raise ValueError("desktop.icon expects exactly one path or url")
    spec = dict(spec)
    name = spec.get("url", spec.get("path"))
    if not isinstance(name, str) or not name.strip() or any(ord(c) < 32 for c in name):
        raise ValueError("invalid desktop.icon source")
    if "url" in spec:
        _https(name)
        if "sha256" not in spec:
            raise ValueError("desktop.icon.url requires sha256")
    elif re.match(r"(?i)^c:[/\\]", name):
        _, parts = split_path(name)
        if not parts:
            raise ValueError("desktop.icon needs a file on C:")
        spec["path"] = "C:/" + "/".join(parts)
    elif ":" in name or "\\" in name or Path(name).is_absolute() or ".." in Path(name).parts or not Path(name).parts:
        raise ValueError("desktop.icon must be relative to the recipe or an absolute C: path")
    if "sha256" in spec:
        if not isinstance(spec["sha256"], str) or not re.fullmatch("[a-fA-F0-9]{64}", spec["sha256"]):
            raise ValueError("invalid desktop.icon.sha256")
        spec["sha256"] = spec["sha256"].lower()
    if spec.get("fit", "contain") not in ("contain", "cover"):
        raise ValueError("desktop.icon.fit must be contain or cover")
    if not isinstance(spec.get("padding", "0%"), str) or not re.fullmatch(r"(?:[0-9]|[1-4][0-9])%", spec.get("padding", "0%")):
        raise ValueError("desktop.icon.padding must be 0% to 49%")
    color = spec.get("background", "transparent")
    if not isinstance(color, str) or not re.fullmatch("transparent|#[a-fA-F0-9]{6}(?:[a-fA-F0-9]{2})?", color):
        raise ValueError("desktop.icon.background must be transparent, #RRGGBB or #RRGGBBAA")
    if "index" in spec and (type(spec["index"]) is not int or not 0 <= spec["index"] < 4096):
        raise ValueError("desktop.icon.index must be a nonnegative icon group index below 4096")
    return spec


def external(spec):
    return bool(spec) and not spec.get("path", "").startswith("C:/")


def check_digest(spec, data):
    digest = hashlib.sha256(data).hexdigest()
    if spec.get("sha256", digest) != digest:
        raise ValueError("desktop.icon checksum mismatch")
    return digest


def _regular(root, relative):
    path = Path(root).resolve()
    for part in Path(relative).parts:
        path /= part
        if path.is_symlink():
            raise ValueError("linked desktop.icon paths are not supported")
    return path


def read_artwork(path, limit=MAX_ARTWORK):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"missing or linked icon file: {path}")
    size = path.stat().st_size
    if size > limit:
        raise ValueError("icon source exceeds size limit")
    with path.open("rb") as stream:
        data = stream.read(size + 1)
    if not data or len(data) != size:
        raise ValueError("empty or oversized icon source")
    return data


def external_artwork(spec, recipe_dir, workspace, *, prepare=False):
    """Read a recipe asset or a verified cached URL. Never follow a cache link."""
    if "path" in spec:
        path = _regular(recipe_dir, spec["path"])
        limit = MAX_BINARY if path.suffix.lower() in (".exe", ".dll") else MAX_ARTWORK
        data = read_artwork(path, limit)
    else:
        path = _regular(workspace, "sources/.cage-icons/" + spec["sha256"])
        if not path.exists():
            if not prepare:
                raise ValueError("missing desktop.icon download; run cage sources prepare --icon-only")
            with build_opener(_IconRedirect).open(spec["url"], timeout=30) as response:
                _https(response.geturl())
                data = response.read(MAX_ARTWORK + 1)
            if not 0 < len(data) <= MAX_ARTWORK:
                raise ValueError("empty or oversized desktop.icon download")
            check_digest(spec, data)
            path.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
                temp.write(data)
                temp.flush()
                try:
                    os.link(temp.name, path)
                except FileExistsError:
                    pass  # Verify the concurrently published copy below.
        data = read_artwork(path)
    check_digest(spec, data)
    return data
