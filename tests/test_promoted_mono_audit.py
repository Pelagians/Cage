"""Promoted OCI identities cannot inherit a different carrier's Mono key."""

from pathlib import Path
import runpy

import pytest

from foundations.mono.qualification import construction_index


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/audit-promoted-mono.py"
classify = runpy.run_path(str(SCRIPT))["classify"]


@pytest.mark.parametrize("field", ["image", "configId", "version", "sessionContract"])
def test_same_family_with_different_exact_carrier_cannot_match(field):
    plans = construction_index()["foundations"]
    plan = next(row for row in plans if row["target"]["family"] == "wine-staging")
    target = plan["target"]
    fields = ("image", "configId", "version", "sessionContract")
    actual = [target[key] for key in fields]
    matched = classify(plans, target["family"], *actual)
    assert matched["status"] == "exact-definition-matched"
    assert matched["constructionSha256"] == plan["constructionSha256"]
    actual[fields.index(field)] = target[field] + "-changed"
    assert classify(plans, target["family"], *actual) == {"status": "no-exact-construction-definition"}
