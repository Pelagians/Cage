import hashlib
import json
import subprocess
from zipfile import ZipFile

import pytest

from artifact.desktop import desktop_target, validate_desktop_recipe
from artifact.inspection import _native_mono_receipt
from builder.desktop_mono import native_plan, render, stage_feed
from core.manifest import Manifest
from foundations.desktop_mono import native_construction
from foundations.mono.producer import record
from runtime.desktop_launch import DesktopError, digest_json, plan_identity
from tests.test_capability_contract import recipe


def desktop_mono_recipe(version="1.2.3", pin="a" * 128):
    raw = recipe()
    raw.pop("sources")
    raw["desktop"].pop("updates", None)
    raw["modules"] = [{"type": "chocolatey", "install": {
        "runtimeArtifact": None, "packages": [{"id": "test", "version": version, "sha512": pin}],
    }}]
    return raw


def test_native_mono_opt_in_compiles_no_oci_seed_operation():
    manifest = Manifest.from_dict(desktop_mono_recipe())
    with pytest.raises(DesktopError, match="cannot qualify module chocolatey"):
        validate_desktop_recipe(manifest)
    assert validate_desktop_recipe(manifest, mono=True) == desktop_target()
    plan = native_plan(manifest, files={"choco.exe": "0" * 64})
    assert not any(op["phase"] == "prefix-seed" for op in plan)
    script = render(plan)
    assert "Adopt verified native Mono prefix once" in script
    assert "--allow-unofficial-build" in script
    assert "CAGE_CHOCOLATEY_VERIFIED_FEED" in script
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)


def test_offline_feed_rejects_missing_or_changed_packages(tmp_path):
    supplied = tmp_path / "supplied"
    supplied.mkdir()
    package = supplied / "test.1.2.3.nupkg"
    with ZipFile(package, "w") as archive:
        archive.writestr("test.nuspec", "<package><metadata><id>test</id><version>1.2.3</version></metadata></package>")
    checksum = hashlib.sha512(package.read_bytes()).hexdigest()
    manifest = Manifest.from_dict(desktop_mono_recipe(pin=checksum))
    receipt = stage_feed(manifest, supplied, tmp_path / "verified")
    assert receipt["packages"]["test"]["receipt"]["packageHash"] == checksum
    package.write_bytes(b"changed")
    with pytest.raises(DesktopError, match="SHA-512 mismatch"):
        stage_feed(manifest, supplied, tmp_path / "changed")
    package.unlink()
    with pytest.raises(DesktopError, match="No such file"):
        stage_feed(manifest, supplied, tmp_path / "missing")


def test_foundation_identity_distinguishes_export_formats():
    target = desktop_target()
    flatpak = native_construction(target, "flatpak", {}, {})
    appimage = native_construction(target, "appimage", {}, {})
    assert digest_json(flatpak) != digest_json(appimage)
    with pytest.raises(DesktopError, match="pinned x86_64"):
        native_construction({**target, "sdkCommit": "x"}, "flatpak", {}, {})


def test_managed_state_does_not_adopt_a_different_foundation():
    plan = {
        "state": {"managerVersion": 2},
        "desktop": {"id": "io.github.Pelagians.Cage.Mono"},
        "target": desktop_target(),
        "launch": {"entrypoint": "C:/app.exe"},
        "seedDigest": "c" * 64,
    }
    old = plan_identity(plan)
    native = plan_identity({**plan, "foundation": {"construction": {"constructionSha256": "a" * 64}}})
    changed = plan_identity({**plan, "foundation": {"construction": {"constructionSha256": "b" * 64}}})
    assert len({entry["contractDigest"] for entry in (old, native, changed)}) == 3


def test_native_proof_refuses_different_runtime_even_with_recomputed_digest(tmp_path):
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    feed = metadata / "chocolatey-verified-inputs.json"
    feed.write_bytes(b"{}")
    target = desktop_target()
    construction = native_construction(target, "flatpak", {}, {})
    proofs = dict.fromkeys(record("open-contract.json")["requiredProofs"], True)

    def write_receipt():
        foundation = {
            "construction": {**construction, "constructionSha256": digest_json(construction)},
            "proofs": proofs, "seedDigest": "b" * 64,
            "feedSha256": hashlib.sha256(feed.read_bytes()).hexdigest(),
        }
        (metadata / "desktop-build.json").write_text(json.dumps({
            "target": target, "runtimeEvidence": {"foundation": foundation},
        }))

    write_receipt()
    assert _native_mono_receipt(tmp_path)
    target["baseCommit"] = "a" * 64
    write_receipt()
    assert _native_mono_receipt(tmp_path) is None
