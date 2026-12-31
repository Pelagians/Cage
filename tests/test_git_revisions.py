"""Exercise the revision CLI against a disposable Git remote, including competing publishers."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import pytest

from artifact.revisions import build_fields, store_path
from cage.cli import main
from core.manifest import load_manifest
from runtime.desktop_launch import DesktopError
from tests.test_app_revisions import build
from tests.test_component_updates import advance
from tests.test_desktop_export import app


def git(repo, *args):
    return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()


@pytest.fixture
def publishers(tmp_path, monkeypatch):
    # No network, user configuration, signing key or checkout state is required.
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Test publisher")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "publisher@example.invalid")
    monkeypatch.setenv("CAGE_REVISION_DIR", str(tmp_path / "local"))
    monkeypatch.delenv("CAGE_REVISION_PLAN", raising=False)
    origin, first, second = tmp_path / "origin.git", tmp_path / "one", tmp_path / "two"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    git(tmp_path, "init", "-q", "-b", "main", str(first))
    git(first, "remote", "add", "origin", str(origin))
    (first / "recipe.json").write_text(json.dumps({**app(), "modules": [{"type": "vkd3d-proton"}]}))
    git(first, "add", "recipe.json")
    git(first, "commit", "-qm", "baseline app")
    git(first, "push", "-q", "origin", "main")
    git(tmp_path, "clone", "-q", str(origin), str(second))
    monkeypatch.chdir(first)
    return origin, first, second


def cli(capsys, action, *args, ok=True):
    code = main(["revisions", action, "recipe.json", *args])
    out, err = capsys.readouterr()
    if not ok:
        assert code != 0 and err
        return
    assert code == 0, err
    return json.loads(out)


def plan(capsys, *args):
    result = cli(capsys, "plan", *args)
    Path("plan.json").write_text(json.dumps(result))
    return result


def test_revision_survives_fresh_publishers_and_binds_offline_build(publishers, tmp_path, monkeypatch, capsys):
    origin, first, second = publishers
    cli(capsys, "plan", ok=False)
    initial = plan(capsys, "--initialize")
    key = store_path(load_manifest(first / "recipe.json").to_dict()).stem
    assert initial == dict(schemaVersion="cage.revision-plan/v1", branch="cage-revisions",
                           baseCommit=None, key=key, appRevision=1, inputsSha256=initial["inputsSha256"])
    assert re.fullmatch("[a-f0-9]{64}", initial["inputsSha256"])
    assert not git(origin, "branch", "--list", "cage-revisions")
    first_result = cli(capsys, "publish", "plan.json")
    base = git(origin, "rev-parse", "cage-revisions")
    assert first_result == dict(appRevision=1, inputsSha256=initial["inputsSha256"], commit=base, changed=True)
    assert cli(capsys, "publish", "plan.json") == {**first_result, "changed": False}

    monkeypatch.chdir(second)
    assert plan(capsys) == {**initial, "baseCommit": base}
    assert cli(capsys, "publish", "plan.json") == {**first_result, "changed": False}
    assert git(origin, "rev-parse", "cage-revisions") == base

    # The app version and source file stay fixed. Only the implicit DXGI changes.
    advance(monkeypatch, "dxvk")
    candidate = plan(capsys)
    assert candidate["key"] == key and candidate["appRevision"] == 2
    assert candidate["baseCommit"] == base and candidate["inputsSha256"] != initial["inputsSha256"]
    monkeypatch.chdir(tmp_path)
    manifest = load_manifest(second / "recipe.json")
    local = store_path(manifest.to_dict())
    local.parent.mkdir(exist_ok=True)
    local.write_text(json.dumps(dict(appRevision=20, inputsSha256="a" * 64)))
    with monkeypatch.context() as env:
        env.setenv("CAGE_REVISION_PLAN", str(second / "plan.json"))
        bundle = build(tmp_path / "output", manifest)
        assert build_fields(bundle)["appRevision"] == 2
        assert json.loads(local.read_text())["appRevision"] == 20
        env.setenv("CAGE_REVISION_PLAN", str(first / "plan.json"))
        with pytest.raises(DesktopError):
            build(tmp_path / "stale", manifest)

    monkeypatch.chdir(second)
    result = cli(capsys, "publish", "plan.json")
    assert result == dict(appRevision=2, inputsSha256=candidate["inputsSha256"],
                          commit=git(origin, "rev-parse", "cage-revisions"), changed=True)
    assert git(origin, "rev-parse", "cage-revisions^") == base
    for repo in first, second:
        assert git(repo, "rev-parse", "HEAD") == git(origin, "rev-parse", "main")
        assert not git(repo, "diff", "--name-only", "HEAD")


def test_one_public_ledger_retains_independent_app_version_counters(publishers, capsys):
    origin, _, _ = publishers
    source = Path("recipe.json")
    original = json.loads(source.read_text())
    expected = {}
    for recipe in (original, dict(original, version="42.1"),
                   dict(original, desktop=dict(original["desktop"], id="org.example.Second"))):
        source.write_text(json.dumps(recipe))
        proposal = plan(capsys, "--initialize")
        assert proposal["key"] not in expected and proposal["appRevision"] == 1
        expected[proposal["key"]] = dict(appRevision=1, inputsSha256=proposal["inputsSha256"])
        cli(capsys, "publish", "plan.json")
    assert git(origin, "ls-tree", "--name-only", "cage-revisions") == "ledger.json"
    ledger = json.loads(git(origin, "show", "cage-revisions:ledger.json"))
    assert ledger == dict(schemaVersion="cage.revision-ledger/v1", records=expected)


def test_tampered_plans_and_wrong_branch_cannot_issue_revisions(publishers, tmp_path, monkeypatch, capsys):
    origin, first, _ = publishers
    cli(capsys, "plan", "--initialize", "--branch", "publisher-app", ok=False)
    git(first, "remote", "rename", "origin", "publisher")
    flags = ("--remote", "publisher", "--branch", "cage-revisions-test")
    original = plan(capsys, "--initialize", *flags)
    assert original["branch"] == "cage-revisions-test"
    manifest = load_manifest(first / "recipe.json")
    path = first / "plan.json"
    for key, bad in [("key", "a" * 64), ("inputsSha256", "b" * 64), ("appRevision", False), ("appRevision", 7),
                     ("schemaVersion", "other"), ("baseCommit", 10**39), ("branch", "../main")]:
        path.write_text(json.dumps({**original, key: bad}))
        cli(capsys, "publish", "plan.json", *flags, ok=False)
        with monkeypatch.context() as env:
            env.setenv("CAGE_REVISION_PLAN", str(path))
            with pytest.raises(DesktopError):
                build(tmp_path / key, manifest)
            assert not (tmp_path / key).exists()
    with monkeypatch.context() as env:
        env.setenv("CAGE_REVISION_PLAN", "plan.json")
        path.write_text(json.dumps(original))
        with pytest.raises(DesktopError, match="absolute"):
            build(tmp_path / "relative", manifest)
    assert not store_path(manifest.to_dict()).exists()
    for change in (dict(appRevision=7), dict(branch="cage-revisions")):
        path.write_text(json.dumps({**original, **change}))
        cli(capsys, "publish", "plan.json", *flags, ok=False)
    assert not git(origin, "branch", "--list", "cage-revisions-test", "cage-revisions")
    path.write_text(json.dumps(original))
    assert cli(capsys, "publish", "plan.json", *flags)["commit"] == git(origin, "rev-parse", "cage-revisions-test")


def test_damaged_remote_is_not_reinitialized(publishers, tmp_path, capsys):
    origin, _, _ = publishers
    plan(capsys, "--initialize")
    cli(capsys, "publish", "plan.json")
    plan(capsys)
    damaged = tmp_path / "damaged"
    git(tmp_path, "clone", "-q", "-b", "cage-revisions", str(origin), str(damaged))
    (damaged / "ledger.json").write_text("{")
    git(damaged, "commit", "-qam", "damaged ledger")
    git(damaged, "push", "-q", "origin", "HEAD")
    cli(capsys, "plan", "--initialize", ok=False)
    cli(capsys, "publish", "plan.json", ok=False)
    assert git(origin, "rev-parse", "cage-revisions") == git(damaged, "rev-parse", "HEAD")


def test_conflicting_writers_cannot_both_publish(publishers, monkeypatch, capsys):
    origin, first, second = publishers
    plan(capsys, "--initialize")
    base = cli(capsys, "publish", "plan.json")["commit"]
    for repo, modules in [(first, ["dxvk"]), (second, ["dxvk", "vkd3d-proton"])]:
        monkeypatch.chdir(repo)
        Path("recipe.json").write_text(json.dumps({**app(), "modules": [dict(type=name) for name in modules]}))
        candidate = plan(capsys)
        assert candidate["appRevision"] == 2 and candidate["baseCommit"] == base

    def publish(repo):
        return subprocess.run([sys.executable, "-B", "-m", "cage", "revisions", "publish", "recipe.json", "plan.json"],
                              cwd=repo, env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1])),
                              capture_output=True, text=True, timeout=30)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(publish, [first, second]))
    assert sum(r.returncode == 0 for r in results) == 1, [r.stderr for r in results]
    winner = next(i for i, r in enumerate(results) if r.returncode == 0)
    head = git(origin, "rev-parse", "cage-revisions")
    digest = json.loads(((first, second)[winner] / "plan.json").read_text())["inputsSha256"]
    assert json.loads(results[winner].stdout) == dict(appRevision=2, inputsSha256=digest, commit=head, changed=True)
    assert git(origin, "rev-parse", "cage-revisions^") == base
    monkeypatch.chdir((first, second)[1 - winner])
    cli(capsys, "publish", "plan.json", ok=False)
    assert git(origin, "rev-parse", "cage-revisions") == head
    assert plan(capsys)["appRevision"] == 3


def test_reverting_a_pin_advances_again_and_lost_ledger_stays_missing(publishers, capsys):
    origin, _, _ = publishers
    path = Path("recipe.json")
    original = json.loads(path.read_text())
    first = plan(capsys, "--initialize")
    cli(capsys, "publish", "plan.json")
    from core.modules.direct3d import RELEASES
    pinned = dict(original, modules=[dict(type="vkd3d-proton", version=RELEASES["vkd3d-proton"].version)])
    path.write_text(json.dumps(pinned))
    cli(capsys, "publish", "plan.json", ok=False)
    second = plan(capsys)
    assert second["appRevision"] == 2 and second["inputsSha256"] != first["inputsSha256"]
    cli(capsys, "publish", "plan.json")
    path.write_text(json.dumps(original))
    third = plan(capsys)
    assert third["appRevision"] == 3 and third["inputsSha256"] == first["inputsSha256"]
    cli(capsys, "publish", "plan.json")
    assert git(origin, "rev-list", "--count", "cage-revisions") == "3"
    git(origin, "update-ref", "-d", "refs/heads/cage-revisions")
    cli(capsys, "plan", ok=False)
    cli(capsys, "publish", "plan.json", ok=False)
    Path("plan.json").write_text(json.dumps(first))
    cli(capsys, "publish", "plan.json", ok=False)
    assert not git(origin, "branch", "--list", "cage-revisions")


def test_missing_record_cannot_silently_restart_at_one(publishers, tmp_path, capsys):
    origin, _, _ = publishers
    source = Path("recipe.json")
    first = plan(capsys, "--initialize")
    cli(capsys, "publish", "plan.json")
    source.write_text(json.dumps(dict(json.loads(source.read_text()), version="two")))
    plan(capsys)
    cli(capsys, "publish", "plan.json")
    damaged = tmp_path / "damaged"
    git(tmp_path, "clone", "-q", "-b", "cage-revisions", str(origin), str(damaged))
    path = damaged / "ledger.json"
    value = json.loads(path.read_text())
    del value["records"][first["key"]]
    path.write_text(json.dumps(value, sort_keys=True, indent=2) + "\n")
    git(damaged, "commit", "-qam", "lost one record")
    git(damaged, "push", "-q", "origin", "HEAD")
    cli(capsys, "plan", "--initialize", ok=False)
    cli(capsys, "publish", "plan.json", ok=False)


@pytest.mark.parametrize("order", [("AMD64", "arm64", "x86_64"), ("aarch64", "amd64", "ARM64")])
@pytest.mark.parametrize("ledger", [False, True])
@pytest.mark.parametrize("change", ["pin", "recipe"])
def test_one_revision_across_native_builds(publishers, tmp_path, monkeypatch, order, ledger, change):
    from artifact import revision_ledger, revisions
    from artifact.inspection import verify_bundle
    from core.manifest import Manifest

    path = Path(__file__).parents[1] / "recipes/notepadplusplus-portable.cage.yaml"
    raw = load_manifest(path).to_dict()
    original = revisions.identity(Manifest.from_dict(raw))
    for revision in (1, 2):
        if revision == 2:
            if change == "pin":
                raw["execution"]["runtimeTargets"].append(
                    dict(architecture="x86_64", provider="wine", version="11.2",
                         windowsArchitecture="x86_64", prefixArchitecture="win64"))
            else:
                raw["desktop"]["summary"] += " (updated)"
        declared = Manifest.from_dict(raw)
        if ledger:
            proposal = revision_ledger.plan(declared, initialize=revision == 1)
            Path("plan.json").write_text(json.dumps(proposal))
            monkeypatch.setenv("CAGE_REVISION_PLAN", str(Path("plan.json").absolute()))
        for index, arch in enumerate(order):
            raw["execution"]["runtimeTargets"].reverse()
            selected = Manifest.from_dict(raw).for_target(arch)
            assert revisions.identity(selected) == revisions.identity(declared)
            assert (revisions.identity(selected) == original) == (revision == 1)
            bundle = build(tmp_path / f"{revision}-{index}", selected)
            recipe, graph, provenance, fields = revisions.read_build(bundle)
            assert fields["appRevision"] == revision
            assert recipe == declared.to_dict()
            assert provenance["runtimeTarget"] == selected.runtime_target
            assert graph["runnerRuntime"]["provider"] == selected.runtime.provider
            if ledger:
                assert provenance["appBuild"]["inputsSha256"] == proposal["inputsSha256"]
        if ledger:
            assert revision_ledger.publish(declared, proposal)["changed"]
            assert revision_ledger.plan(declared)["appRevision"] == revision
    provenance["runtimeTarget"]["architecture"] = "wrong"
    (bundle / "metadata/provenance.json").write_text(json.dumps(provenance))
    assert "runtime does not match the declared target" in verify_bundle(bundle)["errors"]
