"""The publisher can replace a patch or rebuild helpers without changing recipes."""
import json
from pathlib import Path
import runpy
import subprocess
import zipfile

import pytest

from core.sources import sha256_file

ROOT = Path(__file__).resolve().parents[1]
build = runpy.run_path(str(ROOT / "scripts/rebuild-ge-helpers.py"))


def test_source_locks():
    for name in ("umu-launcher", "steam-runtime-tools"):
        lock = json.loads((ROOT / "runtime/vendor" / name / "source.json").read_bytes())
        assert lock["id"] == name
        for patch in lock["patches"]:
            path = ROOT / "runtime/patches/ge" / patch["path"]
            assert sha256_file(path) == patch["sha256"]
            assert path.read_bytes().splitlines()[0].split()[1].decode() == patch["commit"]


def test_source_refuses_changed_tree_or_patch(tmp_path, monkeypatch):
    # A private one-commit fixture, without a remote or a signing identity.
    for key in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{key}_NAME", "Fixture")
        monkeypatch.setenv(f"GIT_{key}_EMAIL", "fixture@example.invalid")
    cache = tmp_path / "fixture.git"

    def git(*args, data=None):
        return subprocess.check_output(["git", "-C", cache, *args], input=data).decode().strip()

    cache.mkdir()
    git("init", "-q", "--bare")
    tree = git("mktree", data=b"")
    commit = git("-c", "commit.gpgSign=false", "commit-tree", tree, "-m", "fixture")
    git("update-ref", "refs/heads/locked", commit)
    lock = dict(id="fixture", source=dict(commit=commit, tree=tree), patches=[],
                tree="0" * 40, sourceDateEpoch=0)
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(ValueError, match="expected 0000"):
        build["source"](tmp_path, work, lock)
    lock["patches"] = [dict(path="umu-sigint.patch", sha256="0" * 64)]
    with pytest.raises(ValueError, match="umu-sigint.patch"):
        build["source"](tmp_path, tmp_path, lock)


@pytest.mark.parametrize("member", ["umu/__main__.py", "native.so", "pkg.data/scripts/foo"])
def test_launcher_rejects_collisions_and_unexpected_wheel_layouts(tmp_path, monkeypatch, member):
    monkeypatch.setitem(build["launcher"].__globals__, "run", lambda *args, **kwargs: None)
    (tmp_path / "umu").mkdir()
    (tmp_path / "umu/__main__.py").write_bytes(b"")
    (tmp_path / "dist").mkdir()
    with zipfile.ZipFile(tmp_path / "dist/umu_launcher-1-py3-none-any.whl", "w") as z:
        z.writestr("umu/__main__.py", b"")
    dep = tmp_path / "dep.whl"
    with zipfile.ZipFile(dep, "w") as z:
        z.writestr(member, b"")
    lock = dict(build={}, runtime={dep.name: sha256_file(dep)}, source={"version": "1"})
    with pytest.raises(ValueError, match="unexpected wheel member"):
        build["launcher"](tmp_path, tmp_path, tmp_path, lock)
