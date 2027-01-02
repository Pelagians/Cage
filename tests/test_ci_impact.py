"""Change impact must preserve downstream coverage and fail broad."""

import importlib.util
import subprocess
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("impact", ROOT / ".github/ci/impact.py")
impact = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(impact)


@pytest.mark.parametrize(("path", "expected"), [
    ("docs/usage.md", ""),
    ("docs/capabilities/recipe-extension.schema.json", "fast capability installed"),
    ("docs/new-schema.json", None),
    ("core/chocolatey/assets/verify-chocolatey.sh", "fast oci flatpak appimage"),
    ("foundations/mono/build-shim.sh", "fast oci flatpak appimage"),
    ("foundations/runner_contracts.py", "fast oci flatpak appimage"),
    ("container/runtimes/wine/mono/provision.py", "fast"),
    ("scripts/audit-promoted-mono.py", "fast"),
    ("artifact/appimage.py", "fast appimage capability updates migration installed arm-wayland"),
    *((path, "fast flatpak arm") for path in (
        "runtime/shared_flatpak/authorization.py", "runtime/shared_flatpak/first_launch.py",
        "artifact/shared_flatpak.py", "artifact/shared_runtime.py", "scripts/test-shared-flatpak.py", "scripts/test-shared-flatpak.sh",
        "tests/test_shared_policy.py", "tests/test_shared_runtime.py",
        "tests/test_migration_authorization.py", "tests/test_first_launch.py",
        "tests/test_flatpak_workspace.py", "tests/test_flatpak_activation.py")),
    ("compat/static_analysis.py", "fast flatpak arm capability"),
    *((path, "fast arm") for path in impact.FEX_PROBES),
    ("runtime/fex.py", "fast"),
    ("scripts/qualify_specialist.py", "fast"),
    ("tests/test_specialist.py", "fast"),
    (".github/ci/flatpak-consumer.sh", "fast flatpak arm"),
    (".github/ci/prepare-parity.sh", "fast capability installed"),
    ("builder/desktop_construction.py", "fast flatpak appimage arm capability updates migration installed arm-wayland"),
    ("builder/flatpak.py", "fast flatpak appimage arm capability updates migration installed arm-wayland"),
    ("scripts/test-runtime-migration.py", "fast migration"),
    ("runtime/arm64ec.py", "fast arm appimage updates migration arm-wayland"),
    ("runtime/wayland.py", "fast oci flatpak appimage arm capability updates migration installed arm-wayland"),
    ("core/manifest/manifest.py", "fast " + " ".join(impact.INTEGRATION)),
    ("core/capabilities.py", "fast oci flatpak appimage arm capability updates migration installed arm-wayland"),
    ("runtime/catalog.json", "fast " + " ".join(impact.INTEGRATION)),
    ("artifact/storage.py", "fast oci flatpak appimage arm capability updates migration installed arm-wayland"),
    (".github/ci/impact.py", None),
    ("new/source.unknown", None),
])
def test_select_exact_affected_lanes(path, expected):
    reasons = impact.plan([path])
    assert set(lane for lane, why in reasons.items() if why) == (
        set(impact.LANES) if expected is None else set(expected.split())
    )
    assert all(path in why[0] for why in reasons.values() if why)


def test_missing_diff_and_full_qualification_select_all_lanes():
    for reasons in (impact.plan([]), impact.plan(["docs/usage.md"], full=True)):
        assert all(reasons.values())


@pytest.mark.parametrize("program", ["wine", "cage"])
def test_flatpak_consumer_refuses_host_tools(tmp_path, program):
    tool = tmp_path / program
    tool.touch(mode=0o755)
    result = subprocess.run(
        ["/bin/bash", ROOT / ".github/ci/flatpak-consumer.sh"],
        env={"PATH": str(tmp_path)}, capture_output=True, text=True,
    )
    assert result.returncode == 1 and "without Wine or Cage" in result.stderr


def test_container_writers_require_upstream_main():
    workflow = yaml.safe_load((ROOT / ".github/workflows/containers.yml").read_text())
    for job in workflow["jobs"].values():
        if "write" in job.get("permissions", {}).values():
            assert "github.repository == 'Pelagians/Cage'" in job["if"]
            assert "github.ref == 'refs/heads/main'" in job["if"]


def test_git_revision_qualification_requires_every_format_before_publication():
    workflow = yaml.safe_load((ROOT / ".github/workflows/containers.yml").read_text())
    jobs = workflow["jobs"]
    assert workflow["permissions"] == {"contents": "read"}
    for job in ("revision-plan", "revision-build", "revision-rehearsal"):
        assert "write" not in jobs[job].get("permissions", {}).values()
        assert jobs[job]["steps"][0]["with"]["persist-credentials"] is False
    actions = {}
    for name in ("revision-plan", "revision-build", "revision-rehearsal", "revision-publish"):
        action, = [step for step in jobs[name]["steps"] if step.get("uses") == "./"]
        actions[name] = action
    assert actions["revision-plan"]["with"]["mode"] == "plan"
    for mode in ("auto", "apply"):
        assert mode in actions["revision-build"]["with"]["mode"]
    for name in ("revision-rehearsal", "revision-publish"):
        assert actions[name]["with"]["mode"] == "publish"
    assert actions["revision-rehearsal"]["with"]["remote"] == "rehearsal"
    assert actions["revision-build"]["with"]["remote"] == "rehearsal"
    builds = jobs["revision-build"]
    assert builds["needs"] == "revision-plan"
    assert builds["strategy"]["matrix"]["target"] == ["oci", "flatpak", "appimage"]
    assert "continue-on-error" not in builds
    assert "workflow_dispatch" in jobs["revision-plan"]["if"]
    for name in ("revision-rehearsal", "revision-publish"):
        job = jobs[name]
        assert job["needs"] == ["revision-plan", "revision-build"]
        assert "needs.revision-build.result == 'success'" in job["if"]
        for target in builds["strategy"]["matrix"]["target"]:
            assert builds["outputs"][target] == "${{ steps.qualify.outputs." + target + " }}"
            assert f"needs.revision-build.outputs.{target} == 'passed'" in job["if"]
        assert all("download-artifact" not in step.get("uses", "") for step in job["steps"])
    assert jobs["revision-publish"]["permissions"] == {"contents": "write"}
    assert "github.event_name == 'workflow_dispatch'" in jobs["revision-publish"]["if"]
    for job in ("catalog", "discover", "direct3d"):
        assert "inputs.revision_test == 'off'" in jobs[job]["if"]


def test_diff_uses_final_tree_across_renames_deletes_and_merge(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def git(*args):
        return subprocess.check_output(["git", *args], text=True).strip()

    git("init", "-b", "main", "-q")
    git("config", "user.email", "test@example.invalid")
    git("config", "user.name", "test")
    path = tmp_path / "artifact" / "appimage.py"
    path.parent.mkdir()
    path.write_text("payload")
    (tmp_path / "README.md").write_text("before")
    (tmp_path / "obsolete").touch()
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    git("switch", "-qc", "fork-topic")
    git("mv", str(path), "renamed\nfile")
    git("commit", "-qm", "rename")
    git("rm", "obsolete")
    (tmp_path / "README.md").write_text("after")
    git("commit", "-qam", "delete and edit")
    topic = git("rev-parse", "HEAD")
    git("switch", "-q", "main")
    git("merge", "--no-ff", "-qm", "merge", "fork-topic")
    head = git("rev-parse", "HEAD")
    assert impact.changed_paths(base, head) == (
        ["README.md", "artifact/appimage.py", "obsolete", "renamed\nfile"], base
    )
    with pytest.raises(ValueError):
        impact.changed_paths("0" * 40, head)
    with pytest.raises(subprocess.CalledProcessError):
        impact.changed_paths(topic, base)
