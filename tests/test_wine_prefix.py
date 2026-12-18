import os

import pytest

from artifact.bundle import create_bundle
from artifact.inspection import verify_bundle
from builder.pipeline import generate_build_script
from core.manifest import Manifest
from core.wine_prefix import registry_architecture
from tests.bundle_fixtures import materialize_runnable_prefix


def recipe():
    return Manifest.from_dict({"schemaVersion": "cage.app/v0", "name": "registry-test", "version": "1",
                               "runtime": {"provider": "wine", "version": "11.0"},
                               "compatibility": {"arch": "win64"},
                               "launch": {"entrypoint": "C:/windows/notepad.exe"}})


def test_owned_prefix_drains_before_copy_without_forced_shutdown():
    script = generate_build_script(recipe(), settle_prefix=True)
    assert script.index("wineserver -w") < script.index("build/wine_prefix.py") < script.index('cp -a "$WINEPREFIX/."')
    assert "wineserver -k" not in script


def test_incomplete_prefix_cannot_be_reopened(tmp_path):
    manifest = recipe()
    bundle = create_bundle(manifest, tmp_path, dry_run=True)
    materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
    assert verify_bundle(bundle)["runnable"]
    hive = bundle / "prefix/user.reg"
    hive.write_text("WINE REGISTRY Version 2\n\n#arch=win32\n")
    result = verify_bundle(bundle)
    assert not result["runnable"]
    assert any(check["id"] == "wine-prefix-registry" and not check["ok"]
               for check in result["runnabilityChecks"])
    hive.unlink()
    assert not verify_bundle(bundle)["runnable"]
    os.mkfifo(hive)
    with pytest.raises(ValueError, match="regular file"):
        registry_architecture(bundle / "prefix", "win64")
