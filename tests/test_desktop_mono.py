import hashlib
import json
import subprocess
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import pytest

from artifact.desktop import desktop_target, validate_desktop_recipe
from artifact.inspection import _native_mono_receipt
from builder.desktop_mono import native_plan, render, stage_feed
from cage.cli import main
from core.manifest import Manifest
from foundations.desktop_mono import native_construction, target_commits, verify_construction
from runtime.desktop_launch import DesktopError, digest_json, plan_identity
from tests.test_capability_contract import recipe


def desktop_mono_recipe(version="1.2.3", pin="a" * 128):
    raw = recipe()
    raw.pop("sources", None)
    raw["desktop"].pop("updates", None)
    raw["modules"] = [{"type": "chocolatey", "install": {
        "runtimeArtifact": None, "packages": [{"id": "test", "version": version, "sha512": pin}],
    }}]
    return raw


def test_native_mono_opt_in_compiles_no_oci_seed_operation():
    manifest = Manifest.from_dict(desktop_mono_recipe())
    with pytest.raises(DesktopError, match="do not support module chocolatey"):
        validate_desktop_recipe(manifest)
    assert validate_desktop_recipe(manifest, mono=True) == desktop_target()
    with patch("core.modules.chocolatey._record_command", side_effect=AssertionError("OCI profile")):
        plan = native_plan(manifest, files={"choco.exe": "0" * 64})
    # 0eaac24 bound the complete operations, including individual template hashes.
    # Identical rendered shell alone is insufficient for generation reuse.
    assert digest_json(plan) == "a11cfadaf36596cd5a5e64c48a12fc83df42ef953ee64ac2acb8a071e738b897"
    assert not any(op["phase"] == "prefix-seed" for op in plan)
    script = render(plan)
    assert "Adopt verified native Mono prefix once" in script
    assert "--allow-unofficial-build" in script
    assert "0" * 64 + "  choco.exe" in script
    assert "allow-unofficial-build" not in render(native_plan(manifest))
    assert "CAGE_CHOCOLATEY_VERIFIED_FEED" in script
    subprocess.run(["bash", "-n"], input=script, text=True, check=True)


@pytest.mark.parametrize("early", [True, False])
def test_native_bundle_records_only_the_rendered_plan(tmp_path, early):
    from artifact.inspection import inspect_bundle
    from builder.flatpak import build_flatpak_bundle

    manifest = Manifest.from_dict(desktop_mono_recipe())
    foundation = dict(constructionSha256="a" * 64, seedDigest="b" * 64)
    stop = DesktopError("stopped before Wine")
    with (patch("builder.flatpak.ensure_target", return_value={}),
          patch("builder.flatpak.initialize_flatpak", side_effect=stop if early else None),
          patch("builder.desktop_mono.stage_feed", return_value={}),
          patch("foundations.desktop_cache.ensure", return_value=(tmp_path, foundation, {})),
          patch("builder.desktop_mono.stage_seed", return_value={"choco.exe": "0" * 64}),
          patch("core.modules.chocolatey._record_command", return_value="true") as oci,
          patch("builder.flatpak.run_flatpak", side_effect=stop),
          pytest.raises(DesktopError, match="stopped before Wine")):
        build_flatpak_bundle(manifest, tmp_path / "out", workspace=tmp_path, store=tmp_path, mono_inputs={})
    bundle, = (tmp_path / "out").iterdir()
    metadata = bundle / "metadata"
    status = inspect_bundle(bundle)["build"]["status"]
    assert status["state"] == "build-failed" and status["error"] == str(stop)
    assert (metadata / "execution-target.json").exists()
    oci.assert_not_called()
    if early:
        assert json.loads((metadata / "step-evidence.json").read_text())["steps"] == []
        return
    plan = json.loads((bundle / "build/build-plan.json").read_text())["phases"]
    assert (bundle / "build/run.sh").read_text() == render(plan)
    operations = json.loads((metadata / "provenance.json").read_text())["operations"]
    assert [op["id"] for op in operations] == [op["id"] for op in plan]
    phases = json.loads((metadata / "graph.json").read_text())["nodes"]
    assert [n["id"] for n in phases if n["kind"] == "build-phase"] == ["phase:" + op["id"] for op in plan]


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
    flatpak = native_construction(target, "flatpak")
    appimage = native_construction(target, "appimage")
    assert digest_json(flatpak) != digest_json(appimage)
    with pytest.raises(DesktopError, match="pinned x86_64"):
        native_construction({**target, "sdkCommit": "x"}, "flatpak")


def test_producer_uses_the_recorded_native_dependencies(tmp_path, monkeypatch):
    from foundations import desktop_mono

    monkeypatch.setenv("DISPLAY", ":1")
    target = desktop_target()
    work = tmp_path / "work"
    observation = "\n".join(desktop_mono.approved_observation(target))
    with (patch.object(desktop_mono, "_components", wraps=desktop_mono._components) as components,
          patch.object(desktop_mono, "initialize_flatpak"),
          patch.object(desktop_mono, "run_flatpak", return_value=observation),
          patch.object(desktop_mono, "acquire", return_value={}) as acquire,
          patch.object(desktop_mono.producer, "prepare_cli", side_effect=DesktopError("stop before Wine")) as prepare,
          pytest.raises(DesktopError, match="stop before Wine")):
        desktop_mono.construct(work, tmp_path, None, offline=True, timeout=30, commits=target_commits(target))
    components.assert_called_once_with()
    recorded = json.loads((work / "construction.json").read_text())
    assert recorded.pop("constructionSha256") == digest_json(recorded)
    assert acquire.call_args.args[1] == prepare.call_args.args[1] == recorded


# Both beta and the pre-renderer PR revisions used this exact builder/desktop_mono.py.
ORIGINAL_CONSUMER = "8023675dc98282c9c87890dd3c757b06812bfcf1361e631f4d7edb310df20360"


@pytest.mark.parametrize("format", ["flatpak", "appimage"])
@pytest.mark.parametrize("wayland", [False, True])
def test_beta_mono_receipts_are_verifiable_but_never_used_for_new_builds(format, wayland):
    target = json.loads((Path(__file__).parents[1] / "runtime/legacy/desktop-wine-11.0.json").read_text())
    if wayland:
        target.update(graphics="wayland", id=target["id"] + "-wayland")
    with pytest.raises(DesktopError, match="pinned x86_64"):
        native_construction(target, format)
    # Reconstruct dcdf1e4's sealed definition, including the original loader observations.
    definition = native_construction(desktop_target(), format)
    definition.update(target=target, targetCommits=target_commits(target))
    definition["componentLocks"].update(
        nativeConsumerSha256=ORIGINAL_CONSUMER,
        # The sealed beta used the original deflated smoke package.
        sharedSourceSha256="50e0b9e4133715c689a31f5929c9401279fa18332e5f0473522e62e002075bcc",
        nativeProducerSha256="3f2aac9e78d70f0d5979a3408660cd48dbff5b9a45b5f316903baf80ec68e454",
        nativeBuilderSha256="1dd50aaf99f10ca95d1f21369cb9b9a2ca22492554abe1066ba3fe6dec9afbd6",
    )
    original = {
        "/app/bin/wine": "d7db4e6a03a514bbcc4b56162349579a6ddc28207c170174d5df45d6a0a88d8b",
        "/app/bin/wineserver": "d22c9dd9e17d4a5685ae6347f02681859ce5475786c74023405de76da834fabe",
        "/app/lib/wine/x86_64-unix/ntdll.so": "612861435ec6b8efc7c06fb77305a179f03e832c1ed7cb5669fa00bb09819b56",
    }
    for i, line in enumerate(definition["loaderInventory"]):
        path = line.split()[-1]
        if path in original:
            definition["loaderInventory"][i] = line.replace(line.split()[-2], original[path])
    record = dict(definition, constructionSha256=digest_json(definition))
    assert verify_construction(record, target, format) == definition
    with pytest.raises(DesktopError):
        verify_construction(record, desktop_target(), format)
    definition["loaderInventory"].pop()
    with pytest.raises(DesktopError):
        verify_construction(dict(definition, constructionSha256=digest_json(definition)), target, format)


@pytest.mark.parametrize("declarative", [False, True])
def test_native_mono_dry_run_reports_the_exact_format_and_graphics_key(tmp_path, capsys, declarative):
    raw = desktop_mono_recipe()
    if declarative:
        raw["runtime"]["foundation"] = "mono-chocolatey"
        del raw["modules"][0]["install"]["runtimeArtifact"]
    raw["runtime"]["wineGraphics"] = "wayland"
    raw["permissions"]["requests"] = [{
        "id": "display", "kind": "display", "backend": "wayland", "reason": "Test Wayland", "required": True,
    }]
    manifest = tmp_path / "wayland.json"
    manifest.write_text(json.dumps(raw))
    if declarative:
        assert main(["inspect", str(manifest)]) == 0
        inspected = json.loads(capsys.readouterr().out)
        assert inspected["runtime"]["foundation"] == "mono-chocolatey"
        assert "resolvedRuntime" not in inspected
    for format in ("flatpak", "appimage"):
        assert main(["build", str(manifest), "--target", format, *([] if declarative else ["--mono-foundation"]),
                     "--verified-chocolatey-inputs", "--foundation-offline", "--dry-run"]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["target"]["graphics"] == "wayland"
        assert result["foundation"] == {
            "format": format, "constructionSha256": digest_json(native_construction(result["target"], format)),
        }


def test_reviewed_lock_change_selects_a_new_key(monkeypatch):
    from foundations import desktop_mono

    target = desktop_target()
    before = native_construction(target, "flatpak")
    changed = desktop_mono._components()
    changed["dependencies"]["mono"] = {**changed["dependencies"]["mono"], "sha256": "a" * 64}
    changed["dependencyLockSha256"] = "b" * 64
    monkeypatch.setattr(desktop_mono, "_components", lambda: changed)
    after = native_construction(target, "flatpak")
    assert digest_json(before) != digest_json(after)
    with pytest.raises(DesktopError, match="not an approved exact definition"):
        verify_construction({**before, "constructionSha256": digest_json(before)}, target, "flatpak")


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


@pytest.mark.parametrize("fault", ["empty", "missing", "extra", "modified", "producer", "consumer",
                                  "platform", "sdk", "loader", "format", "graphics", "oci"])
def test_native_definition_rejects_recomputed_unapproved_inputs(fault):
    target = desktop_target()
    value = deepcopy(native_construction(target, "flatpak"))
    if fault == "empty":
        value["componentLocks"] = {}
    elif fault == "missing":
        del value["dependencies"]["mono"]
    elif fault == "extra":
        value["dependencies"]["unapproved"] = {}
    elif fault == "modified":
        value["dependencies"]["mono"]["sha256"] = "a" * 64
    elif fault in ("producer", "consumer"):
        key = "nativeProducerSha256" if fault == "producer" else "consumerContractSha256"
        value["componentLocks"][key] = "a" * 64
    elif fault in ("platform", "sdk"):
        value["target"][fault + "Commit"] = "a" * 64
    elif fault == "loader":
        value["loaderInventory"][0] = "wine-version different"
    elif fault == "format":
        value["format"] = "appimage"
    elif fault == "graphics":
        value["target"]["graphics"] = "wayland"
    else:
        value["target"]["image"] = "example.invalid/wine@sha256:" + "a" * 64
    with pytest.raises(DesktopError, match="not an approved exact definition"):
        verify_construction({**value, "constructionSha256": digest_json(value)}, target, "flatpak")


@pytest.mark.parametrize("fault", ["inventory", "escaped-path", "proof", "feed", "package", "source-xdt"])
def test_native_bundle_receipt_rejects_changed_evidence(tmp_path, fault):
    metadata = tmp_path / "metadata"
    metadata.mkdir()
    (tmp_path / "build").mkdir()
    script = tmp_path / "build/run.sh"
    script.write_text("true\n")
    recipe = desktop_mono_recipe()
    (tmp_path / "manifest.cage.json").write_text(json.dumps(recipe))
    feed = metadata / "chocolatey-verified-inputs.json"
    feed_record = {"schemaVersion": "cage.chocolatey-verified-inputs/v1",
                   "source": "https://community.chocolatey.org/api/v2/",
                   "packages": {"test": {"filename": "test.1.2.3.nupkg", "authority": "recipe-pinned-sha512",
                                          "receipt": {"version": "1.2.3", "packageHashAlgorithm": "SHA512",
                                                      "packageHash": "a" * 128}}}}
    feed.write_text(json.dumps(feed_record))
    packages = metadata / "chocolatey-package-evidence.json"
    packages.write_text("{}")
    target = desktop_target()
    construction = native_construction(target, "flatpak")
    contract = construction["componentLocks"]["openShimContract"]
    proofs = dict.fromkeys(contract["requiredProofs"], True)
    inventory = [{"path": path, "type": "directory", "mode": 0o755} for path in (
        "drive_c", "drive_c/ProgramData", "drive_c/ProgramData/chocolatey", "drive_c/ProgramData/chocolatey/tools", "dosdevices",
    )]
    inventory += [{"path": "dosdevices/c:", "type": "symlink", "mode": 0o777, "target": "../drive_c"}]
    inventory += [{"path": f"{name}.reg", "type": "file", "mode": 0o644, "bytes": 1, "sha256": "a" * 64}
                  for name in ("system", "user")]
    files = {"choco.exe": "a" * 64, "tools/shimgen.exe": contract["shimgenSha256"],
             **construction["componentLocks"]["sourceXdt"]["assemblies"]}
    inventory += [{"path": "drive_c/ProgramData/chocolatey/" + name, "type": "file", "sha256": sha, "mode": 0o644, "bytes": 1}
                  for name, sha in files.items()]
    producer = {"schemaVersion": "cage.desktop-mono-seed/v2", "status": "producer-passed",
                "proofs": proofs, "constructionSha256": digest_json(construction),
                "inventory": inventory, "seedDigest": digest_json(inventory),
                "observedLoaderInventory": construction["loaderInventory"],
                "targetCommits": construction["targetCommits"]}
    seed = metadata / "native-mono-seed.json"

    def write_receipt():
        seed.write_text(json.dumps(producer))
        foundation = {
            "construction": {**construction, "constructionSha256": digest_json(construction)},
            "seedDigest": producer["seedDigest"],
            "feedSha256": hashlib.sha256(feed.read_bytes()).hexdigest(),
            "producerReceiptSha256": hashlib.sha256(seed.read_bytes()).hexdigest(),
            "packageEvidenceSha256": hashlib.sha256(packages.read_bytes()).hexdigest(),
        }
        (metadata / "desktop-build.json").write_text(json.dumps({
            "target": target, "buildScriptSha256": hashlib.sha256(script.read_bytes()).hexdigest(),
            "runtimeEvidence": {"foundation": foundation, "commits": construction["targetCommits"],
                                "wineVersion": target["wineVersionOutput"]},
        }))

    write_receipt()
    assert _native_mono_receipt(tmp_path)
    if fault == "inventory":
        inventory.pop()
    elif fault == "escaped-path":
        inventory.append({"path": "../outside", "type": "file", "sha256": "a" * 64, "mode": 0o644, "bytes": 1})
        producer["seedDigest"] = digest_json(inventory)
    elif fault == "proof":
        proofs.pop("wineIdentity")
    elif fault == "source-xdt":
        next(row for row in inventory if row["path"].endswith("/Microsoft.Web.XmlTransform.dll"))["sha256"] = "a" * 64
        producer["seedDigest"] = digest_json(inventory)
    elif fault == "package":
        feed_record["packages"]["test"]["receipt"]["version"] = "2.0.0"
        feed.write_text(json.dumps(feed_record))
    if fault == "feed":
        feed.write_text("{}")
    else:
        write_receipt()
    assert _native_mono_receipt(tmp_path) is None


@pytest.mark.parametrize("format", ["flatpak", "appimage"])
@pytest.mark.parametrize("wayland", [False, True])
@pytest.mark.parametrize("source,producer,builder,consumer", [
    # f5e66d7
    ("88f33e4ab3058b1896119ff5b835f310b7b888fde118be0005a2743a9f8240bc",
     "1eab6491f2fc216d71556086c8e23e238bbfada6599a51f8c8efe1ec1de10ebe",
     "6c157c72ad772f24ae4e3d6555ef33237d3963026253770b6752e2f4d3fdc6d8",
     "cdb9f7dc85d422ebfdb0143226a35fc8d405c8d14c0f7b5d140452b23a59d38b"),
    # 2e0021e
    ("e44b8a7213272d357ea3bc82e5025348543724e217f1a7dd2738ab6273604ecb",
     "8f8873872c3829d64af5f064b8d45a94e9bdae9a06dec0391db46e07e5b5fdbc",
     "6c157c72ad772f24ae4e3d6555ef33237d3963026253770b6752e2f4d3fdc6d8",
     "cdb9f7dc85d422ebfdb0143226a35fc8d405c8d14c0f7b5d140452b23a59d38b"),
    # 29d87b1
    ("46ac674b87f09daaa58f9ca96ba3312764f57c3c3fb446dd603392aeaf8c9161",
     "8f8873872c3829d64af5f064b8d45a94e9bdae9a06dec0391db46e07e5b5fdbc",
     "6d63107f52a139fb60ca0cf26584b1782f69e51a13cb207e01ec605f1f6ad192",
     "cdb9f7dc85d422ebfdb0143226a35fc8d405c8d14c0f7b5d140452b23a59d38b"),
    # 6fd67a4
    ("86f555dfb83b65cefdc5e7627c46281357d94e5716710537033f8bd79c2374ac",
     "ebef7927fd64734589a048569263a9f16dcfeadfcc87368ad2a8c0765cc6493b",
     "6d63107f52a139fb60ca0cf26584b1782f69e51a13cb207e01ec605f1f6ad192",
     "cdb9f7dc85d422ebfdb0143226a35fc8d405c8d14c0f7b5d140452b23a59d38b"),
    ("7efeb795b1a33dc01afaa29d602a392d9ce3f5e7acf6799841d7160bb79b0cd1",
     "866961afccc685f240326fb00a96a33d210fe618066437a02e44f4cb675a3dd2",
     "60b9f90ed56dd1095ec6957b51348bb4256fd37cf7b900b736706dce9bcb672b",
     "083d59462cad1fdd477121efe65980861cfa26977939d78f065fd87995f6de76"),
    ("760e4095797b099a9a25589a04ea440887216582a1138984d96b3ff52c8cdc93",
     "d0e2e1fdeab9e8d2c43a9147e49b5884a0cba4beea12aa2870b445507e4365b3",
     "60b9f90ed56dd1095ec6957b51348bb4256fd37cf7b900b736706dce9bcb672b",
     "3ec60e3acf5ab3b7f9c116649c020dd9c8c8808b134e05672ed3c253ccac3e5c"),
    ("2d2eeb4f6cb4323a5d68ec0ff3023d18735a31c021c75ed2561399f8ad4ce8c4",
     "4647c731fe731428240f7e7f014330cc7bcd0deff46b955c5361246b7a4edd61",
     "60b9f90ed56dd1095ec6957b51348bb4256fd37cf7b900b736706dce9bcb672b", ORIGINAL_CONSUMER),
    ("b4bce98e8fbbe13d72ef110a97d83288773757379b941dbb936a42450254eef7",
     "0ba149befbcba9b404dd0da3f2260da093d363d0046143a17c0df9ad76fa349a",
     "60b9f90ed56dd1095ec6957b51348bb4256fd37cf7b900b736706dce9bcb672b", ORIGINAL_CONSUMER),
    ("4611a81d0c1974ab019ed9f2aa6f5b0db013921634ba09afdd1da5b071c7d911",
     "0aad66bff787e638b49ba979e468594c662171f5cc56ff1545c1283161add150",
     "87ddc6dcb9ed104e9dad22b4c5a963a9b47fb46b400f6e8183f0ea4c3d41f807", ORIGINAL_CONSUMER),
    ("14d5a6c050ee11df78ba79625407c12e4ae7dc9844b5e63aa4d7fa9780f3deda",
     "b9dc826401431d83ba6e70bd49e946920ce02b7a807c9e2f6d1e33ced1daef4c",
     "ca1c9d11373a4f0619a24540815c35d090c2d802f600230626970b84a2e26c09", ORIGINAL_CONSUMER),
    ("7962c5594388ca805a8ec3c2ef391a34cad3eccf38381c55650c36798cbb045e",
     "6dc6af977890cf63b86ec6ccc50d1c9fd833827f4b7df849408bc433fdd8f125",
     "a15feee8b840da6eb376c0edf96d3d0cdbb0df9cf6280329af4d1fa3600d6515", ORIGINAL_CONSUMER),
    ("199a7fca11e28316cc450997846c5035f011c119e34e9fe9e2cdcabd734c0fef",
     "7de971a8e7310d2c90e018c73c8ea4e22b05e9b4f90e0d0563be46d582123ca9",
     "a15feee8b840da6eb376c0edf96d3d0cdbb0df9cf6280329af4d1fa3600d6515", ORIGINAL_CONSUMER),
])
def test_previous_candidate_is_receipt_only(format, wayland, source, producer, builder, consumer):
    target = desktop_target()
    if wayland:
        target.update(graphics="wayland", id=target["id"] + "-wayland")
    old = native_construction(target, format)
    old["componentLocks"].update(
        sharedSourceSha256=source, nativeProducerSha256=producer,
        nativeBuilderSha256=builder, nativeConsumerSha256=consumer,
    )
    assert old != native_construction(target, format)
    record = dict(old, constructionSha256=digest_json(old))
    assert verify_construction(record, target, format) == old
    with pytest.raises(DesktopError):
        verify_construction(record, target, "appimage" if format == "flatpak" else "flatpak")
    with pytest.raises(DesktopError):
        verify_construction(dict(record, loaderInventory=[]), target, format)
