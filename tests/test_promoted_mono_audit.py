"""Promoted OCI identities cannot inherit a different carrier's Mono key."""

import json
from pathlib import Path
import runpy
import subprocess

import pytest

from cage.cli import main
from core.manifest import Manifest, ManifestError
from foundations.identity import definitions
from foundations.service import select
from foundations.mono.producer import plan as mono_plan
from foundations.mono.qualification import construction_index
from foundations.runner_contracts import STABLE_MONO_IMAGE, current_definitions, promoted_definitions
from runtime.catalog import CANDIDATE_CHANNELS


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/audit-promoted-mono.py"
classify = runpy.run_path(str(SCRIPT))["classify"]


def test_promoted_stable_default_and_explicit_plan_bind_the_same_exact_reference(capsys):
    exact = STABLE_MONO_IMAGE
    recipe = {"schemaVersion": "cage.app/v0", "name": "test", "version": "1",
              "runtime": {"provider": "wine", "version": "11.0", "image": exact},
              "modules": [{"type": "chocolatey", "install": {"packages": ["jq"]}}]}
    manifest = Manifest.from_dict(recipe)
    selected = select(manifest, mono=True)
    assert select(manifest) == selected
    assert selected["target"]["image"] == exact
    assert main(["foundations", "--mono-foundation", "--exact-image", exact]) == 0
    assert json.loads(capsys.readouterr().out)["foundations"] == [selected]
    recipe["runtime"].pop("image")
    assert select(Manifest.from_dict(recipe)) == selected
    assert select(Manifest.from_dict(recipe), mono=True)["target"]["image"] != exact
    recipe["runtime"]["digest"] = exact.split("@", 1)[1]
    assert select(Manifest.from_dict(recipe)) == selected
    assert select(Manifest.from_dict(recipe), mono=True) == selected
    recipe["runtime"]["digest"] = "sha256:" + "a" * 64
    with pytest.raises(ManifestError, match="No local foundation construction"):
        select(Manifest.from_dict(recipe), mono=True)


def test_mono_index_only_lists_current_reviewed_targets(capsys):
    args = ["foundations", "--mono-foundation"]
    assert main(args) == 0
    regular = json.loads(capsys.readouterr().out)["foundations"]
    assert main([*args, "--include-experimental"]) == 0
    all_targets = json.loads(capsys.readouterr().out)["foundations"]
    assert len(all_targets) == len({row["target"]["family"] for row in all_targets}) == 5
    assert regular == [row for row in all_targets if row["target"]["family"] != "soda-experimental"]
    assert len(regular) == 4
    assert all_targets == [mono_plan(row) for row in current_definitions()]
    old_images = {row["target"]["image"] for row in definitions()}
    for row in all_targets:
        target = row["target"]
        family, image = target["family"], target["image"]
        assert image not in old_images
        assert construction_index(exact_image=image, include_experimental=True)["foundations"] == [row]
        runtime = {"provider": "staging" if family == "wine-staging" else "wine",
                   "version": target["version"], "image": image, "foundation": "mono-chocolatey"}
        if family in CANDIDATE_CHANNELS:
            runtime["channel"] = CANDIDATE_CHANNELS[family]
        recipe = {"schemaVersion": "cage.app/v0", "name": "pinned", "version": "1", "runtime": runtime,
                  "modules": [{"type": "chocolatey", "install": {"packages": ["jq"]}}]}
        assert select(Manifest.from_dict(recipe)) == row


@pytest.mark.parametrize("family", ["wine-development", "soda", "soda-experimental"])
def test_private_carrier_lookup_preserves_exact_original_without_fallback(family, capsys):
    original, = (row for row in definitions() if row["target"]["family"] == family)
    image = original["target"]["image"]
    args = ["foundations", "--mono-foundation", "--include-experimental", "--exact-image"]
    assert main([*args, image]) == 0
    assert json.loads(capsys.readouterr().out)["foundations"] == [mono_plan(original)]
    assert main([*args, image.split("@")[0] + "@sha256:" + "0" * 64]) != 0
    assert "no unique reviewed Mono definition" in capsys.readouterr().err


@pytest.mark.parametrize("field", ["image", "configId", "version", "sessionContract"])
def test_same_family_with_different_exact_carrier_cannot_match(field):
    plans = construction_index()["foundations"]
    plan = next(row for row in plans if row["target"]["family"] == "wine-staging")
    target = plan["target"]
    fields = ("image", "configId", "version", "sessionContract")
    actual = [target[key] for key in fields]
    matched = classify(plans, target["family"], *actual)
    assert matched["status"] == "exact-definition-matched"
    assert matched["constructionSha256"] == plan["constructionSha256"]
    actual[fields.index(field)] = target[field] + "-changed"
    assert classify(plans, target["family"], *actual) == {"status": "no-exact-construction-definition"}


@pytest.mark.parametrize(("family", "manifest"), [
    ("wine-development", "sha256:1e9608f6ce0cc9e2f543427f17e504578e5d3b756d7e4fffd3f4ce6ab87fd4f6"),
    ("soda", "sha256:ddd1077e6a8d39923deac915eaaba007c651acfc537631b46c4820c050e0beda"),
])
def test_rebuilt_channel_has_its_own_exact_mono_definition(family, manifest, capsys):
    from runtime.catalog import published_repository

    image = f"{published_repository(family)}@{manifest}"
    assert main(["foundations", "--mono-foundation", "--exact-image", image]) == 0
    current, = json.loads(capsys.readouterr().out)["foundations"]
    assert current["target"]["image"] == image
    assert current["target"]["candidateId"] and current["target"]["sourceRevision"]
    previous = [mono_plan(row) for row in promoted_definitions()
                if row["target"]["family"] == family and row["target"]["image"] != image]
    assert previous and all(old["constructionSha256"] != current["constructionSha256"] for old in previous)


def test_promoted_experimental_requires_explicit_cli_opt_in(capsys):
    experimental = next(row["target"]["image"] for row in promoted_definitions()
                        if row["target"]["family"] == "soda-experimental")
    options = ["foundations", "--mono-foundation", "--exact-image", experimental]
    assert main(options) != 0
    assert "no unique reviewed Mono definition" in capsys.readouterr().err
    assert main([*options, "--include-experimental"]) == 0
    assert json.loads(capsys.readouterr().out)["foundations"][0]["target"]["image"] == experimental


def test_worker_admission_combines_reservations_on_the_same_device(tmp_path, monkeypatch):
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    for name in ("vendor", "wheelhouse"):
        (state / name).mkdir()
    graph = tmp_path / "graph"
    graph.mkdir()
    tools = tmp_path / "bin"
    tools.mkdir()
    commands = {
        "uname": "echo 'Linux x86_64'",
        "id": "echo 1000",
        "7zz": "exit 0",
        "podman": f'case "$*" in *Rootless*) echo true ;; *GraphRoot*) echo "{graph}" ;; esac',
        "df": 'printf "Avail\\n%s\\n" "$AVAILABLE_BYTES"',
        "awk": "echo 33554432",
        "nproc": "echo 4",
    }
    for name, command in commands.items():
        path = tools / name
        path.write_text(f"#!/bin/bash\n{command}\n")
        path.chmod(0o700)
    monkeypatch.setenv("PATH", f"{tools}:/usr/bin:/bin")
    script = SCRIPT.with_name("check-mono-worker.sh")
    monkeypatch.setenv("AVAILABLE_BYTES", str(47 * 1024**3))
    rejected = subprocess.run(["bash", script, state, tmp_path], capture_output=True, text=True)
    assert rejected.returncode != 0
    assert "48 GiB free for its combined reservations" in rejected.stderr
    monkeypatch.setenv("AVAILABLE_BYTES", str(48 * 1024**3))
    subprocess.run(["bash", script, state, tmp_path], check=True, capture_output=True, text=True)
