import hashlib
import json
from pathlib import Path
import subprocess
import tarfile
from zipfile import ZipFile

import pytest

from builder.executor import _write_host_chocolatey_package_evidence
from cage.cli import main
from core.chocolatey.assets.runtime_artifact import MONO_CHOCOLATEY_FILES, extract_prepared_prefix
from core.manifest import Manifest, ManifestError, load_manifest
from core.modules.base import ModuleError
from core.modules.chocolatey import ChocolateyModule, _identity_check
from foundations.service import bind, select
from foundations.producer import acquire
from foundations.mono.producer import plan, record, verify_open_shim
from foundations.identity import definitions
from foundations.runner_contracts import STABLE_MONO_IMAGE, promoted_definitions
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
    stable = next(row for row in promoted_definitions() if row["target"]["image"] == STABLE_MONO_IMAGE)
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


def test_historical_mono_construction_is_not_admitted_to_the_producer(tmp_path, monkeypatch):
    construction = {**plan(definitions()[0]), "implementation": "cage.mono-chocolatey/v1"}
    monkeypatch.setattr("foundations.cache.ensure", lambda *_args, **_kwargs: pytest.fail("cache or Podman reached"))
    with pytest.raises(ManifestError, match="unsupported foundation construction"):
        bind(None, construction, root=tmp_path / "cache", authorization=None, inputs=None, offline=True, timeout=1)
    assert not (tmp_path / "cache").exists()


def test_open_shim_cannot_claim_the_proprietary_binary():
    verify_open_shim(record("contract.json")["shimgenSha256"])
    with pytest.raises(ValueError, match="Scoop shim provider"):
        verify_open_shim("ab4b626415b1eaa9eec94fca82a40bd882e7e9213191daf07c847bfa383686f7")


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
    environment = {"CAGE_CHOCOLATEY_PREFIX_PATH": str(tmp_path / "choco.exe")}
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


def test_shared_cli_preparation_preserves_offline_and_stages_wrappers(tmp_path, monkeypatch):
    from foundations.mono import producer

    out = tmp_path / "output"
    (out / "tools").mkdir(parents=True)
    (out / "tools/shimgen.exe").write_bytes(b"probe")
    monkeypatch.setattr(producer, "extract_archive", lambda source, target: target.mkdir())
    monkeypatch.setattr(producer, "build_open_shim", lambda *a, **kw: "test-shim")
    monkeypatch.setattr(producer, "verify_open_shim", lambda value: None)

    def compile_cli(stage, *, offline, timeout, shim, metrics):
        assert offline and timeout == 60 and shim == "test-shim"
        return out

    monkeypatch.setattr(producer, "build_cli", compile_cli)
    metrics = {}
    producer.prepare_cli(tmp_path, plan(definitions()[0]), offline=True, timeout=60, metrics=metrics)
    assert not (tmp_path / "source").exists()
    assert all(metrics[key] >= 0 for key in ("inputExtractionSeconds", "shimConstructionSeconds", "compileSeconds"))
    assert (tmp_path / "synchro.py").is_file()
    assert (tmp_path / "cli/tools/shimgen.exe").read_bytes() == b"probe"


def test_cli_rejects_shimgen_in_vendor_helpers(tmp_path):
    from foundations.mono import producer

    definition = plan(definitions()[0])
    inputs = tmp_path / "dependencies"
    inputs.mkdir()
    for key, member in (("powershell", "pwsh.exe"), ("chocolatey", "tools/nested/ShimGen.EXE")):
        with ZipFile(inputs / definition["dependencies"][key]["filename"], "w") as archive:
            archive.writestr(member, b"fixture")
    with pytest.raises(ValueError, match="vendor-chocolatey contains an excluded ShimGen payload"):
        producer.prepare_cli(tmp_path, definition, offline=True, timeout=60, metrics={})


@pytest.mark.parametrize("member", ["ShimGen.Exe", "SHIMGEN.License.txt"])
def test_source_xdt_rejects_shimgen_before_patching(tmp_path, member):
    from foundations.mono import source_xdt

    lock = record("source-xdt-chain-lock.json")
    for name, path in (("nuget", "client/NuGet.sln"), ("chocolatey", f"src/tools/{member}")):
        spec = lock["sources"][name]
        source = tmp_path / spec["file"]
        with ZipFile(source, "w") as archive:
            archive.writestr(path, b"fixture")
        spec["sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="chocolatey contains an excluded ShimGen payload"):
        source_xdt.prepare(tmp_path, tmp_path / "work", lock, tmp_path / "shim")


def test_source_sdk_requires_exact_rootless_image_and_never_pulls_offline(monkeypatch):
    from foundations.mono import source_xdt

    sdk = json.loads(source_xdt.RECIPE.read_bytes())["sdk"]
    image = dict(Digest=sdk["image"].split("@")[1], Id="sha256:" + sdk["config"], Os="linux", Architecture="amd64")

    def podman(command, *args, **kwargs):
        if command == "info":
            return "true"
        assert command == "image" and args == ("inspect", sdk["image"])
        if not image:
            raise ValueError("absent SDK")
        return json.dumps([image])

    monkeypatch.setattr(source_xdt, "_podman", podman)
    source_xdt.ensure_sdk(sdk)
    image["Architecture"] = "arm64"
    with pytest.raises(ValueError, match="immutable"):
        source_xdt.ensure_sdk(sdk)
    image.clear()
    with pytest.raises(ValueError, match="absent"):
        source_xdt.ensure_sdk(sdk)
    monkeypatch.setattr(source_xdt, "_podman", lambda *_: "false")
    with pytest.raises(ValueError, match="rootless"):
        source_xdt.ensure_sdk(sdk)
