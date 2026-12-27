"""Shared constraints for Flatpak-managed, read-only upstream inputs."""
from pathlib import Path
import re
from urllib.parse import urlsplit

from core.chocolatey.assets.runtime_artifact import HOSTNAME_RE
from core.sources import sha256_file
from runtime.desktop_launch import DesktopError, _real_path

EXTRA = Path("/app/extra")


def https(url):
    if not isinstance(url, str) or re.search(r"[\s\\?#\x00-\x1f\x7f]", url):
        raise DesktopError("invalid extra-data URL")
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
            or parsed.port == 0 or not HOSTNAME_RE.fullmatch(parsed.hostname)):
        raise DesktopError("expected a credential-free HTTPS URL")


def verify_file(path, pin):
    if path.is_symlink() or not path.is_file() or not path.stat().st_size or sha256_file(path) != pin:
        raise DesktopError("incorrect installer input or portable source")


def check_mount(root, downloads):
    if set(root.iterdir()) != {root / d["name"] for d in downloads}:
        raise DesktopError("unexpected or missing extra-data")
    for item in downloads:
        path = _real_path(root, item["name"])
        if not path.is_file() or path.stat().st_size != item["size"]:
            raise DesktopError("incorrect extra-data size")
