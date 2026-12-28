import json
from pathlib import Path
import runpy
import sys

import pytest

from foundations.identity import definitions
from foundations.mono.qualification import construction_index
from foundations.mono.producer import plan
from foundations.runner_contracts import STABLE_MONO_IMAGE


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/mono-maintenance-selection.py"
select = runpy.run_path(str(SCRIPT))["select"]
prepare_cache = runpy.run_path(str(SCRIPT.with_name("prepare-mono-maintenance-cache.py")))["prepare"]


def audit_for(construction):
    return {"carriers": [{**construction["target"], "mono": {
        "status": "exact-definition-matched", "constructionSha256": construction["constructionSha256"],
    }}]}


def current_plan(family):
    reviewed = construction_index(include_experimental=True)["foundations"]
    current, = (row for row in reviewed if row["target"]["family"] == family)
    return current


@pytest.mark.parametrize("family", ("wine", "wine-staging", "wine-development", "soda", "soda-experimental"))
def test_selects_exact_current_carrier_and_keeps_historical_mode(family):
    original, = (plan(row) for row in definitions() if row["target"]["family"] == family)
    historical = select(family, experimental=True)
    assert historical["mode"] == "historical"
    assert historical["image"] == original["target"]["image"]
    assert historical["constructionSha256"] == original["constructionSha256"]
    current = current_plan(family)
    selected = select(family, audit_for(current), experimental=True)
    assert selected["mode"] == "current-promoted"
    assert selected["image"] == current["target"]["image"]
    assert selected["constructionSha256"] == current["constructionSha256"]
    assert selected["qualification"] == "requires-private-proof-verification"
    with pytest.raises(ValueError, match="no reviewed exact maintenance definition"):
        select(family, audit_for(original), experimental=True)


def test_superseded_promotion_is_rejected_by_audit_and_maintenance(monkeypatch, capsys):
    retired, = construction_index(exact_image=STABLE_MONO_IMAGE)["foundations"]
    target = retired["target"]
    script = SCRIPT.with_name("audit-promoted-mono.py")
    monkeypatch.setenv("GH_REPO", "Pelagians/Cage")
    monkeypatch.setattr(sys, "argv", [str(script), "--family", "wine"])
    monkeypatch.setattr("runtime.release_publish.registry_manifest", lambda reference: (
        target["image"].split("@")[1], {"config": {"digest": target["configId"]}},
    ))
    monkeypatch.setattr("subprocess.check_output", lambda *args, **kwargs: json.dumps({
        "os": "linux", "architecture": "amd64",
        "config": {"Labels": {"org.pelagian.cage.session-contract": target["sessionContract"]}},
    }))
    runpy.run_path(str(script), run_name="__main__")
    carrier, = json.loads(capsys.readouterr().out)["carriers"]
    assert carrier["image"] == target["image"]
    assert carrier["mono"]["status"] == "no-exact-construction-definition"
    # Even a previous successful audit cannot re-admit this exact image.
    with pytest.raises(ValueError, match="no reviewed exact maintenance definition"):
        select("wine", audit_for(retired))


@pytest.mark.parametrize("fault", (
    "image", "configId", "version", "sessionContract", "platform", "constructionSha256", "status",
))
def test_does_not_fall_back_to_historical_on_unreviewed_change(fault):
    audit = audit_for(current_plan("wine"))
    row = audit["carriers"][0]
    if fault in row["mono"]:
        row = row["mono"]
    row[fault] += "-changed"
    with pytest.raises(ValueError, match="no reviewed exact maintenance definition"):
        select("wine", audit)


def test_null_audit_cannot_request_historical_mode(tmp_path, monkeypatch, capsys):
    audit = tmp_path / "audit.json"
    audit.write_text("null")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "wine", "--audit", str(audit)])
    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert error.value.code == 1
    assert "expected a carrier audit object" in capsys.readouterr().err


def test_experimental_must_be_enabled_even_for_historical_mode():
    with pytest.raises(ValueError, match="requires explicit opt-in"):
        select("soda-experimental")
    with pytest.raises(ValueError, match="requires explicit opt-in"):
        select("soda-experimental", audit_for(current_plan("soda-experimental")))


def test_recovery_retains_damaged_cache_without_reusing_it(tmp_path):
    requested = current_plan("wine")
    index = {"foundations": [requested]}
    key = requested["constructionSha256"]
    entry = tmp_path / key
    entry.mkdir(mode=0o700)
    damaged = entry / "foundation-manifest.json"
    damaged.write_text("interrupted receipt")

    observed = prepare_cache(index, tmp_path, key)

    assert observed["status"] == "retained-damaged"
    assert Path(observed["retained"], damaged.name).read_text() == "interrupted receipt"
    assert not entry.exists()
    assert prepare_cache(index, tmp_path, key)["status"] == "missing"


def test_cache_recovery_will_not_move_an_unreviewed_entry(tmp_path):
    requested = current_plan("wine")
    key = requested["constructionSha256"]
    entry = tmp_path / key
    entry.mkdir(mode=0o700)
    requested["runnerFilesSha256"] = "0" * 64
    with pytest.raises(ValueError, match="installed exact Mono construction"):
        prepare_cache({"foundations": [requested]}, tmp_path, key)
    assert entry.is_dir()
