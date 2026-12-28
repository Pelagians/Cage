"""Run the shipped revision action as a consumer, with a disposable Git remote."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import mkdtemp
from types import SimpleNamespace

import pytest
import yaml

from artifact.revisions import build_fields
from core.manifest import load_manifest
from tests.test_app_revisions import build
from tests.test_git_revisions import git, publishers


ROOT = Path(__file__).resolve().parents[1]


def test_revision_action_contract():
    metadata = yaml.safe_load((ROOT / "action.yml").read_text())
    runs = metadata["runs"]
    assert runs["using"] == "node24" and runs["post-if"] == "success()"
    assert metadata["inputs"]["mode"]["default"] == "auto"
    assert {"plan", "revision", "inputs-sha256", "commit", "changed"} <= metadata["outputs"].keys()


@pytest.fixture
def action(publishers, tmp_path, monkeypatch):
    if not shutil.which("node"):
        pytest.skip("Node is required to run the GitHub Action")
    metadata = yaml.safe_load((ROOT / "action.yml").read_text())
    defaults = {"INPUT_" + key.upper(): item.get("default", "") for key, item in metadata["inputs"].items()}
    runner = tmp_path / "runner temp"
    runner.mkdir()
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    for name in ("cage", "core"):
        package = publishers[1] / name
        package.mkdir()
        (package / "__init__.py").write_text("raise RuntimeError('loaded caller package')")
    monkeypatch.setenv("PYTHONPATH", str(publishers[1]))

    def invoke(repo, mode="auto", plan="", *, initialize=False, post=None, nested=False, event="push", error=None):
        files = Path(mkdtemp(dir=runner))
        workspace = repo.parent if nested else repo
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GITHUB_", "INPUT_", "STATE_"))}
        env.update(defaults, GITHUB_WORKSPACE=str(workspace), RUNNER_TEMP=str(runner), GITHUB_EVENT_NAME=event,
                   INPUT_RECIPE="recipe.json", INPUT_MODE=mode, INPUT_PLAN=plan)
        if initialize:
            env["INPUT_INITIALIZE"] = "true"
        if nested:
            env["INPUT_WORKING-DIRECTORY"] = repo.name
        for name in ("output", "env", "state", "path"):
            (files / name).touch()
            env["GITHUB_" + name.upper()] = str(files / name)
        if post:
            env.update(post.env, STATE_pending=post.state.get("pending", ""))
        script = ROOT / metadata["runs"]["post" if post else "main"]
        result = subprocess.run(["node", script], cwd=workspace, env=env, text=True, capture_output=True, timeout=30)
        if error:
            assert result.returncode != 0 and error in result.stderr, result.stdout + result.stderr
            return
        assert result.returncode == 0, result.stdout + result.stderr

        def read(name):
            return dict(line.split("=", 1) for line in (files / name).read_text().splitlines())

        return SimpleNamespace(output=read("output"), env=read("env"), state=read("state"),
                               path=(files / "path").read_text().strip())

    return invoke


@pytest.mark.parametrize("changed", [False, True], ids=["unchanged", "changed-after-build"])
def test_auto_rechecks_inputs_after_build(action, publishers, tmp_path, monkeypatch, changed):
    origin, repo, _ = publishers
    step = action(repo, initialize=True)
    plan = json.loads(step.output["plan"])
    assert step.output["revision"] == "1" and step.output["inputs-sha256"] == plan["inputsSha256"]
    path = Path(step.env["CAGE_REVISION_PLAN"])
    assert path.is_absolute() and json.loads(path.read_text()) == plan
    with monkeypatch.context() as env:
        for key, value in step.env.items():
            env.setenv(key, value)
        bundle = build(tmp_path / "dist", load_manifest(repo / "recipe.json"))
    assert build_fields(bundle)["appRevision"] == 1
    assert not git(origin, "branch", "--list", "cage-revisions")
    if changed:
        change_recipe(repo)
        action(repo, post=step, error="does not match the resolved recipe")
        assert not git(origin, "branch", "--list", "cage-revisions")
        return
    action(repo, post=step)
    ledger = json.loads(git(origin, "show", "cage-revisions:ledger.json"))
    assert ledger["records"][plan["key"]] == dict(appRevision=1, inputsSha256=plan["inputsSha256"])


def test_action_cli_dry_run_cannot_publish(action, publishers):
    origin, repo, _ = publishers
    step = action(repo, initialize=True)
    assert (Path(step.path) / "cage").is_file()
    env = dict(os.environ, **step.env, PATH=step.path + os.pathsep + os.environ["PATH"])
    output = subprocess.check_output(["cage", "build", "recipe.json", "--target", "flatpak", "--dry-run"],
                                     cwd=repo, env=env, timeout=30)
    assert json.loads(output)["dryRun"] is True
    action(repo, post=step, error="no successful Cage build")
    assert not git(origin, "branch", "--list", "cage-revisions")


@pytest.mark.parametrize("event", ["pull_request", "pull_request_target"])
def test_pull_requests_cannot_publish(action, publishers, event):
    origin, repo, _ = publishers
    step = action(repo, initialize=True, event=event)
    assert "pending" not in step.state and not step.env.get("CAGE_REVISION_RECEIPT")
    assert Path(step.env["CAGE_REVISION_PLAN"]).is_file()
    action(repo, post=step, event=event)
    action(repo, "publish", step.output["plan"], event=event, error="publish only on trusted")
    assert not git(origin, "branch", "--list", "cage-revisions")


def test_plan_apply_publish_across_jobs(action, publishers):
    origin, repo, worker = publishers
    planned = action(repo, "plan", initialize=True, nested=True)
    plan = planned.output["plan"]
    git(worker, "remote", "remove", "origin")  # Build jobs need no Git access.
    applied = action(worker, "apply", plan)
    assert json.loads(Path(applied.env["CAGE_REVISION_PLAN"]).read_text()) == json.loads(plan)
    assert "pending" not in planned.state and "pending" not in applied.state
    action(worker, post=applied)
    assert not git(origin, "branch", "--list", "cage-revisions")
    published = action(repo, "publish", plan)
    commit = git(origin, "rev-parse", "cage-revisions")
    assert published.output["commit"] == commit and published.output["changed"] == "true"
    repeat = action(repo, "publish", plan)
    assert repeat.output["commit"] == commit and repeat.output["changed"] == "false"
    assert git(origin, "rev-parse", "cage-revisions") == commit


def change_recipe(repo):
    path = repo / "recipe.json"
    recipe = json.loads(path.read_text())
    recipe["modules"] = [{"type": "dxvk"}]
    path.write_text(json.dumps(recipe))


def test_changed_inputs_reject_plan(action, publishers):
    origin, repo, _ = publishers
    plan = action(repo, "plan", initialize=True).output["plan"]
    change_recipe(repo)
    for mode in ("apply", "publish"):
        action(repo, mode, plan, error="does not match the resolved recipe")
    assert not git(origin, "branch", "--list", "cage-revisions")


def test_skipped_build_cannot_replay_an_earlier_auto_receipt(action, publishers, tmp_path, monkeypatch):
    origin, repo, _ = publishers
    first = action(repo, initialize=True)
    with monkeypatch.context() as env:
        for key, value in first.env.items():
            env.setenv(key, value)
        build(tmp_path / "dist", load_manifest(repo / "recipe.json"))
    # A later qualification failed. GitHub evaluates post-if before running Node.
    assert yaml.safe_load((ROOT / "action.yml").read_text())["runs"]["post-if"] == "success()"
    assert not git(origin, "branch", "--list", "cage-revisions")
    retry = action(repo, initialize=True)
    assert retry.output == first.output
    action(repo, post=retry, error="no successful Cage build")
    shutil.copyfile(first.env["CAGE_REVISION_RECEIPT"], retry.env["CAGE_REVISION_RECEIPT"])
    action(repo, post=retry, error="no successful Cage build")
    assert not git(origin, "branch", "--list", "cage-revisions")
