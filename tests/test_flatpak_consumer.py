"""Private desktop proof state and borrowed Flatpak installations."""
import json
import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

import pytest

from scripts.flatpak_consumer import private_home
from scripts.qualification import qualification


def test_independent_consumer_homes(tmp_path, evidence):
    variables = ("HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
                 "XDG_RUNTIME_DIR", "FLATPAK_USER_DIR", "FLATPAK_SYSTEM_DIR")
    original = os.environ.copy()
    with qualification(evidence) as first:
        home = private_home(first)
        assert Path.home() == home
        assert all(Path(os.environ[name]).is_relative_to(first) for name in variables)
        store = Path(os.environ["FLATPAK_USER_DIR"])
        (store / "donor").touch()
        (home / "Documents/saved").touch()
        with qualification(tmp_path / "second") as second:
            private_home(second, runtime=False)
            assert all(Path(os.environ[name]).is_relative_to(second) for name in variables
                       if name != "XDG_RUNTIME_DIR")
            assert Path(os.environ["XDG_RUNTIME_DIR"]).is_relative_to(first)
            assert not list(Path(os.environ["FLATPAK_USER_DIR"]).iterdir())
            with pytest.raises(FileExistsError):
                private_home(second)
        assert not second.exists() and (store / "donor").exists() and (home / "Documents/saved").exists()
    assert not first.exists()
    assert os.environ == original


@pytest.mark.skipif(not shutil.which("flatpak"), reason="native Flatpak required")
def test_empty_private_installations_are_searchable(evidence):
    with qualification(evidence) as work:
        home = private_home(work)
        assert (home / "system/repo/config").is_file()
        assert not subprocess.check_output(["flatpak", "list", "--app", "--columns=ref,origin,installation"]).strip()
        assert not subprocess.check_output(["flatpak", "remotes"]).strip()


@pytest.mark.skipif(not shutil.which("flatpak"), reason="native Flatpak required")
def test_failed_installed_proof_leaves_borrowed_store_and_home(tmp_path, evidence, failed_proof):
    # No display access, installation, pre-existing desktop entry or network.
    (tmp_path / "flatpak").symlink_to(shutil.which("flatpak"))
    store = tmp_path / "borrowed"
    store.mkdir()
    (store / "input").write_bytes(b"fixture")
    stderr = failed_proof("test-flatpak.py", PATH=str(tmp_path), HOME=str(tmp_path), FLATPAK_USER_DIR=str(store),
                          FLATPAK_SYSTEM_DIR=str(tmp_path / "system"))
    assert b"installed desktop entry missing" in stderr
    assert "installed desktop entry missing" in (evidence / "qualification.log").read_text()
    assert (store / "input").read_bytes() == b"fixture"
    assert not (tmp_path / "Documents").exists()


@pytest.mark.skipif(not shutil.which("flatpak"), reason="native Flatpak required")
def test_managed_user_runtime_import_is_offline_and_preserves_donor(tmp_path, evidence):
    from scripts.flatpak_consumer import install_pinned_platform

    def flatpak(*args):
        return subprocess.check_output(["flatpak", *args], timeout=30, text=True).strip()

    with patch.dict(os.environ, TMPDIR=str(tmp_path)):
        os.environ.pop("DBUS_SESSION_BUS_ADDRESS", None)
        private_home(tmp_path)
        donor = Path(os.environ["FLATPAK_USER_DIR"])
        runtime, arch = "org.example.Cage.TestRuntime", flatpak("--default-arch")
        ref = f"{runtime}/{arch}/stable"
        tree = tmp_path / "platform"
        (tree / "files").mkdir(parents=True)
        (tree / "files/fixture").write_text("offline runtime")
        (tree / "metadata").write_text(f"[Runtime]\nname={runtime}\nruntime={ref}\nsdk={ref}\n")
        repo = tmp_path / "repo"
        flatpak("build-export", "--runtime", "--files=files", repo, tree, "stable")
        flatpak("remote-add", "--user", "--no-gpg-verify", "fixture", repo)
        flatpak("install", "--user", "--noninteractive", "-y", "--no-related", "fixture", "runtime/" + ref)
        commit = flatpak("info", "--user", "--show-commit", ref)
        target = dict(platform=runtime, architecture=arch, branch="stable", platformCommit=commit)
        with qualification(evidence) as work:
            private_home(work)
            with pytest.raises(ValueError, match="wrong pinned"):
                install_pinned_platform(work, donor, dict(target, platformCommit="0" * 64))
            receipt = evidence / "runtime.json"
            install_pinned_platform(work, donor, target, receipt)
            assert flatpak("info", "--user", "--show-commit", ref) == commit
            assert not (work / "platform.flatpak").exists()
        assert not work.exists()
        assert json.loads(receipt.read_bytes()) == dict(expected=commit, observed=commit)
        assert flatpak("info", "--user", "--show-commit", ref) == commit
