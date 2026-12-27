"""Read-only comparison of an application's Direct3D releases with Cage's catalog."""
from __future__ import annotations

from dataclasses import asdict
from http.client import HTTPException
import json
import re
from urllib.request import HTTPRedirectHandler, Request, build_opener

from core.modules.direct3d import Direct3DModule, HISTORY, RELEASES, version_key

CATALOG_URL = "https://raw.githubusercontent.com/Pelagians/Cage/main/core/modules/direct3d.json"
MAX_BYTES = 1024 * 1024


def resolved_components(manifest, *, graph=None):
    """Capture source pin intent before the stored manifest freezes all versions."""
    modules = {m.type: m for m in manifest.modules if isinstance(m, Direct3DModule)}
    records = {}
    for project, module in modules.items():
        release = module.release(project)
        records[project] = dict(version=release.version, sha256=release.sha256,
                                pinned=module.pinned, implicit=False)
    if "vkd3d-proton" in modules and "dxvk" not in modules:
        # A standalone VKD3D-Proton build also consumes DXVK's DXGI. A legacy
        # manifest omits this version. Never infer it from today's default.
        proton = modules["vkd3d-proton"]
        if proton.pinned is not None:
            release = proton.release("dxvk")
            version, sha = release.version, release.sha256
        elif graph is not None:
            try:
                node, = (n for n in graph["nodes"] if n.get("moduleType") == "vkd3d-proton")
                archive = node["metadata"]["archives"]["dxvk"]
                version, sha = archive["version"], archive["sha256"]
            except (AttributeError, KeyError, TypeError, ValueError) as exc:
                raise ValueError("missing or ambiguous DXGI release in build graph") from exc
        else:
            version, sha = None, None
        records["dxvk"] = dict(version=version, sha256=sha, pinned=False, implicit=True)
    return dict(sorted(records.items()))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key in Cage component catalog")
    return result


def _online_defaults():
    """Read only Cage's append-only catalog. Never follow or cache its asset URLs."""
    request = Request(CATALOG_URL, headers={"User-Agent": "Cage-component-check", "Accept-Encoding": "identity"})
    try:
        with build_opener(_NoRedirect()).open(request, timeout=15) as response:
            data = response.read(MAX_BYTES + 1)
    except (OSError, HTTPException) as exc:
        raise ValueError(f"cannot read Cage component catalog: {exc}") from exc
    if len(data) > MAX_BYTES:
        raise ValueError("Cage component catalog exceeds size limit")
    try:
        catalog = json.loads(data, object_pairs_hook=_unique)
        if not isinstance(catalog, dict) or catalog.keys() != HISTORY.keys():
            raise ValueError("unexpected component list")
        defaults = {}
        for project, history in HISTORY.items():
            rows = catalog[project]
            known = [asdict(item) for item in history.values()]
            if not isinstance(rows, list) or rows[:len(known)] != known:
                raise ValueError(f"missing or changed {project} history")
            previous = version_key(known[-1]["version"])
            for row in rows[len(known):]:
                version = version_key(row["version"])
                if version <= previous or not re.fullmatch("[a-f0-9]{64}", row["sha256"]):
                    raise ValueError(f"unexpected {project} release")
                previous = version
            defaults[project] = rows[-1]["version"], rows[-1]["sha256"]
        return defaults
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"invalid Cage component catalog: {exc}") from exc


def check_components(components, *, online=False):
    """Report newer qualified releases without changing the app or resolving a build."""
    if not isinstance(components, dict) or not components.keys() <= RELEASES.keys():
        raise ValueError("invalid Direct3D component list")
    defaults = {name: (r.version, r.sha256) for name, r in RELEASES.items()}
    if online and components:
        defaults = _online_defaults()
    rows = []
    for name in sorted(components):
        record = components[name]
        if not isinstance(record, dict):
            raise ValueError(f"invalid {name} record")
        current, sha = record.get("version"), record.get("sha256")
        pinned, implicit = record.get("pinned"), record.get("implicit", False)
        if (pinned is not None and type(pinned) is not bool) or type(implicit) is not bool:
            raise ValueError(f"invalid {name} selection")
        latest, digest = defaults[name]
        available = False
        if current is None and sha is None and name == "dxvk" and implicit:
            action = "review-build"
        else:
            if not isinstance(current, str) or not isinstance(sha, str) or not re.fullmatch("[a-f0-9]{64}", sha):
                raise ValueError(f"invalid {name} release")
            known = HISTORY[name].get(current)
            if (known and known.sha256 != sha) or (current == latest and digest != sha):
                raise ValueError(f"conflicting {name} archive hash")
            newest, installed = version_key(latest), version_key(current)
            if newest == installed and latest != current:
                raise ValueError(f"ambiguous {name} release")
            available = newest > installed
            if not available:
                action = "current" if current == latest else "newer-than-catalog"
            elif pinned is None:
                action = "review-build"
            elif pinned:
                action = "review-pin"
            elif latest != RELEASES[name].version:
                action = "update-cage-and-rebuild"
            else:
                action = "rebuild"
        rows.append(dict(id=name, current=current, latest=latest, pinned=pinned, implicit=implicit,
                         updateAvailable=available, action=action))
    return dict(catalog="online" if online else "installed", components=rows,
                updatesAvailable=any(row["updateAvailable"] for row in rows))
