from pathlib import Path
import runpy

import pytest

from foundations.mono.qualification import construction_index
from foundations.mono.producer import plan
from foundations.runner_contracts import promoted_definitions


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/mono-maintenance-selection.py"
select = runpy.run_path(str(SCRIPT))["select"]


def audit_for(construction):
    return {"carriers": [{**construction["target"], "mono": {
        "status": "exact-definition-matched", "constructionSha256": construction["constructionSha256"],
    }}]}


@pytest.mark.parametrize("family", ("wine", "wine-staging", "wine-development", "soda", "soda-experimental"))
def test_selects_exact_current_carrier_and_keeps_historical_mode(family):
    historical = select(family, experimental=True)
    if family == "wine-staging":
        current = next(row for row in construction_index()["foundations"] if row["target"]["family"] == family)
    else:
        current = plan(next(row for row in promoted_definitions() if row["target"]["family"] == family))
    selected = select(family, audit_for(current), experimental=True)
    assert selected["constructionSha256"] == current["constructionSha256"]
    assert selected["qualification"] == "requires-private-proof-verification"
    assert (selected["image"] == historical["image"]) == (family == "wine-staging")


@pytest.mark.parametrize("fault", ("unknown", "config", "lock"))
def test_does_not_fall_back_to_historical_on_unreviewed_change(fault):
    audit = audit_for(plan(promoted_definitions()[0]))
    row = audit["carriers"][0]
    if fault == "unknown":
        row["image"] = row["image"].split("@")[0] + "@sha256:" + "a" * 64
    elif fault == "config":
        row["configId"] = "sha256:" + "b" * 64
    else:
        row["mono"]["constructionSha256"] = "c" * 64
    with pytest.raises(ValueError, match="no reviewed exact maintenance definition"):
        select("wine", audit)


def test_experimental_must_be_enabled_even_for_historical_mode():
    with pytest.raises(ValueError, match="requires explicit opt-in"):
        select("soda-experimental")
