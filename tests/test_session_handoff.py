from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path
import socket

import pytest

from runtime.container_init import _read_display


ASSETS = Path(__file__).resolve().parents[1] / "core/chocolatey/assets"


def asset(name):
    spec = spec_from_file_location(name, ASSETS / f"{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_display_selection_refuses_ambiguity_and_links(tmp_path):
    helper = asset("build-session")
    assert helper.select_display({}, tmp_path) is None
    with socket.socket(socket.AF_UNIX) as one, socket.socket(socket.AF_UNIX) as two:
        one.bind(str(tmp_path / "X23"))
        (tmp_path / "X22").symlink_to("X23")
        assert helper.select_display({"DISPLAY": ":22"}, tmp_path) == ":23"
        two.bind(str(tmp_path / "X24"))
        with pytest.raises(ValueError, match="ambiguous"):
            helper.select_display({}, tmp_path)
        assert helper.select_display({"DISPLAY": ":24.0"}, tmp_path) == ":24.0"


def test_proxy_aliases_preserve_unrelated_linux_keys_and_hide_values():
    helper = asset("windows-environment")
    source = {"NO_PROXY": "same", "no_proxy": "same", "HTTP_PROXY": "same", "http_proxy": "same",
              "CAGE_TEST_LINUX": "one", "cage_test_linux": "two"}
    assert helper.unsets(source) == "unset -v -- HTTP_PROXY\nunset -v -- no_proxy"
    assert source["no_proxy"] == "same"
    source["no_proxy"] = "credential"
    with pytest.raises(ValueError, match="conflicting Windows proxy aliases") as error:
        helper.unsets(source)
    assert "credential" not in str(error.value)


def test_displayfd_requires_newline_and_has_a_deadline():
    read, write = os.pipe()
    try:
        os.write(write, b"23")
        with pytest.raises(RuntimeError, match="timed out"):
            _read_display(read, timeout=0.02)
        os.write(write, b"24\n")
        assert _read_display(read) == ":24"
    finally:
        os.close(read)
        os.close(write)
