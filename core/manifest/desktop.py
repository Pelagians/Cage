"""Optional desktop identity shared by application export formats."""
from __future__ import annotations

import re
from .errors import ManifestError

APP_ID = re.compile(r"[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*){2,}")


def normalize_desktop(value):
    if value is None:
        return {}
    allowed = {"id", "name", "summary", "license", "homepage", "categories", "documentsDirectory", "updates", "dpi", "resolutionRegistry"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise ManifestError("desktop must be an object containing only " + ", ".join(sorted(allowed)))
    result = dict(value)
    for key in ("id", "name", "summary", "license", "homepage", "documentsDirectory"):
        item = result.get(key)
        if not isinstance(item, str) or not item or any(ord(c) < 32 for c in item):
            raise ManifestError(f"desktop.{key} must be a nonempty single-line string")
    if not APP_ID.fullmatch(result["id"]):
        raise ManifestError("desktop.id must be a reverse-DNS application ID")
    if not re.fullmatch(r"[A-Za-z0-9 _-]+", result["documentsDirectory"]):
        raise ManifestError("desktop.documentsDirectory must be one safe Documents subdirectory")
    if not result["homepage"].startswith("https://"):
        raise ManifestError("desktop.homepage must be an HTTPS URL")
    categories = result.get("categories", ["Utility"])
    if not isinstance(categories, list) or not categories or not all(
        isinstance(c, str) and re.fullmatch(r"[A-Za-z]+", c) for c in categories
    ):
        raise ManifestError("desktop.categories must be a list of desktop category names")
    if "dpi" in result and (type(result["dpi"]) is not int or not 96 <= result["dpi"] <= 384):
        raise ManifestError("desktop.dpi must be an integer from 96 to 384")
    if "resolutionRegistry" in result:
        reg = result["resolutionRegistry"]
        if (not isinstance(reg, dict) or set(reg) != {"key", "width", "height"}
                or not all(isinstance(v, str) and v.strip() and v.isprintable() for v in reg.values())
                or not re.fullmatch(r"HK(?:CU|LM)\\Software(?:\\[^\\\[\]]+)+", reg["key"])
                or any(part in (".", "..") for part in reg["key"].split("\\"))
                or any(reg[k].startswith(("/", "-")) for k in ("width", "height"))
                or reg["width"].casefold() == reg["height"].casefold()):
            raise ManifestError("desktop.resolutionRegistry needs a Software key and distinct width and height names")
    if "updates" in result:
        from runtime.desktop_launch import validate_update_policy, DesktopError
        try:
            result["updates"] = validate_update_policy(result["updates"])
        except DesktopError as exc:
            raise ManifestError(str(exc)) from exc
    result["categories"] = categories
    return result
