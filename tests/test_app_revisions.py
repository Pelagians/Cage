"""Same-version builds retain their predecessors and only advertise updates."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from artifact.bundle import create_bundle
from artifact.components import check
from artifact.inspection import verify_bundle
from artifact.revisions import build_fields, record_build, store_path
from core.manifest import Manifest
from core.modules.direct3d import RELEASES
from core.sources import sha256_file
from runtime.desktop_launch import DesktopError
from tests.bundle_fixtures import materialize_runnable_prefix
from tests.test_component_updates import advance
from tests.test_desktop_export import app


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("CAGE_REVISION_DIR", str(tmp_path / "counters"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))


def recipe(project="dxvk", **fields):
    return Manifest.from_dict({**app(), "modules": [dict(type=project, **fields)]})


def build(directory, manifest):
    bundle = create_bundle(manifest, directory, dry_run=False)
    materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
    record_build(bundle, manifest)
    return bundle


@pytest.mark.parametrize("module", ["dxvk", "vkd3d-proton"])
def test_rebuilding_preserves_the_original_and_advances_for_dxgi(tmp_path, monkeypatch, module):
    original = recipe(module)
    first = build(tmp_path, original)
    provenance = first / "metadata/provenance.json"
    before = provenance.read_bytes()
    assert check(first)["revision"] == 1
    assert not check(first)["updatesAvailable"]
    advance(monkeypatch, "dxvk")
    assert check(first)["components"][0]["action"] == "rebuild"
    second = build(tmp_path, recipe(module))
    assert second.name == first.name + "-build2"
    assert check(second)["revision"] == 2
    assert check(first)["version"] == check(second)["version"]
    assert not check(second)["updatesAvailable"]
    assert before == provenance.read_bytes()
    third = build(tmp_path / "different-output", recipe(module))
    assert build_fields(second) == build_fields(third)


def test_explicit_pin_stays_put_across_new_catalogs(tmp_path, monkeypatch):
    pin = RELEASES["dxvk"].version
    first = build(tmp_path, recipe(version=pin))
    advance(monkeypatch, "dxvk")
    second = build(tmp_path, recipe(version=pin))
    assert check(second) == check(first)
    assert check(second)["revision"] == 1
    assert check(second)["components"][0]["action"] == "review-pin"
    assert check(build(tmp_path, recipe()))["revision"] == 2


def test_parallel_outputs_share_one_counter_per_app_and_version(tmp_path, monkeypatch):
    with ThreadPoolExecutor(max_workers=4) as pool:
        outputs = list(pool.map(lambda n: build(tmp_path / str(n), recipe()), range(4)))
    assert [check(path)["revision"] for path in outputs] == [1] * 4
    advance(monkeypatch, "dxvk")
    assert check(build(tmp_path, recipe()))["revision"] == 2
    changed = recipe().to_dict()
    changed["version"] = "42.1"
    assert check(build(tmp_path, Manifest.from_dict(changed)))["revision"] == 1
    assert store_path(changed) != store_path(dict(changed, id="org.other.App"))


def test_no_counter_for_dry_run_failed_build_or_unrelated_folder(tmp_path):
    manifest = recipe()
    for dry in (True, False):
        bundle = create_bundle(manifest, tmp_path / str(dry), dry_run=dry)
        if not dry:
            (bundle / "metadata/status.json").write_text('{"state":"build-failed"}')
        with pytest.raises(DesktopError, match="successful build"):
            record_build(bundle, manifest)
        with pytest.raises(FileExistsError):
            create_bundle(manifest, bundle.parent, dry_run=False)
    assert not store_path(manifest.to_dict()).exists()


def test_bad_graph_rejected_before_locking_revision_store(tmp_path):
    manifest = recipe()
    bundle = create_bundle(manifest, tmp_path, dry_run=False)
    materialize_runnable_prefix(bundle, entrypoint=manifest.launch.entrypoint)
    (bundle / "metadata/graph.json").write_text('{"nodes":[]}')
    with pytest.raises(DesktopError, match="Direct3D build inputs"):
        record_build(bundle, manifest)
    assert not store_path(manifest.to_dict()).parent.exists()
    assert "appBuild" not in json.loads((bundle / "metadata/provenance.json").read_text())


def test_bad_counter_fails_closed_and_bad_archive_invalidates_bundle(tmp_path):
    manifest = recipe()
    bundle = build(tmp_path, manifest)
    path = store_path(manifest.to_dict())
    path.write_text('{"appRevision":false,"inputsSha256":"bad"}')
    with pytest.raises(DesktopError, match="invalid revision"):
        build(tmp_path, recipe())
    assert json.loads(path.read_text())["appRevision"] is False
    source = bundle / "metadata/provenance.json"
    record = json.loads(source.read_text())
    record["appBuild"]["components"]["dxvk"]["sha256"] = "f" * 64
    source.write_text(json.dumps(record))
    with pytest.raises(DesktopError, match="hash"):
        check(bundle)
    assert not verify_bundle(bundle)["valid"]


def test_offline_package_checks_validate_bytes_and_never_run_package(tmp_path):
    package = tmp_path / "example.AppImage"
    package.write_bytes(b"not executable")
    plan = dict(format="appimage", application=dict(name="example", version="1.0"),
                desktop=dict(id="org.example.App"), **build_fields(build(tmp_path, recipe())))
    receipt = dict(schemaVersion="cage.appimage-export-result/v0", sha256=sha256_file(package), plan=plan)
    package.with_suffix(".AppImage.json").write_text(json.dumps(receipt))
    assert check(package)["revision"] == 1
    package.write_bytes(b"changed")
    with pytest.raises(DesktopError, match="do not match"):
        check(package)


def test_integrated_appimage_checks_active_generation_including_legacy_baseline(tmp_path, monkeypatch):
    app_id = "org.example.App"
    folder = tmp_path / "data/cage/appimages" / app_id
    (folder / "versions").mkdir(parents=True)
    (tmp_path / "data/cage/appimage" / app_id).mkdir(parents=True)
    package = folder / "application.AppImage"
    package.write_bytes(b"original")
    digest = sha256_file(package)
    plan = dict(application=dict(name="example", version="1.0"), desktop=dict(id=app_id),
                **build_fields(build(tmp_path, recipe())))
    baseline = dict(identity={"seed": "old"}, componentPlan=plan)
    advance(monkeypatch, "dxvk")
    newer = build_fields(build(tmp_path, recipe()))
    package2 = folder / "candidate"
    package2.write_bytes(b"new")
    candidate = sha256_file(package2)
    path = "versions/" + candidate + ".AppImage"
    package2.rename(folder / path)
    entry = dict(package=path, sha256=candidate, identity={"seed": "new"}, componentPlan={**plan, **newer})
    record = dict(package=digest, versions=[entry])
    receipt = folder / "installation.json"
    receipt.write_text(json.dumps(record))
    state = dict(active="prefix", generations=[{"prefix": "prefix", "identity": entry["identity"]}])
    monkeypatch.setattr("artifact.components._read_generations", lambda root: state)
    assert check(app_id, kind="appimage")["revision"] == 2
    receipt.write_text(json.dumps(dict(record, baseline=baseline)))
    state["generations"][0]["identity"] = baseline["identity"]
    assert check(app_id, kind="appimage")["revision"] == 1
    assert check(app_id, kind="appimage")["updatesAvailable"]
    package.write_bytes(b"changed")
    with pytest.raises(DesktopError, match="changed"):
        check(app_id, kind="appimage")


def test_interrupted_provenance_write_leaves_a_safe_gap(tmp_path, monkeypatch):
    from artifact import revisions

    original = revisions._write_state_record

    def interrupt(path, data):
        if path.name == "provenance.json":
            raise InterruptedError("lost power")
        original(path, data)

    with monkeypatch.context() as env:
        env.setattr(revisions, "_write_state_record", interrupt)
        with pytest.raises(DesktopError, match="lost power"):
            build(tmp_path / "interrupted", recipe())
    assert json.loads(store_path(recipe().to_dict()).read_text())["appRevision"] == 1
    assert check(build(tmp_path / "changed", recipe("vkd3d-proton")))["revision"] == 2
