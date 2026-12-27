"""Read-only component notifications for new and legacy application builds."""
from dataclasses import replace
import io
import json
from unittest.mock import Mock

import pytest

from artifact.bundle import create_bundle
from core import component_updates as updates
from core.manifest import Manifest
from core.modules.direct3d import CATALOG, HISTORY, RELEASES


def recipe(*modules):
    return Manifest.from_dict(dict(schemaVersion="cage.app/v0", name="sample", version="1.0",
                                   runtime=dict(provider="wine", version="11.0"), modules=list(modules)))


def advance(monkeypatch, name):
    release = replace(RELEASES[name], version="999.10", sha256="7" * 64)
    monkeypatch.setitem(HISTORY[name], release.version, release)
    monkeypatch.setitem(RELEASES, name, release)


def test_offline_query_tracks_only_enabled_components_and_respects_pin_intent(monkeypatch):
    monkeypatch.setattr(updates, "build_opener", lambda *_: pytest.fail("unexpected network access"))
    assert updates.check_components(updates.resolved_components(recipe()), online=True)["components"] == []
    default = recipe(dict(type="dxvk"))
    pinned = recipe(dict(type="dxvk", version=RELEASES["dxvk"].version))
    assert default.to_dict() == pinned.to_dict()
    original = updates.resolved_components(default)
    pin = updates.resolved_components(pinned)
    legacy = updates.resolved_components(Manifest.from_dict(default.to_dict(), stored=True))
    assert updates.check_components(original)["components"][0]["action"] == "current"
    advance(monkeypatch, "dxvk")
    for records, intent, action in [(original, False, "rebuild"), (pin, True, "review-pin"),
                                    (legacy, None, "review-build")]:
        result = updates.check_components(records)
        assert result["updatesAvailable"] and result["catalog"] == "installed"
        assert result["components"] == [dict(id="dxvk", current=default.modules[0].version,
                                             latest="999.10", implicit=False, pinned=intent,
                                             updateAvailable=True, action=action)]


def test_implicit_dxgi_uses_actual_built_release_even_after_catalog_change(monkeypatch, tmp_path):
    manifest = recipe(dict(type="vkd3d-proton", version=RELEASES["vkd3d-proton"].version))
    bundle = create_bundle(manifest, tmp_path, dry_run=True)
    graph = json.loads((bundle / "metadata/graph.json").read_text())
    original = updates.resolved_components(manifest)
    assert original["dxvk"] == dict(version=RELEASES["dxvk"].version, sha256=RELEASES["dxvk"].sha256,
                                    pinned=False, implicit=True)
    advance(monkeypatch, "dxvk")
    stored = Manifest.from_dict(json.loads((bundle / "manifest.cage.json").read_text()), stored=True)
    historical = updates.resolved_components(stored, graph=graph)
    assert historical["dxvk"] == original["dxvk"]
    dxgi, proton = updates.check_components(historical)["components"]
    assert dxgi["action"] == "rebuild" and proton["action"] == "current"
    without_graph = updates.check_components(updates.resolved_components(stored))["components"][0]
    assert without_graph["current"] is None and without_graph["action"] == "review-build"
    with pytest.raises(ValueError, match="DXGI"):
        updates.resolved_components(stored, graph={"nodes": []})


def test_both_module_orders_use_one_explicit_dxvk_record(monkeypatch):
    dxvk = dict(type="dxvk", version=RELEASES["dxvk"].version)
    proton = dict(type="vkd3d-proton")
    advance(monkeypatch, "dxvk")
    pair = updates.resolved_components(recipe(proton, dxvk))
    assert pair == updates.resolved_components(recipe(dxvk, proton))
    assert pair["dxvk"]["version"] == dxvk["version"] and not pair["dxvk"]["implicit"]
    advance(monkeypatch, "vkd3d-proton")
    assert [r["action"] for r in updates.check_components(pair)["components"]] == ["review-pin", "rebuild"]


def upstream(monkeypatch, payload):
    opener = Mock()
    opener.open.return_value = io.BytesIO(payload)
    monkeypatch.setattr(updates, "build_opener", lambda *_: opener)
    return opener


def test_online_only_reads_main_catalog_without_changing_future_resolution(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    catalog = json.loads(CATALOG.read_text())
    rows = catalog["dxvk"]
    rows.extend([dict(rows[-1], version="999.9", sha256="a" * 64),
                 dict(rows[-1], version="999.10", sha256="b" * 64)])
    opener = upstream(monkeypatch, json.dumps(catalog).encode())
    original = updates.resolved_components(recipe(dict(type="dxvk")))
    result = updates.check_components(original, online=True)
    assert result["catalog"] == "online" and result["updatesAvailable"]
    row, = result["components"]
    assert row["latest"] == "999.10" and row["action"] == "update-cage-and-rebuild"
    assert original == updates.resolved_components(recipe(dict(type="dxvk")))
    assert not updates.check_components(original)["updatesAvailable"]
    opener.open.assert_called_once()
    request, = opener.open.call_args.args
    assert request.full_url == updates.CATALOG_URL and request.data is None
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("fault", ["size", "duplicate", "missing", "rewrite", "unstable", "bad-sha", "older"])
def test_bad_remote_catalog_never_yields_an_update(monkeypatch, fault):
    catalog = json.loads(CATALOG.read_text())
    rows = catalog["dxvk"]
    if fault == "missing":
        del catalog["dxvk"]
    elif fault == "rewrite":
        rows[-1]["sha256"] = "0" * 64
    else:
        rows.append(dict(rows[-1], version={"unstable": "999.1-rc", "older": "1.0"}.get(fault, "999.1"),
                         sha256="bad" if fault == "bad-sha" else "d" * 64))
    payload = json.dumps(catalog).encode()
    if fault == "size":
        payload += b" " * updates.MAX_BYTES
    if fault == "duplicate":
        payload = b'{"dxvk":[],' + payload[1:]
    upstream(monkeypatch, payload)
    with pytest.raises(ValueError, match="catalog"):
        updates.check_components(updates.resolved_components(recipe(dict(type="dxvk"))), online=True)


def test_no_suggested_downgrades_or_same_version_replacements():
    records = updates.resolved_components(recipe(dict(type="dxvk")))
    records["dxvk"]["sha256"] = "a" * 64
    with pytest.raises(ValueError, match="hash"):
        updates.check_components(records)
    records["dxvk"]["version"] = "999.10"
    report = updates.check_components(records)
    assert not report["updatesAvailable"]
    assert report["components"][0]["action"] == "newer-than-catalog"


def test_non_text_catalog_version_is_rejected():
    with pytest.raises(ValueError, match="stable numeric"):
        updates.version_key(3.2)
