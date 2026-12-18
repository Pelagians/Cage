"""Change impact must preserve downstream coverage and fail broad."""

import importlib.util
import subprocess
from pathlib import Path

import pytest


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
    ("runtime/macos.py", "fast macos"),
    ("artifact/appimage.py", "fast macos appimage capability updates migration installed arm-wayland"),
    ("builder/flatpak.py", "fast macos flatpak appimage arm capability updates migration installed arm-wayland"),
    ("scripts/test-runtime-migration.py", "fast migration"),
    ("runtime/arm64ec.py", "fast arm appimage updates migration arm-wayland"),
    ("runtime/wayland.py", "fast oci flatpak appimage arm capability updates migration installed arm-wayland"),
    ("core/manifest/manifest.py", "fast macos " + " ".join(impact.INTEGRATION)),
    ("core/capabilities.py", "fast oci flatpak appimage arm capability updates migration installed arm-wayland"),
    ("runtime/catalog.json", "fast " + " ".join(impact.INTEGRATION)),
    ("artifact/storage.py", "fast macos oci flatpak appimage arm capability updates migration installed arm-wayland"),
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
