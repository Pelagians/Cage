"""Offline checks for editor trials and portal mappings."""
import json
import os
from pathlib import Path

import pytest

from artifact import storage
from runtime import desktop_launch as cage
from runtime.shared_flatpak import workspace as ws
from tests.test_first_launch import allow


@pytest.fixture
def grant(tmp_path, monkeypatch):
    root = tmp_path / "data"
    docs = root / "prefix" / ws.DOCUMENTS
    docs.mkdir(parents=True)
    folder = tmp_path / "doc/61azwUd72WfVbLgOs90f_Q/Workspace"
    folder.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setattr(ws, "select_directory", lambda: folder)
    monkeypatch.setattr(ws.subprocess, "call", lambda *args: 0)
    with cage.lifecycle_lock(root):
        yield root, docs, folder


@pytest.mark.parametrize("fault", ["revoked", "detached", "replaced", "link", "marker", "receipt", "parent"])
def test_no_fallback(grant, monkeypatch, fault):
    root, docs, folder = grant
    assert ws.bind(root, "prefix", check=allow) == folder
    (docs / "original").write_bytes(b"original")
    if fault == "revoked":
        monkeypatch.setattr(os, "access", lambda *_: False)
    elif fault in {"detached", "replaced"}:
        folder.rename(folder.with_name("detached"))
        if fault == "replaced":
            folder.mkdir()
    elif fault == "marker":
        next(folder.glob(".cage-*")).write_bytes(b"bad")
    elif fault == "link":
        docs.unlink()
        docs.symlink_to(folder.parent)
    elif fault == "parent":
        docs.parent.rename(docs.parent.with_name("old"))
        docs.parent.symlink_to(docs.parent.with_name("old"))
    else:
        (root / "workspace.json").unlink()
    with pytest.raises((storage.StorageError, cage.DesktopError)):
        ws.bind(root, "prefix", check=allow)
    assert next(folder.parent.glob("*/original")).read_bytes() == b"original"


@pytest.mark.parametrize("fault", ["cancel", "copy", "renamed", "swap", "case", "race"])
def test_interrupted_import_retries_in_same_workspace(grant, monkeypatch, fault):
    root, docs, folder = grant
    (docs / "story").write_bytes(b"private")

    def confirm(*args):
        if fault == "swap":
            folder.rename(folder.with_name("original"))
            folder.mkdir()
        if fault == "case":
            (folder / "STORY").write_bytes(b"other")
        return int(fault == "cancel")

    def interrupt(source, dest):
        dest.write(source.read(1))
        raise OSError("full")

    with monkeypatch.context() as patch:
        patch.setattr(ws.subprocess, "call", confirm)
        if fault == "copy":
            patch.setattr(ws.shutil, "copyfileobj", interrupt)
        elif fault == "renamed":
            patch.setattr(Path, "symlink_to", lambda *_: (_ for _ in ()).throw(OSError("cut")))
        elif fault == "race":
            publish = ws.publish

            def concurrent(fd, temp, name):
                (folder / name).write_bytes(b"other")
                publish(fd, temp, name)
            patch.setattr(ws, "publish", concurrent)
        if fault == "case":
            ws.bind(root, "prefix", check=allow)
        else:
            with pytest.raises((OSError, storage.StorageError, cage.DesktopError)):
                ws.bind(root, "prefix", check=allow)
    if fault in {"cancel", "copy", "swap"}:
        assert not (folder / "story").exists()
    if fault == "swap":
        folder.rmdir()
        folder.with_name("original").rename(folder)
    for _ in range(2):
        assert ws.bind(root, "prefix", check=allow) == folder
        assert docs.is_symlink()
    assert (root / "previous-documents/story").read_bytes() == b"private"
    if fault in {"case", "race"}:
        assert (folder / ("STORY" if fault == "case" else "story")).read_bytes() == b"other"
        assert (docs / "story (recovered 1)").read_bytes() == b"private"
        assert not (docs / "story (recovered 2)").exists()
    else:
        assert (docs / "story").read_bytes() == b"private"


def test_atomic_save_and_generation_replacement(grant):
    root, docs, folder = grant
    ws.bind(root, "prefix", check=allow)
    (folder / "file").write_bytes(b"old")
    new = root / "new"
    for src, dest in [(root / "prefix", new), (new, root / "rollback")]:
        cage._migrate_paths(src, dest, ["drive_c/users/*/Documents"], replace_missing=True,
                            external_documents=True, workspace=folder)
        ws.verify(root, dest, folder)
        cage.configure_managed_drives(dest, {"CAGE_WINE_DRIVES": json.dumps({"D": str(folder)})})
        drive = dest / "dosdevices/d:"
        assert drive.readlink() == folder
        with (src / ws.DOCUMENTS / "file").open("rb") as reader:
            before = (folder / "file").read_bytes()
            (drive / "save.tmp").write_bytes(before + b"!")
            (drive / "save.tmp").replace(drive / "file")
            assert reader.read() == before
            assert (docs / "file").read_bytes() == before + b"!"
        cage._flush_tree(dest)
    assert not any("file" in files for _, _, files in os.walk(root))
    assert (folder / "file").read_bytes() == b"old!!"


@pytest.mark.parametrize("fault", ["detached", "replaced", "during-copy"])
def test_trial_keeps_previous_receipt_on_lost_grant(grant, monkeypatch, fault):
    from tests.test_first_launch import publish_trial

    root, docs, folder = grant
    ws.bind(root, "prefix", check=allow)
    launch = dict(state={"managerVersion": 1}, seedDigest=cage.digest_json([]), target={"version": "B"},
                  desktop={"updates": {"documents": ["drive_c/users/*/Documents"]}})
    identity = cage.plan_identity(launch)
    old, new = ("generations/" + c * 32 for c in "bc")

    def pending(name):
        cage._write_state_record(root / "transaction.json", dict(
            status="preparing", action="update", previous="prefix", candidate=name))
        return dict(active=name, previous="prefix", generations=[dict(prefix="prefix", identity=identity),
                    dict(prefix=name, identity=identity)])

    local = root / old / ws.DOCUMENTS
    local.mkdir(parents=True)
    (local / "story").write_bytes(b"private")
    cage._write_state_record(root / old / ".cage-state.json", identity)
    publish_trial(root, root / old, pending(old), [])
    receipt = root / "editor-trial.json"
    prior = receipt.read_bytes()
    alias = root / new / ws.DOCUMENTS
    alias.parent.mkdir(parents=True)
    alias.symlink_to(folder)

    def detach():
        folder.rename(folder.with_name("detached"))
        if fault != "detached":
            folder.mkdir()

    if fault == "during-copy":
        publish = ws.publish

        def interrupt(*args):
            publish(*args)
            detach()

        monkeypatch.setattr(ws, "publish", interrupt)
    else:
        detach()
    with pytest.raises(cage.DesktopError):
        publish_trial(root, root / new, pending(new), [], folder=folder)
    assert receipt.read_bytes() == prior
    assert (local / "story").read_bytes() == b"private"
    assert not (folder / "story").exists()
    assert folder.exists() == (fault != "detached")


@pytest.mark.parametrize("alias", ["../../flatpak/doc", "../../elsewhere/doc"])
def test_portal_accepts_only_exact_runtime_alias(monkeypatch, alias):
    base = Path("/run/user") / str(os.getuid()) / "doc"
    target = base / "id_42-Mixed/Folder"
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(base.parent))
    monkeypatch.setattr(Path, "is_symlink", lambda path: path == base)
    monkeypatch.setattr(Path, "readlink", lambda _: Path(alias))
    monkeypatch.setattr(Path, "is_dir", lambda _: True)
    monkeypatch.setattr(os, "access", lambda *_: True)
    if alias == "../../flatpak/doc":
        mounted = Path("/run/flatpak/doc/id_42-Mixed/Folder")
        assert ws.directory(target) == ws.directory(mounted) == mounted
    else:
        with pytest.raises(storage.StorageError):
            ws.directory(target)


def test_rollback_predating_grant_never_copies_legacy_documents(grant, monkeypatch):
    root, docs, folder = grant
    (docs / "old").write_bytes(b"legacy")
    name = "generations/" + "a" * 32
    current = root / name
    (current / ws.DOCUMENTS).mkdir(parents=True)
    ws.bind(root, name, check=allow)
    (folder / "new").write_bytes(b"today")
    policy = dict(profile="editor/v1", settings=[], documents=["drive_c/users/*/Documents"])
    plan = dict(state={"managerVersion": 1}, desktop={"updates": policy}, target={"version": "A"},
                launch={"entrypoint": "C:/editor.exe"}, seedDigest="1" * 64)
    entries = []
    for prefix, version in (("prefix", "A"), (name, "B")):
        identity = cage.plan_identity(dict(plan, target={"version": version}))
        entries.append(dict(prefix=prefix, identity=identity))
        (root / prefix / "drive_c/editor.exe").write_bytes(b"exe")
        cage._write_state_record(root / prefix / ".cage-state.json", identity)
    cage._write_state_record(root / "state.json", dict(schemaVersion="cage.desktop-generations/v1",
                             active=name, previous="prefix", generations=entries))
    copy = cage.copy_file

    def checked_copy(source, target):
        assert not Path(source).is_relative_to(docs)
        return copy(source, target)

    monkeypatch.setattr(cage, "copy_file", checked_copy)
    rollback, record = cage.prepare_generation(None, None, root, entries[0]["identity"], plan,
                                               "rollback", workspace=folder)
    cage.commit_generation(root, record)
    assert (docs / "old").read_bytes() == b"legacy"
    assert (rollback / ws.DOCUMENTS / "new").samefile(folder / "new")
    assert not (rollback / ws.DOCUMENTS / "old").exists()


def test_withdrawal_while_choosing_workspace_leaves_both_directories_unchanged(grant):
    root, docs, folder = grant

    def deny():
        raise cage.DesktopError("policy changed")

    with pytest.raises(cage.DesktopError, match="policy changed"):
        ws.bind(root, "prefix", check=deny)
    assert docs.is_dir() and not docs.is_symlink()
    assert not (root / "workspace.json").exists()
    assert not any(folder.iterdir())
