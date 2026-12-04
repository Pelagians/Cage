import json
from unittest.mock import patch

import pytest

from runtime.catalog import resolve_catalog_version
from runtime.release_discovery import discover


def test_discovery_records_peeled_revisions_in_numeric_order():
    tags = (f"{'a' * 40}\trefs/tags/wine-11.9\n"
            f"{'b' * 40}\trefs/tags/wine-11.23\n"
            f"{'c' * 40}\trefs/tags/wine-11.23^{{}}\n"
            f"{'d' * 40}\trefs/tags/wine-12.0\n")
    with patch("runtime.release_discovery.subprocess.check_output", return_value=tags):
        result = discover(family="wine-development", limit=2)
    assert [row["version"] for row in result["candidates"]] == ["11.23", "11.9"]
    row = result["candidates"][0]
    assert row["tagObject"] == "b" * 40
    assert row["sourceRevision"] == "c" * 40
    assert set(row["capabilities"].values()) == {"NOT TESTED"}
    assert resolve_catalog_version("wine", "11.23") is None
    assert resolve_catalog_version("wine", "default").version == "11.0"


def test_discovery_rejects_moved_and_deleted_tags(tmp_path):
    path = tmp_path / "previous.json"
    line = f"{'a' * 40}\trefs/tags/soda-11.0-12\n"
    with patch("runtime.release_discovery.subprocess.check_output", return_value=line):
        path.write_text(json.dumps(discover(family="soda")))
    with patch("runtime.release_discovery.subprocess.check_output", return_value=line.replace("a" * 40, "b" * 40)):
        with pytest.raises(ValueError, match="tag identity changed"):
            discover(family="soda", previous=path)
    with patch("runtime.release_discovery.subprocess.check_output", return_value=""):
        with pytest.raises(ValueError, match="tag disappeared"):
            discover(family="soda", previous=path)
