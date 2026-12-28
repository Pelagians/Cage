from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from unittest.mock import ANY, Mock

import pytest

from foundations import identity
from foundations.runner_contracts import current_definitions


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/qualify-management.py"


@pytest.fixture
def management(monkeypatch):
    spec = spec_from_file_location("qualify_management", SCRIPT)
    script = module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script.producer, "ensure_runner_image", Mock())
    monkeypatch.setattr(script.producer, "runner_preflight", Mock(return_value=((), {})))
    script.mono = Mock()
    script.powershell = Mock()
    return script


@pytest.mark.parametrize("family", ["wine", "wine-staging", "wine-development", "soda", "soda-experimental"])
def test_management_selects_current_runner(management, family, monkeypatch, capsys):
    plan, = (row for row in current_definitions() if row["target"]["family"] == family)
    target = plan["target"]
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), family, "mono"])
    management.main()
    management.producer.ensure_runner_image.assert_called_once_with(target, offline=False)
    management.mono.assert_called_once_with(ANY, plan, native=False)
    output = capsys.readouterr().out
    assert target["image"] in output and target["configId"] in output


def test_native_management_uses_stable_template_without_oci_runner(management, monkeypatch):
    plan, = (row for row in identity.definitions() if row["target"]["family"] == "wine")
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "wine", "native-mono"])
    management.main()
    management.producer.ensure_runner_image.assert_not_called()
    management.mono.assert_called_once_with(ANY, plan, native=True)


@pytest.mark.parametrize("family", ["wine-development", "soda-experimental"])
def test_additional_families_are_mono_only(management, family, monkeypatch):
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), family, "powershell"])
    with pytest.raises(SystemExit):
        management.main()
    management.producer.ensure_runner_image.assert_not_called()
