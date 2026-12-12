import hashlib
import json
from pathlib import Path
import subprocess
import tarfile

import pytest

from builder.executor import _write_host_chocolatey_package_evidence
from cage.cli import main
from core.chocolatey.assets.runtime_artifact import MONO_CHOCOLATEY_FILES, extract_prepared_prefix
from core.manifest import Manifest, ManifestError, load_manifest
from core.modules.base import ModuleError
from core.modules.chocolatey import ChocolateyModule, _identity_check
from foundations.service import bind, select
from foundations.producer import acquire
from foundations.mono.producer import plan, record, require_shimgen_authorization, verify_open_shim
from foundations.identity import definitions
from foundations.runner_contracts import promoted_definitions
from tests.test_capability_contract import recipe as native_recipe


def test_explicit_version_preserves_order_and_does_not_change_confirmation():
    module = ChocolateyModule(install={"packages": [
        {"id": "7zip.install", "version": "26.6.0", "sha512": "a" * 128}, "jq",
    ]})
    assert module.package_requests() == [("7zip.install", "26.6.0", "a" * 128), ("jq", None, None)]
    script = module.build()[0].commands[0]
    assert script.index("install_packages 7zip.install --version 26.6.0") < script.index("install_packages jq")
    assert '-y --use-system-powershell' in script
    assert '--allow-unofficial-build' not in script


@pytest.mark.parametrize("entry", [
    {"id": "jq", "version": "[1.0.0,2.0.0)"},
    {"id": "jq", "version": "1.0.0; exit"},
    {"id": "jq", "version": "1.0.0", "sha512": None},
    {"id": "jq", "version": "1.0.0", "sha512": "a" * 64},
])
def test_invalid_exact_spec_is_rejected(entry):
    with pytest.raises(ModuleError):
        ChocolateyModule(install={"packages": [entry]}).validate()


def test_stable_mono_default_preserves_explicit_runner_choices(tmp_path: Path):
    path = tmp_path / "recipe.json"
    target = definitions()[0]["target"]
    recipe = {"schemaVersion": "cage.app/v0", "name": "test", "version": "1",
              "runtime": {"provider": "wine", "version": "11.0"},
              "modules": [{"type": "chocolatey", "install": {"packages": ["jq"]}}]}
    path.write_text(json.dumps(recipe))
    manifest = load_manifest(path)
    stable = next(row for row in promoted_definitions() if row["target"]["family"] == "wine")
    assert select(manifest) == plan(stable)
    with pytest.raises(ManifestError, match="Chocolatey requires"):
        select(manifest, runtime_image=target["image"])
    with pytest.raises(ManifestError, match="Chocolatey requires"):
        select(manifest, default_mono=False)
    assert select(manifest, mono=True)["target"] == target
    assert select(manifest, mono=True)["constructionSha256"] != select(manifest, force=True)["constructionSha256"]
    with pytest.raises(ManifestError):
        select(manifest, mono=True, force=True)
    recipe["runtime"]["image"] = target["image"].split("@")[0] + "@sha256:" + "a" * 64
    path.write_text(json.dumps(recipe))
    with pytest.raises(ManifestError, match="Chocolatey requires"):
        select(load_manifest(path))
    with pytest.raises(ManifestError):
        select(load_manifest(path), mono=True)


def test_mono_plan_does_not_request_a_native_runtime():
    construction = plan(definitions()[0])
    assert not {"framework", "dotnet"} & construction["dependencies"].keys()
    assert "noNativeFramework" in construction["requiredProofs"]


@pytest.mark.parametrize("target", ["flatpak", "appimage"])
def test_native_chocolatey_default_uses_the_explicit_mono_construction(tmp_path, capsys, target):
    raw = native_recipe()
    raw["modules"] = [{"type": "chocolatey", "install": {"packages": [
        {"id": "jq", "version": "1.8.1", "sha512": "a" * 128},
    ]}}]
    path = tmp_path / "native.json"
    path.write_text(json.dumps(raw))
    args = ["build", str(path), "--target", target, "--dry-run",
            "--verified-chocolatey-inputs", "--foundation-offline"]
    assert main(args) == 0
    implicit = json.loads(capsys.readouterr().out)
    raw["runtime"]["foundation"] = "mono-chocolatey"
    path.write_text(json.dumps(raw))
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == implicit


def test_declared_mono_selects_exact_stable_without_legacy_prefix():
    target = next(row["target"] for row in promoted_definitions() if row["target"]["family"] == "wine")
    raw = {"schemaVersion": "cage.app/v0", "name": "beta", "version": "1",
           "runtime": {"provider": "wine", "version": "11.0", "image": target["image"],
                       "foundation": "mono-chocolatey"},
           "modules": [{"type": "chocolatey", "install": {"packages": ["jq"]}}]}
    manifest = Manifest.from_dict(raw)
    assert manifest.modules[0]._runtime_artifact() is None
    assert select(Manifest.from_dict(manifest.to_dict()))["target"] == target
    with pytest.raises(ManifestError, match="cannot be combined"):
        select(manifest, force=True)
    del raw["runtime"]["image"]
    with pytest.raises(ManifestError, match="requires an exact runtime image or digest"):
        select(Manifest.from_dict(raw))
    raw["modules"] = []
    with pytest.raises(ManifestError, match="requires a Chocolatey module"):
        Manifest.from_dict(raw)


def test_shimgen_is_blocked_before_cache_or_podman_without_approval(tmp_path, monkeypatch):
    construction = plan(definitions()[0], legacy=True)
    monkeypatch.setattr("foundations.cache.ensure", lambda *_args, **_kwargs: pytest.fail("cache or Podman reached"))
    with pytest.raises(ManifestError, match="written authorization"):
        bind(None, construction, root=tmp_path / "cache", authorization=None, inputs=None, offline=True, timeout=1)
    assert not (tmp_path / "cache").exists()


def test_shimgen_grant_schema_binds_plan_and_binary_without_executing(tmp_path):
    construction = plan(definitions()[0], legacy=True)
    key = construction["constructionSha256"]
    approved_sha = record("contract.json")["shimgenSha256"]
    path = tmp_path / "mock-grant.json"
    path.write_text(json.dumps({
        "schemaVersion": "cage.mono-shimgen-authorization/v1",
        "operation": "use-shimgen-with-unofficial-chocolatey",
        "constructionSha256": key, "shimgenSha256": approved_sha,
        "reviewReference": "Synthetic unit test record only",
    }))
    require_shimgen_authorization(path, key, shimgen_sha256=approved_sha)
    with pytest.raises(ValueError, match="unmodified ShimGen"):
        require_shimgen_authorization(path, key, shimgen_sha256="0" * 64)
    with pytest.raises(ValueError, match="exact construction"):
        require_shimgen_authorization(path, "0" * 64)


def test_open_shim_cannot_claim_the_proprietary_binary():
    open_plan = plan(definitions()[0])
    legacy_plan = plan(definitions()[0], legacy=True)
    assert open_plan["constructionSha256"] != legacy_plan["constructionSha256"]
    assert open_plan["dependencies"]["chocolatey"] != legacy_plan["dependencies"]["chocolatey"]
    verify_open_shim(record("open-contract.json")["shimgenSha256"])
    with pytest.raises(ValueError, match="Scoop shim provider"):
        verify_open_shim(record("contract.json")["shimgenSha256"])


def test_offline_acquisition_reuses_verified_vendor_blob(tmp_path, monkeypatch):
    payload = b"test-locked-vendor-bytes"
    checksum = hashlib.sha256(payload).hexdigest()
    directory = tmp_path / "vendor-inputs/blobs/sha256"
    directory.mkdir(parents=True)
    (directory / checksum).write_bytes(payload)
    stage = tmp_path / "stage"
    stage.mkdir()
    monkeypatch.setattr("foundations.producer.subprocess.run", lambda *_a, **_kw: pytest.fail("offline network"))
    result = acquire(stage, {"dependencies": {"input": {"filename": "vendor.zip", "sha256": checksum}}},
                     None, offline=True)
    assert result["downloadedBytes"] == 0
    assert (stage / "dependencies/vendor.zip").read_bytes() == payload


def test_unofficial_argument_requires_all_local_hashes(tmp_path):
    files = {name: hashlib.sha256(name.encode()).hexdigest() for name in MONO_CHOCOLATEY_FILES}
    for name in files:
        file = tmp_path / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(name)
    script = _identity_check({"chocolateyFiles": files}) + '\nprintf "%s\\n" "${unofficial[@]}"'
    command = ["bash", "-ec", script]
    environment = {"CFW_CHOCOLATEY_PREFIX_PATH": str(tmp_path / "choco.exe")}
    assert subprocess.check_output(command, env=environment, text=True).strip() == "--allow-unofficial-build"
    (tmp_path / "tools/shimgen.exe").write_text("different")
    rejected = subprocess.run(command, env=environment, capture_output=True)
    assert rejected.returncode == 66 and not rejected.stdout


def test_executable_digest_mismatch_keeps_existing_prefix(tmp_path):
    source = tmp_path / "source"
    drive = source / "drive_c"
    drive.mkdir(parents=True)
    (drive / "choco.exe").write_bytes(b"unverified")
    archive = tmp_path / "prefix.tar.gz"
    with tarfile.open(archive, "w:gz") as contents:
        contents.add(drive, arcname="drive_c")
    prefix = tmp_path / "prefix"
    prefix.mkdir()
    (prefix / "marker").touch()
    with pytest.raises(ValueError, match="digest mismatch"):
        extract_prepared_prefix(archive, prefix, file_digests={"drive_c/choco.exe": "a" * 64})
    assert (prefix / "marker").is_file() and not (prefix / "drive_c").exists()


def test_exact_package_receipt_rejects_wrong_version_even_with_matching_hash(tmp_path):
    package = tmp_path / "prefix/drive_c/ProgramData/chocolatey/lib/jq"
    package.mkdir(parents=True)
    (package / "jq.nupkg").write_bytes(b"example package")
    (package / "jq.nuspec").write_text("<package><metadata><id>jq</id><version>1.8.0</version></metadata></package>")
    spec = {"schemaVersion": "cage.app/v0", "name": "exact", "version": "1",
            "runtime": {"provider": "wine", "version": "11.0"},
            "modules": [{"type": "chocolatey", "packageSource": "https://packages.example.org/",
                         "install": {"packages": [{"id": "jq", "version": "1.8.1",
                                                   "sha512": hashlib.sha512(b"example package").hexdigest()}]}}]}
    assert not _write_host_chocolatey_package_evidence(Manifest.from_dict(spec), tmp_path)
    (package / "jq.nuspec").write_text("<package><metadata><id>jq</id><version>1.8.1</version></metadata></package>")
    assert _write_host_chocolatey_package_evidence(Manifest.from_dict(spec), tmp_path)
