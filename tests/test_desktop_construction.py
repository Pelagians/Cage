"""The deferred entry point must replay the ordinary desktop program and fail closed."""
import hashlib
import json
from pathlib import Path
from unittest.mock import patch
import zipfile

import pytest

from artifact.inspection import verify_bundle
from builder import flatpak
from builder.desktop_construction import construction_plan, preflight_sources, snapshot_sources
from builder.pipeline import build_plan, generate_build_script
from core.manifest import Manifest, load_manifest
from core.media import stage_media
from runtime.desktop_launch import DesktopError, digest_json
from tests.bundle_fixtures import materialize_runnable_prefix
from tests.test_desktop_export import FLATHUB, app


def recipe(payload=b"private program bytes"):
    raw = app()
    raw["sources"] = [dict(id="program", path="local/app.exe", type="files",
                           policy="bring-your-own-files", sha256=hashlib.sha256(payload).hexdigest())]
    raw["modules"] = [
        {"type": "files", "mappings": [{"source": "local/app.exe", "target": raw["launch"]["entrypoint"]}]},
        {"type": "check", "file": {"path": raw["launch"]["entrypoint"]}},
    ]
    return Manifest.from_dict(raw)


def workspace(root):
    (root / "local").mkdir()
    (root / "local/app.exe").write_bytes(b"private program bytes")
    (root / "local/unrelated").write_bytes(b"unrelated")
    return root


def replay(manifest, root, digest):
    return flatpak.build_deferred_flatpak_bundle(manifest, root / "out", workspace=root,
                                                store=root / "store", plan_sha256=digest)


def test_plan_without_payload():
    portable = load_manifest(Path(__file__).resolve().parents[1] / "recipes/notepadplusplus-portable.cage.yaml")
    plan = construction_plan(portable)
    assert plan["inputs"] == {"sources/notepadplusplus-portable/media": "portable"}
    assert plan["operationsDigest"] == digest_json(build_plan(portable))
    assert plan["buildScriptSha256"] == hashlib.sha256(generate_build_script(portable, settle_prefix=True).encode()).hexdigest()
    assert plan == construction_plan(portable)
    assert "commands" not in json.dumps(plan) and "https://github.com/notepad" not in json.dumps(plan)


@pytest.mark.parametrize("change", ["order", "policy", "source", "target", "launch", "digest"])
def test_lock_rejected_before_workspace_or_runtime(tmp_path, change):
    manifest = recipe()
    digest = digest_json(construction_plan(manifest))
    raw = manifest.to_dict()
    if change == "order":
        raw["modules"].reverse()
    elif change == "policy":
        raw["sources"][0]["policy"] = "redistributable"
    elif change == "source":
        raw["sources"][0]["sha256"] = "f" * 64
    elif change == "launch":
        raw["launch"]["args"].append("-ro")
        raw["entrypoints"][0]["args"] = raw["launch"]["args"]
    elif change == "digest":
        digest = None
    target = construction_plan(recipe())["target"]
    if change == "target":
        target["platformCommit"] = "1" * 64
    with patch("artifact.desktop.desktop_target", return_value=target), patch.object(flatpak, "ensure_target") as ensure:
        with pytest.raises(DesktopError, match="digest mismatch"):
            replay(Manifest.from_dict(raw), tmp_path, digest)
        ensure.assert_not_called()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("path", ["../payload", "/outside", "https://example.org/file", "local//app.exe"])
def test_unsafe_source_name(path):
    raw = recipe().to_dict()
    raw["sources"][0]["path"] = path
    with pytest.raises(DesktopError, match="relative workspace"):
        construction_plan(Manifest.from_dict(raw))


def test_deferred_rechecks_local_payload_and_no_fetch(tmp_path):
    manifest = recipe()
    digest = digest_json(construction_plan(manifest))
    with patch.object(flatpak, "ensure_target") as ensure:
        with pytest.raises(DesktopError, match="missing local"):
            replay(manifest, tmp_path, digest)
        workspace(tmp_path)
        (tmp_path / "local/app.exe").write_bytes(b"wrong")
        with pytest.raises(DesktopError, match="sha256 mismatch"):
            replay(manifest, tmp_path, digest)
        (tmp_path / "local").rename(tmp_path / "other")
        (tmp_path / "local").symlink_to("other")
        with pytest.raises(DesktopError, match="linked"):
            replay(manifest, tmp_path, digest)
        ensure.assert_not_called()
    assert not (tmp_path / "out").exists()


def test_deferred_offline_runtime_missing(tmp_path):
    manifest = recipe()
    with patch.object(flatpak, "run_flatpak", side_effect=[FLATHUB, DesktopError("missing")]) as command, \
            patch.object(flatpak.platform, "machine", return_value="x86_64"), \
            patch.object(flatpak.platform, "system", return_value="Linux"):
        with pytest.raises(DesktopError, match="offline desktop runtime is missing"):
            replay(manifest, workspace(tmp_path), digest_json(construction_plan(manifest)))
    assert [call.args[0][0] for call in command.call_args_list] == ["remotes", "info"]
    assert not (tmp_path / "out").exists()


def test_no_archive_substitution(tmp_path):
    raw = recipe().to_dict()
    for name in ("pinned", "other"):
        archive = tmp_path / (name + ".zip")
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("app.exe", name)
        raw["sources"].append(dict(id=name, type="archive" if name == "pinned" else "files",
                                   policy="bring-your-own-files", path=archive.name,
                                   sha256=hashlib.sha256(archive.read_bytes()).hexdigest()))
    raw["modules"][0]["mappings"][0]["source"] = "sources/app/media"
    manifest = Manifest.from_dict(raw)
    plan = construction_plan(manifest)
    assert plan["inputs"]["sources/app/media"] == "pinned"
    stage_media(tmp_path / "other.zip", name="app", workspace=tmp_path)
    preflight_sources(manifest, workspace(tmp_path), plan=plan)
    with pytest.raises(DesktopError, match="unique pinned archive"):
        snapshot_sources(manifest, tmp_path, tmp_path / "inputs", plan=plan)
    raw["sources"][-1]["type"] = "archive"
    with pytest.raises(DesktopError, match="one pinned archive"):
        construction_plan(Manifest.from_dict(raw))


def test_same_construction_and_evidence(tmp_path):
    manifest = recipe()
    digest = digest_json(construction_plan(manifest))
    workspace(tmp_path)
    commands = []

    def execute(args, *, store, **kwargs):
        if args[-1] == "--version":
            return "wine-11.0"
        commands.append(args)
        mount = next(s.split("=", 2)[2] for s in args if s.startswith("--bind-mount=/opt/cage="))
        inputs = Path(next(s.split("=", 2)[2] for s in args if s.startswith("--bind-mount=/workspace=")))
        assert (inputs / "local/app.exe").read_bytes() == b"private program bytes"
        assert not (inputs / "local/unrelated").exists()
        materialize_runnable_prefix(Path(mount), entrypoint=manifest.launch.entrypoint)
        (Path(mount) / "prefix/dosdevices").mkdir()
        (Path(mount) / "prefix/dosdevices/c:").symlink_to("../drive_c")
        return "fixture"

    with patch.object(flatpak, "ensure_target", return_value={}) as ensure, \
            patch.object(flatpak, "initialize_flatpak"), patch.object(flatpak, "run_flatpak", side_effect=execute):
        eager = flatpak.build_flatpak_bundle(manifest, tmp_path / "eager", workspace=tmp_path, store=tmp_path / "store")
        deferred = replay(manifest, tmp_path, digest)
    assert [call.kwargs.get("offline", False) for call in ensure.call_args_list] == [False, True, True, True]
    # Both the source snapshot and the Wine build directory are temporary on replay.
    assert Path(commands[0][-4]).parent.name == "build"
    assert Path(commands[1][-4]).parent.name.startswith("cage-deferred-")
    assert not Path(commands[1][-4]).parent.exists()
    assert "--readonly" not in commands[0] and "--readonly" in commands[1]
    assert all("--unshare=network" in cmd for cmd in commands)
    left, right = Path(eager["bundle"]), Path(deferred["bundle"])
    assert (left / "build/inputs/local/app.exe").is_file()
    assert not (right / "build/inputs").exists()
    assert not Path(next(s.split("=", 2)[2] for s in commands[1] if s.startswith("--bind-mount=/workspace="))).exists()
    for name in ("build/run.sh", "build/build-plan.json", "metadata/graph.json"):
        assert (left / name).read_bytes() == (right / name).read_bytes()
    for bundle in (left, right):
        assert not (bundle / "build/inputs/local/unrelated").exists()
        assert verify_bundle(bundle)["runnable"]
    receipt = json.loads((right / "metadata/desktop-build.json").read_text())
    assert receipt["runtimeEvidence"]["constructionDigest"] == digest == deferred["constructionDigest"]
    assert "constructionDigest" not in eager


@pytest.mark.parametrize("file", ["run.sh", "build-plan.json", "windows_paths.py", "wine_prefix.py", "input"])
def test_changed_staging_never_executes(tmp_path, file):
    manifest = recipe()
    digest = digest_json(construction_plan(manifest))

    def change(args, **kwargs):
        assert args[-1] == "--version"
        if file == "input":
            inputs = Path(next(s.split("=", 2)[2] for s in args if s.startswith("--bind-mount=/workspace=")))
            path = inputs / "local/app.exe"
        else:
            path = next((tmp_path / "out").glob("*/build/" + file))
        path.write_text('{"phases":[]}')
        return "wine-11.0"

    with patch.object(flatpak, "ensure_target", return_value={}), patch.object(flatpak, "initialize_flatpak"), \
            patch.object(flatpak, "run_flatpak", side_effect=change):
        with pytest.raises(DesktopError, match="changed|inventory mismatch"):
            replay(manifest, workspace(tmp_path), digest)
    bundle = next((tmp_path / "out").iterdir())
    assert not verify_bundle(bundle)["runnable"]
    assert not (bundle / "metadata/desktop-build.json").exists()

@pytest.mark.parametrize("drift", ["runtime", "input", "script"])
def test_post_execution_drift_blocks_seal_and_removes_private_copy(tmp_path, drift):
    manifest = recipe()
    digest = digest_json(construction_plan(manifest))
    commits = [{"runtime": "a"}, {"runtime": "b" if drift == "runtime" else "a"}]
    copies = []

    def execute(args, **kwargs):
        if args[-1] == "--version":
            return "wine-11.0"
        copies.append(Path(next(s.split("=", 2)[2] for s in args if s.startswith("--bind-mount=/workspace="))))
        if drift == "input":
            (copies[0] / "local/app.exe").write_bytes(b"changed")
        if drift == "script":
            next((tmp_path / "out").glob("*/build/run.sh")).write_text("changed")
        return "fixture"

    with patch.object(flatpak, "ensure_target", side_effect=commits), patch.object(flatpak, "initialize_flatpak"), \
            patch.object(flatpak, "run_flatpak", side_effect=execute), patch.object(flatpak, "seal_desktop_bundle") as seal:
        with pytest.raises(DesktopError, match="changed|inventory mismatch"):
            replay(manifest, workspace(tmp_path), digest)
        seal.assert_not_called()
    assert not copies[0].exists()
    assert (tmp_path / "local/app.exe").read_bytes() == b"private program bytes"
    assert not verify_bundle(next((tmp_path / "out").iterdir()))["runnable"]
