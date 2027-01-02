"""Offline tests for the opt-in signed Flatpak first-launch consumer."""
import hashlib
import io
import json
import subprocess
from unittest.mock import patch
import zipfile

import pytest

from builder import pipeline
from runtime.shared_flatpak import first_launch as pilot
from runtime.shared_flatpak.chocolatey import acquisition
from runtime.desktop_launch import DesktopError

APP = "org.example.Cage.Portable"
REF = "org.example.Cage.Wine/x86_64/11"
COMMIT = "a" * 64
EXE = "C:/Program Files/Portable/app.exe"
PIN = hashlib.sha256(b"application").hexdigest()


def allow(operation=None):
    if operation:
        return operation()


def recipe():
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(zipfile.ZipInfo("app.exe"), b"application")
    raw = dict(schemaVersion="cage.app/v0", name="portable", version="1",
               runtime=dict(provider="wine", version="11.0", network="none"),
               desktop=dict(id=APP, name="Portable", summary="Local proof", license="MIT",
                            homepage="https://example.org/", documentsDirectory="Cage"),
               launch=dict(entrypoint=EXE),
               sources=[dict(id="local", type="archive", policy="bring-your-own-files",
                             path="sources/payload.zip", sha256=hashlib.sha256(stream.getvalue()).hexdigest())],
               modules=[dict(type="files", mappings=[dict(source="sources/local/media",
                             target="C:/Program Files/Portable", mode="merge")]),
                        dict(type="check", file=dict(path=EXE, sha256=PIN))])
    return raw, stream.getvalue()


def mounted():
    return (f"[Application]\nname={APP}\nruntime=runtime/{REF}\n"
            f"[Instance]\napp-commit={'b' * 64}\nruntime-commit={COMMIT}\n")


def test_recompile_and_verify_local_copy(tmp_path):
    raw, payload = recipe()
    envelope, manifest, plan, script = pilot.compile_plan(raw, REF, COMMIT)
    assert pilot.verify_delivery(pilot.canonical(envelope), mounted())[1:] == (plan, script, None)
    assert "commands" not in json.dumps(envelope) and "baseCommit" not in plan["target"]
    assert plan["inputs"] == {"sources/local/media": "local"}
    assert plan["operationsDigest"] == pilot.digest_json(pipeline.build_plan(manifest))
    assert hashlib.sha256(script.encode()).hexdigest() == plan["buildScriptSha256"]
    assert "/opt/cage" not in script and "/workspace/" not in script
    assert "/var/tmp/cage-first-launch/inputs" in script
    assert "/var/tmp/cage-first-launch/bundle" in script
    local = tmp_path / "payload.zip"
    local.write_bytes(payload)
    inputs = pilot.stage(local, manifest, plan, tmp_path / "scratch")
    local.write_bytes(b"changed")
    assert (inputs / "sources/local/media/app.exe").read_bytes() == b"application"


@pytest.mark.parametrize("change", ["app", "ref", "commit", "policy", "args", "unknown", "duplicate", "pin", "digest", "order"])
def test_delivery_mismatch(change):
    envelope = pilot.compile_plan(recipe()[0], REF, COMMIT)[0]
    info = mounted()
    if change in {"app", "ref", "commit"}:
        info = info.replace({"app": APP, "ref": REF, "commit": COMMIT}[change], "different")
    elif change == "policy":
        envelope["recipe"]["sources"][0]["policy"] = "redistributable"
    elif change == "args":
        envelope["recipe"]["launch"]["args"] = ["-ro"]
    elif change == "pin":
        envelope["recipe"]["sources"][0]["sha256"] = "c" * 64
    elif change == "order":
        envelope["recipe"]["modules"].reverse()
    elif change == "digest":
        envelope["constructionDigest"] = "c" * 64
    elif change == "unknown":
        envelope["commands"] = ["true"]
    body = pilot.canonical(envelope)
    if change == "duplicate":
        body = b'{"recipe":{},' + body[1:]
    with pytest.raises(DesktopError):
        pilot.verify_delivery(body, info)


@pytest.mark.parametrize("optional", [False, True])
def test_signature_failure_precedes_parsing_and_state(tmp_path, optional):
    path = tmp_path / "plan.json"
    path.write_bytes(b"not JSON")
    results = [subprocess.CalledProcessError(2, "gpgv")]
    failed = path
    if optional:
        primary, approval = reviewed_pair()
        path.write_bytes(pilot.canonical(primary))
        failed = tmp_path / "overlap.json"
        failed.write_bytes(pilot.canonical(approval))
        results.insert(0, None)
    with (patch.object(pilot, "DELIVERY", path),
          patch.object(pilot.subprocess, "run", side_effect=results) as run,
          patch.object(pilot, "verify_delivery") as verify, pytest.raises(subprocess.CalledProcessError)):
        pilot.authenticate(mounted())
    assert run.call_args.kwargs["input"] == failed.read_bytes()
    verify.assert_not_called()


@pytest.mark.parametrize("change", ["inline", "mount", "check", "environment"])
def test_out_of_scope_recipe(change):
    raw = recipe()[0]
    if change == "inline":
        raw["modules"][0]["mappings"].append(dict(target="C:/extra.txt", content="inline"))
    elif change == "mount":
        raw["launch"]["args"] = ["/workspace/foo"]
    elif change == "check":
        del raw["modules"][1]["file"]["sha256"]
    else:
        raw["launch"]["env"] = {"BASH_ENV": "local"}
    with pytest.raises(ValueError):
        pilot.compile_plan(raw, REF, COMMIT)


def test_linked_and_wrong_archive_rejected_before_extraction(tmp_path):
    raw, payload = recipe()
    _, manifest, plan, _ = pilot.compile_plan(raw, REF, COMMIT)
    local = tmp_path / "payload.zip"
    local.write_bytes(payload + b"extra")
    link = tmp_path / "link"
    link.symlink_to(local)
    with patch.object(pilot, "stage_media") as extract:
        for path in (local, link, tmp_path / "missing"):
            with pytest.raises(DesktopError):
                pilot.stage(path, manifest, plan, tmp_path / (path.name + ".work"))
        extract.assert_not_called()


@pytest.mark.parametrize("path", ["../payload", "/outside", "https://example.org/file", "sources//payload.zip"])
def test_rejects_noncanonical_portable_input(path):
    raw, _ = recipe()
    raw["sources"][0]["path"] = path
    with pytest.raises(ValueError):
        pilot.compile_plan(raw, REF, COMMIT)


def test_rejects_second_archive():
    raw, _ = recipe()
    raw["sources"].append(dict(raw["sources"][0], id="other", path="other.zip", sha256="f"*64))
    with pytest.raises(DesktopError, match="one portable source"):
        pilot.compile_plan(raw, REF, COMMIT)


def test_copy_budget_precedes_extraction(tmp_path):
    raw, payload = recipe()
    _, manifest, plan, _ = pilot.compile_plan(raw, REF, COMMIT)
    local = tmp_path / "payload.zip"
    local.write_bytes(payload)
    with patch.object(pilot, "ZIP_LIMIT", len(payload) - 1), patch.object(pilot, "stage_media") as extract:
        with pytest.raises(DesktopError, match="limit"):
            pilot.stage(local, manifest, plan, tmp_path / "work")
        extract.assert_not_called()


OTHER = "b" * 64


def reviewed_pair():
    primary, _, plan, _ = pilot.compile_plan(recipe()[0], REF, COMMIT)
    decision, _ = pilot.compile_overlap(primary, plan, OTHER)
    return primary, decision


def test_overlap_verifies_with_one_operation_plan():
    primary, approval = reviewed_pair()
    with patch.object(pipeline, "build_plan", wraps=pipeline.build_plan) as build:
        _, plan, script, alternate = pilot.verify_delivery(
            pilot.canonical(primary), mounted(), pilot.canonical(approval))
    build.assert_called_once()
    _, _, expected, expected_script = pilot.compile_plan(primary["recipe"], REF, OTHER)
    assert alternate == expected and script == expected_script
    assert approval == dict(schemaVersion="cage.flatpak-runtime-overlap/v1",
                            primarySha256=hashlib.sha256(pilot.canonical(primary)).hexdigest(),
                            alternateCommit=OTHER, alternateDigest=pilot.digest_json(expected),
                            allowAlternateMount=False, reusePrefixes=True)
    assert plan["target"]["commit"] == COMMIT


@pytest.mark.parametrize("mount,reuse", [(True, True), (True, False), (False, False), (0, True), (False, 1),
                                          (False, "false")])
def test_overlap_only_permits_explicit_reuse(mount, reuse):
    primary, approval = reviewed_pair()
    approval.update(allowAlternateMount=mount, reusePrefixes=reuse)
    with pytest.raises(DesktopError):
        pilot.verify_delivery(pilot.canonical(primary), mounted(), pilot.canonical(approval))


def test_reuse_never_authorizes_an_alternate_mount():
    primary, approval = reviewed_pair()
    for decision in (None, pilot.canonical(approval)):
        with pytest.raises(DesktopError, match="mounted"):
            pilot.verify_delivery(pilot.canonical(primary), mounted().replace(COMMIT, OTHER), decision)


@pytest.mark.parametrize("change", ["third", "app", "branch", "recipe", "digest", "duplicate", "extra"])
def test_overlap_is_bound_to_one_exact_pair(change):
    primary, approval = reviewed_pair()
    info = mounted()
    if change == "third":
        info = info.replace(COMMIT, "c" * 64)
    elif change == "app":
        info = info.replace(APP, APP + "Other")
    elif change == "branch":
        info = info.replace(REF, REF + "candidate")
    elif change == "recipe":
        primary = pilot.compile_plan(dict(primary["recipe"], version="2"), REF, COMMIT)[0]
    elif change == "digest":
        approval["alternateDigest"] = "0" * 64
    elif change == "extra":
        approval["anotherCommit"] = "d" * 64
    raw = pilot.canonical(approval)
    if change == "duplicate":
        raw = b'{"reusePrefixes":false,' + raw[1:]
    with pytest.raises(DesktopError):
        pilot.verify_delivery(pilot.canonical(primary), info, raw)


@pytest.mark.parametrize("other", [COMMIT, "*"])
def test_no_implicit_runtime_approval(other):
    primary, _, plan, _ = pilot.compile_plan(recipe()[0], REF, COMMIT)
    with pytest.raises(DesktopError):
        pilot.compile_overlap(primary, plan, other)


def test_seed_is_private_until_migration_and_removed_on_interruption(tmp_path):
    raw, payload = recipe()
    local = tmp_path / "payload.zip"
    local.write_bytes(payload)
    scratch = tmp_path / "scratch"
    with patch.object(pilot, "SCRATCH", scratch), patch.object(pilot, "admit_construction"):
        _, manifest, plan, script = pilot.compile_plan(raw, REF, COMMIT)

        def build(*args, **kwargs):
            assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["stdout"] == 2
            (scratch / "bundle/prefix/dosdevices").mkdir()
            (scratch / "bundle/prefix/drive_c/file").write_bytes(b"seed")
            from unittest.mock import MagicMock
            child = MagicMock()
            child.__enter__.return_value.wait.return_value = 0
            return child

        with patch.object(pilot.subprocess, "Popen", side_effect=build), pytest.raises(InterruptedError), \
                patch("compat.static_analysis.pe_file_machine", return_value=0x8664):
            with pilot.prepared_seed(local, manifest, plan, script, 1, owner=tmp_path, check=allow) as (seed, inventory):
                pilot.desktop.verify_inventory(seed, inventory)
                assert (seed / "drive_c/file").read_bytes() == b"seed"
                assert not (seed / ".cage-state.json").exists()
                raise InterruptedError
        assert not scratch.exists()
        assert local.read_bytes() == payload
        scratch.mkdir()
        (scratch / "keep").write_text("untouched")
        with pytest.raises(DesktopError, match="existing construction"), pilot.prepared_seed(local, manifest, plan, script, 1, owner=tmp_path, check=allow):
            pytest.fail("existing scratch directory was reused")
        assert (scratch / "keep").read_text() == "untouched"


@pytest.mark.parametrize("after", [False, True])
@pytest.mark.parametrize("file", ["run.sh", "build-plan.json", "windows_paths.py", "wine_prefix.py",
                                  "media.py", "manifest.cage.json", "input"])
def test_first_launch_rejects_staging_drift(tmp_path, monkeypatch, file, after):
    from builder.desktop_construction import verify_staging

    raw, data = recipe()
    local = tmp_path / "payload.zip"
    local.write_bytes(data)
    scratch = tmp_path / "scratch"
    monkeypatch.setattr(pilot, "SCRATCH", scratch)
    _, manifest, plan, script = pilot.compile_plan(raw, REF, COMMIT)

    def inspect(bundle, plan, inputs, inventory):
        if child.called == after:
            path = bundle / "build" / file
            if file == "input":
                path = inputs / "sources/local/media/app.exe"
            elif file == "manifest.cage.json":
                path = bundle / file
            path.write_text('{"phases":[]}')
        verify_staging(bundle, plan, inputs, inventory)

    with patch.object(pilot, "admit_construction"), patch.object(pilot.subprocess, "Popen") as child, \
            patch("compat.static_analysis.pe_file_machine", return_value=0x8664), \
            patch.object(pilot, "verify_staging", inspect):
        child.return_value.__enter__.return_value.wait.return_value = 0
        with pytest.raises(DesktopError, match="changed|inventory mismatch"), \
                pilot.prepared_seed(local, manifest, plan, script, 1, owner=tmp_path, check=allow):
            pytest.fail("changed staging was accepted")
        assert child.call_count == int(after)
    assert not scratch.exists() and local.read_bytes() == data


@pytest.mark.parametrize("damage", ["cancel", "link", "foreign", "marker", "inode", "retry"])
def test_desktop_retry_only_reclaims_matching_private_work(tmp_path, damage):
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    keep = scratch / "keep"
    keep.write_text("never execute")
    token = dict(nonce="b" * 32, inode=scratch.stat().st_ino + (damage == "inode"))
    pilot.desktop._write_state_record(scratch / ".owner", token)
    if damage != "foreign":
        pilot.desktop._write_state_record(tmp_path / "work.json", token)
    if damage == "marker":
        (scratch / ".owner").write_text("{}")
    if damage == "link":
        scratch.rename(tmp_path / "foreign")
        scratch.symlink_to(tmp_path / "foreign")

    def confirm():
        assert damage in {"cancel", "retry"}
        if damage == "cancel":
            raise DesktopError("paused")

    with patch.object(pilot, "SCRATCH", scratch):
        if damage == "retry":
            pilot.recover_construction(tmp_path, {}, confirm, app_commit=COMMIT)
            assert not scratch.exists() and not (tmp_path / "work.json").exists()
        else:
            with pytest.raises(DesktopError):
                pilot.recover_construction(tmp_path, {}, confirm, app_commit=COMMIT)
            assert keep.read_text() == "never execute"


@pytest.mark.parametrize("crash", ["state", "origin", "changed", "wrong-release"])
def test_desktop_crash_after_promotion_checks_exact_unlaunched_seed(tmp_path, crash):
    seed = tmp_path / "seed"
    (seed / "drive_c").mkdir(parents=True)
    (seed / "drive_c/app.exe").write_bytes(b"pinned")
    inv = pilot.desktop.inventory_tree(seed)
    launch = dict(target={"version": "11.0"}, state=dict(managerVersion=1), constructionDigest="a" * 64)
    write = pilot.desktop._write_state_record

    def fail(path, value):
        if path.name == ("state.json" if crash == "state" else "origin.json"):
            raise InterruptedError
        write(path, value)

    from contextlib import nullcontext
    with patch.object(pilot, "SCRATCH", tmp_path / "work"), patch.object(
            pilot, "prepared_seed", return_value=nullcontext((seed, inv))):
        with patch.object(pilot.desktop, "_write_state_record", side_effect=fail), pytest.raises(InterruptedError):
            pilot.construct(None, None, None, None, tmp_path, launch, 1,
                            check=allow, app_commit=COMMIT)
        prefix = tmp_path / "prefix"
        inode = prefix.stat().st_ino
        if crash == "changed":
            (prefix / "drive_c/app.exe").write_bytes(b"changed")
        if crash == "wrong-release":
            launch["constructionDigest"] = "b" * 64
        if crash in {"changed", "wrong-release"}:
            with pytest.raises(DesktopError):
                pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
            assert not (tmp_path / "origin.json").exists()
        else:
            pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
            receipt = json.loads((tmp_path / "origin.json").read_bytes())
            assert receipt["identity"] == json.loads((tmp_path / "state.json").read_bytes())
            assert not (tmp_path / "origin.pending").exists()
        assert prefix.stat().st_ino == inode


@pytest.mark.parametrize("interrupt", [True, False])
def test_durable_seed_flush_precedes_first_promotion(tmp_path, interrupt):
    root, seed = tmp_path / "app", tmp_path / "seed"
    (seed / "drive_c").mkdir(parents=True)
    (seed / "drive_c/program").write_bytes(b"verified")
    inventory = pilot.desktop.inventory_tree(seed)
    identity = {"seedDigest": pilot.digest_json(inventory)}
    flush = pilot.desktop._flush_tree

    def check(partial):
        assert partial == root / "prefix.partial"
        assert not (root / "prefix").exists() and not (root / "state.json").exists()
        assert json.loads((partial / ".cage-state.json").read_bytes()) == identity
        if interrupt:
            raise OSError("flush failed")
        flush(partial)

    with patch.object(pilot.desktop, "_flush_tree", side_effect=check) as before:
        if interrupt:
            with pytest.raises(OSError, match="flush failed"):
                pilot.desktop.initialize_state(seed, inventory, root, identity, durable=True)
            assert not (root / "prefix").exists() and not (root / "state.json").exists()
        else:
            pilot.desktop.initialize_state(seed, inventory, root, identity, durable=True)
        before.assert_called_once_with(root / "prefix.partial")
    pilot.desktop.initialize_state(seed, inventory, root, identity, durable=True)
    assert (root / "prefix/drive_c/program").read_bytes() == b"verified"


@pytest.mark.parametrize("point", ["rename", "child", "recursive", "marker", "directory", "done"])
def test_resume_discard_only_for_owned_scratch(tmp_path, point):
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    child = scratch / "bundle"
    child.mkdir()
    (child / "one").write_bytes(b"partial")
    other = tmp_path / (".cage-discard-" + "a" * 32)
    other.mkdir()
    (other / "keep").write_bytes(b"unrelated")
    (scratch / "alias").symlink_to(other)
    work = tmp_path / "work.json"
    token = dict(nonce="b" * 32, inode=scratch.stat().st_ino)
    retired = tmp_path / (".cage-discard-" + token["nonce"])
    for receipt in (work, scratch / ".owner"):
        pilot.desktop._write_state_record(receipt, token)
    sync = pilot._sync_directory

    def interrupt(path):
        if (point == "rename" and retired.exists() and path == tmp_path
                or point == "recursive" and path == retired
                or point == "directory" and not retired.exists() and work.exists()
                or point == "done" and not work.exists()):
            raise OSError("cut")
        sync(path)

    with patch.object(pilot, "SCRATCH", scratch):
        with patch.object(pilot, "_sync_directory", side_effect=interrupt):
            if point == "child":
                def partial(path, *, dir_fd):
                    (retired / path / "one").unlink()
                    raise OSError("cut")

                with patch.object(pilot.shutil, "rmtree", side_effect=partial):
                    with pytest.raises(OSError, match="cut"):
                        pilot._discard_work(work)
                assert (retired / "bundle").is_dir() and (retired / ".owner").is_file()
            elif point == "marker":
                with patch.object(type(scratch), "rmdir", side_effect=OSError("cut")):
                    with pytest.raises(OSError):
                        pilot._discard_work(work)
                assert not (retired / ".owner").exists()
            else:
                with pytest.raises(OSError, match="cut"):
                    pilot._discard_work(work)
        assert work.exists() == (point != "done")
        for _ in range(2):
            pilot.recover_construction(tmp_path, {}, lambda: pytest.fail("already retired"), app_commit=COMMIT)
        assert not scratch.exists() and not retired.exists() and not work.exists()
        assert (other / "keep").read_bytes() == b"unrelated"


@pytest.mark.parametrize("damage", ["inode", "missing", "bad", "nonce", "both", "link"])
def test_unknown_retired_scratch_is_never_pruned(tmp_path, damage):
    scratch = tmp_path / "scratch"
    retired = tmp_path / (".cage-discard-" + "b" * 32)
    retired.mkdir(mode=0o700)
    token = dict(nonce="b" * 32, inode=retired.stat().st_ino + (damage == "inode"))
    work = tmp_path / "work.json"
    pilot.desktop._write_state_record(work, token if damage != "nonce" else dict(token, nonce="../other"))
    if damage != "missing":
        pilot.desktop._write_state_record(retired / ".owner", {} if damage == "bad" else token)
    (retired / "keep").write_text("foreign")
    if damage == "both":
        scratch.mkdir(mode=0o700)
    if damage == "link":
        retired.rename(tmp_path / "external")
        retired.symlink_to(tmp_path / "external")
    with patch.object(pilot, "SCRATCH", scratch), pytest.raises(DesktopError):
        pilot.recover_construction(tmp_path, {}, lambda: pytest.fail("foreign work"), app_commit=COMMIT)
    assert (retired / "keep").read_text() == "foreign" and work.exists()


def pending_trial(root, name, inventory, *, migration=True):
    cage = pilot.desktop
    launch = dict(state={"managerVersion": 1}, seedDigest=cage.digest_json(inventory), target={"version": "B"},
                  desktop={"updates": {"documents": ["drive_c/users/*/Documents"]}})
    identity = cage.plan_identity(launch)
    first = cage.plan_identity(dict(launch, target={"version": "A"})) if migration else identity
    entry = dict(prefix=name, identity=identity, action="update")
    if migration:
        entry["runtimeMigration"] = {"from": first, "toRuntimeDigest": identity["runtimeDigest"]}
    cage._write_state_record(root / name / ".cage-state.json", identity)
    cage._write_state_record(root / "transaction.json", cage.generation_transaction(entry, "prefix", "preparing"))
    return dict(schemaVersion="cage.desktop-generations/v1", active=name, previous="prefix",
                generations=[dict(prefix="prefix", identity=first), entry])


def publish_trial(root, prefix, pending, inventory, folder=None):
    from runtime.shared_flatpak import launch as editor

    parent = dict(active=pending["previous"], generations=pending["generations"][:-1])
    prior = editor.retirement.interrupted_trial(root, parent)
    editor.editor_trial(root, parent, prefix, pending, inventory, folder, prior=prior,
                        check=allow)


@pytest.mark.parametrize("fault", ["cancel", "identity", "edge", "traversal", "source-link",
                                   "dest-link", "hardlink", "program", "copy", "flush", "success"])
def test_interrupted_editor_documents(tmp_path, monkeypatch, fault):
    from artifact.storage import StorageError
    from runtime.shared_flatpak import launch as editor

    docs = editor.workspace.DOCUMENTS
    old, new = ("generations/" + c * 32 for c in "bc")
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    source = tmp_path / old / docs
    dest = tmp_path / "doc/grant/Work"
    dest.mkdir(parents=True)
    monkeypatch.setattr(editor.workspace, "select_directory", lambda: dest)
    editor.workspace.bind(tmp_path, "prefix", check=allow)
    alias = tmp_path / new / docs
    alias.parent.mkdir(parents=True)
    alias.symlink_to(dest)
    source.mkdir(parents=True)
    for path in (source, dest):
        (path / "same.txt").write_text("untouched")
    publish_trial(tmp_path, tmp_path / old, pending_trial(tmp_path, old, []), [])
    receipt = tmp_path / "editor-trial.json"
    first = json.loads(receipt.read_bytes())
    (source / "story.txt").write_text("edits")
    (dest / "story.txt").write_text("original")
    (dest / "story (recovered 1).txt").write_text("keep")
    (source / "nested").mkdir()
    (source / "nested/new.txt").write_text("saved")
    if fault == "program":
        (source / "program.exe").write_bytes(b"MZ")
    if fault == "identity":
        (tmp_path / old / ".cage-state.json").write_text('{"seedDigest":"wrong"}')
    elif fault == "edge":
        first["previous"] = "another"
    elif fault == "traversal":
        first["candidate"] = "../external"
    elif fault == "source-link":
        (source / "link.txt").symlink_to(source / "story.txt")
    elif fault == "dest-link":
        (dest / "nested").symlink_to(source)
    elif fault == "hardlink":
        (source / "link.txt").hardlink_to(source / "story.txt")
    pilot.desktop._write_state_record(receipt, first)
    next_trial = pending_trial(tmp_path, new, [])
    with patch.object(editor.subprocess, "call", return_value=int(fault == "cancel")) as ask:
        if fault == "success":
            publish_trial(tmp_path, tmp_path / new, next_trial, [], dest)
            assert (dest / "story (recovered 2).txt").read_text() == "edits"
            assert (dest / "nested/new.txt").read_text() == "saved"
            assert len(list(dest.glob("same*"))) == 1 and not (dest / "program.exe").exists()
            assert json.loads(receipt.read_bytes())["candidate"] == new
            ask.assert_called_once()
        else:
            target, method = ((editor.workspace.shutil, "copyfileobj") if fault == "copy" else (editor.os, "fsync"))
            with patch.object(target, method, side_effect=OSError("cut")), pytest.raises(
                    OSError if fault in {"copy", "flush"} else (DesktopError, StorageError)):
                publish_trial(tmp_path, tmp_path / new, next_trial, [], dest)
            assert json.loads(receipt.read_bytes()) == first
            assert ask.call_count == int(fault in {"cancel", "copy", "flush"})
            if fault in {"cancel", "copy", "flush"}:
                # Never reuse the half-restored prefix on another retry.
                third = "generations/" + "d" * 32
                replacement = tmp_path / third / docs
                replacement.parent.mkdir(parents=True)
                replacement.symlink_to(dest)
                ask.return_value = 0
                publish_trial(tmp_path, tmp_path / third, pending_trial(tmp_path, third, []), [], dest)
                assert (replacement / "nested/new.txt").read_text() == "saved"
                assert (replacement / "story (recovered 2).txt").read_text() == "edits"
                assert json.loads(receipt.read_bytes())["candidate"] == third
    assert (dest / "story.txt").read_text() == "original"
    assert (dest / "story (recovered 1).txt").read_text() == "keep"
    assert (source / "story.txt").read_text() == "edits"



@pytest.mark.parametrize("extension", ["docx", "xlsx", "png", "wav", "zip", "bin"])
def test_opaque_recovery_preserves_both_versions(tmp_path, extension):
    from runtime.shared_flatpak import launch as editor
    source, dest = tmp_path / "src", tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    name = "test." + extension
    payload = bytes(range(256)) * 3
    (source / name).write_bytes(payload)
    (dest / name.upper()).write_bytes(b"original")
    with patch.object(editor.subprocess, "call", return_value=0):
        entries = editor.workspace.recover_documents(source, dest, check=allow)
    target = "test (recovered 1)." + extension
    assert entries == [dict(source=name, target=target, sha256=hashlib.sha256(payload).hexdigest())]
    assert (dest / name.upper()).read_bytes() == b"original"
    assert (dest / target).read_bytes() == (source / name).read_bytes() == payload


def test_partial_requires_matching_intent_and_inode(tmp_path):
    partial = tmp_path / "prefix.partial"
    partial.mkdir()
    saved = partial / "keep"
    saved.write_bytes(b"unknown")
    launch = dict(constructionDigest="d" * 64, target={}, seedDigest="b" * 64)
    identity = pilot.desktop.plan_identity(launch)
    write = pilot.desktop._write_state_record
    with patch.object(pilot, "SCRATCH", tmp_path / "scratch"):
        with pytest.raises(DesktopError, match="Unknown partial"):
            pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
        write(tmp_path / "origin.pending", dict(constructionDigest=launch["constructionDigest"], identity=identity, appCommit=COMMIT))
        with pytest.raises(DesktopError, match="Unknown partial"):
            pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
        write(tmp_path / "partial.json", dict(inode=0, identity=identity))
        with pytest.raises(DesktopError, match="Unknown partial"):
            pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
        assert saved.read_bytes() == b"unknown"
        write(tmp_path / "partial.json", dict(inode=partial.stat().st_ino, identity=identity))
        pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
        assert not partial.exists() and not (tmp_path / "partial.json").exists()


@pytest.mark.parametrize("retained", ["prefix.partial", "partial.json"])
def test_retry_with_only_one_half_of_partial_construction(tmp_path, retained):
    launch = dict(constructionDigest="d"*64, target={}, seedDigest="b"*64)
    intent = dict(constructionDigest=launch["constructionDigest"],
                  identity=pilot.desktop.plan_identity(launch), appCommit=COMMIT)
    pilot.desktop._write_state_record(tmp_path / "origin.pending", intent)
    partial = tmp_path / retained
    if retained == "prefix.partial":
        partial.mkdir(mode=0o700)
    else:
        pilot.desktop._write_state_record(partial, dict(inode=123, identity=intent["identity"]))
    inode = partial.stat().st_ino
    with patch.object(pilot, "SCRATCH", tmp_path / "scratch"):
        pilot.recover_construction(tmp_path, launch, None, app_commit=COMMIT)
    assert not partial.exists() and not (tmp_path / "origin.pending").exists()
    assert any(path.stat().st_ino == inode for path in tmp_path.iterdir())


def test_storage_admission_precedes_staging(tmp_path):
    with patch.object(pilot, "SCRATCH", tmp_path / "scratch"), patch.object(pilot, "stage") as stage, \
            patch.object(pilot.shutil, "disk_usage") as space:
        space.return_value.free = 3968 * 1024**2 - 1
        with pilot.desktop.lifecycle_lock(tmp_path) as fd, pytest.raises(DesktopError, match="Insufficient"):
            with pilot.prepared_seed(None, None, None, None, fd, owner=tmp_path, check=allow):
                pytest.fail("unexpected construction")
        stage.assert_not_called()
        assert not pilot.SCRATCH.exists() and not (tmp_path / "work.json").exists()
        space.return_value.free += 1
        pilot.admit_construction(tmp_path)


@pytest.mark.parametrize("scenario", ["normal", "interrupted", "legacy"])
@pytest.mark.parametrize("drive", ["drive_c", "pfx/drive_c"])
def test_retire_only_verified_recovered_runner_files(tmp_path, scenario, drive):
    from runtime.shared_flatpak import retirement as storage
    from runtime.shared_flatpak import launch as editor

    cage = pilot.desktop
    root = tmp_path / "state"
    names = ["generations/" + letter * 32 for letter in "ab"]
    origin, old, new = (root / name for name in ("prefix", *names))
    for prefix in (origin, old, new):
        windows = prefix / drive / "windows"
        windows.mkdir(parents=True)
        for name in ("runner.dll", "changed.exe", "linked.sys", "keep.bin"):
            (windows / name).write_bytes(b"seed")
    inventory = cage.inventory_tree(old)
    with cage.lifecycle_lock(root) as fd:
        for prefix, name in zip((old, new), names):
            record = pending_trial(root, name, inventory)
            if prefix == old:
                cage._write_state_record(origin / ".cage-state.json", record["generations"][0]["identity"])
            publish_trial(root, prefix, record, inventory)
            if scenario == "legacy" and prefix == old:
                # Older trials bind the whole list, so their marker must stay byte-identical.
                claim = storage.read_json(old / storage.MARKER)
                del claim["filesDigest"]
                cage._write_state_record(old / storage.MARKER, claim)
                trial = root / "editor-trial.json"
                cage._write_state_record(trial, dict(storage.read_json(trial), storageDigest=cage.digest_json(claim)))
        cage.commit_generation(root, record, proton=drive == "pfx/drive_c")
        windows = old / drive / "windows"
        local = old / drive / "users/Public/Documents/Local48.txt"
        local.parent.mkdir(parents=True, exist_ok=True)
        local.write_bytes(b"unclaimed")
        inode = local.stat().st_ino
        (windows / "foreign.dll").write_bytes(b"unowned")
        (windows / "changed.exe").write_bytes(b"user changes")
        (tmp_path / "external").hardlink_to(windows / "linked.sys")
        trial = root / "editor-trial.json"
        receipt = trial.read_bytes()
        trial.write_text("{}")
        with pytest.raises(storage.StorageError):
            storage.retire_runner_files(root, record, fd)
        trial.write_bytes(receipt)
        with (root / "state.json").open() as other, pytest.raises(storage.StorageError):
            storage.retire_runner_files(root, record, other.fileno())
        marker = old / storage.MARKER
        original = storage.read_json(marker)
        pin = old / ".cage-keep"
        pin.touch()
        assert storage.retire_runner_files(root, record, fd) == 0
        assert storage.read_json(marker) == original
        pin.unlink()
        cage._write_state_record(marker, dict(original, files={}))
        with pytest.raises(storage.StorageError, match="file list|storage receipt"):
            storage.retire_runner_files(root, record, fd)
        cage._write_state_record(marker, original)
        assert (windows / "runner.dll").exists()
        if scenario == "interrupted":
            with patch.object(cage, "_write_state_record", side_effect=OSError("cut after unlink")), pytest.raises(OSError):
                storage.retire_runner_files(root, record, fd)
            assert not (windows / "runner.dll").exists()
            assert storage.read_json(marker) == original
            assert storage.retire_runner_files(root, record, fd) == 0
        else:
            assert storage.retire_runner_files(root, record, fd) == 1
        if scenario != "legacy":
            del original["files"]
        assert storage.read_json(marker) == original
        assert storage.read_json(new / storage.MARKER)["files"]
        assert cage._read_generations(root) == record
        assert storage.retire_runner_files(root, record, fd) == 0
    assert local.stat().st_ino == inode and local.read_bytes() == b"unclaimed"
    assert {item.name for item in windows.iterdir()} == {"foreign.dll", "changed.exe", "linked.sys", "keep.bin"}
    for prefix in (origin, new):
        assert (prefix / drive / "windows/runner.dll").read_bytes() == b"seed"


def test_editor_normalizes_only_flatpak_home_alias(tmp_path, monkeypatch):
    from pathlib import Path
    from runtime.shared_flatpak import launch as editor

    monkeypatch.setenv("XDG_DATA_HOME", "/home/tester/.var/app/editor/data")
    with patch.object(Path, "is_symlink", return_value=True), patch.object(Path, "readlink", return_value=Path("var/home")), \
            patch.object(editor.storage, "real_path", side_effect=Path):
        assert editor.state_root(APP) == Path("/var/home/tester/.var/app/editor/data/" + APP)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path)
    monkeypatch.setenv("XDG_DATA_HOME", str(alias))
    with pytest.raises(editor.storage.StorageError, match="linked"):
        editor.state_root(APP)


def test_optional_wine_sharing_preserves_private_files(tmp_path):
    import errno

    runtime, seed = tmp_path / "runtime", tmp_path / "seed"
    source = runtime / "lib/wine/x86_64-windows"
    target = seed / "drive_c/windows/system32"
    source.mkdir(parents=True)
    target.mkdir(parents=True)
    for name in ("same.dll", "native.dll", "alias.dll", "external.dll", "other.txt"):
        (source / name).write_bytes(b"wine")
        (target / name).write_bytes(b"wine")
    (target / "native.dll").write_bytes(b"mine")
    (tmp_path / "external").hardlink_to(target / "alias.dll")
    (target / "external.dll").unlink()
    (target / "external.dll").symlink_to(tmp_path / "external")
    with patch("fcntl.ioctl", side_effect=OSError(errno.ENOTTY, "unsupported")) as ioctl:
        pilot.share_wine_files(seed, runtime)
        ioctl.assert_called_once()
    with patch("fcntl.ioctl") as ioctl:
        pilot.share_wine_files(seed, runtime)
        assert ioctl.call_count == 2  # Both regular DLLs, kernel compares bytes.
    pilot.share_wine_files(seed, runtime)
    assert (target / "native.dll").read_bytes() == b"mine"
    (target / "same.dll").write_bytes(b"edit")
    assert (source / "same.dll").read_bytes() == b"wine"
    assert (target / "external.dll").is_symlink()
    with pytest.raises(DesktopError, match="escaping payload"):
        pilot.desktop.inventory_tree(seed)
    target.rename(tmp_path / "linked")
    target.symlink_to(tmp_path / "linked")
    with patch("fcntl.ioctl") as ioctl:
        pilot.share_wine_files(seed, runtime)
        ioctl.assert_not_called()


def _mono_inputs(tmp_path, packages_and_versions=None, dependency="1.3.3"):
    raw, _ = recipe()
    del raw["sources"]
    packages = []
    for name, version in packages_and_versions or [("chocolatey-core.extension", "1.3.3"), ("7zip.install", "26.6.0")]:
        dep = f'<dependency id="chocolatey-core.extension" version="{dependency}"/>' if packages and dependency else ""
        pkg = tmp_path / f"{name.casefold()}.{version}.nupkg"
        with zipfile.ZipFile(pkg, "w") as archive:
            archive.writestr(f"{name}.nuspec", f"<package><metadata><id>{name}</id><version>{version}</version>"
                             f"<dependencies>{dep}</dependencies></metadata></package>")
        packages.append(dict(id=name, version=version, sha512=hashlib.sha512(pkg.read_bytes()).hexdigest()))
    raw["modules"][0] = dict(type="chocolatey", install=dict(packages=packages))
    binaries = {n: PIN for n in ("choco.exe", "chocolatey.dll", "tools/shimgen.exe")}
    return raw, dict(seedDigest=PIN, contractSha256=PIN, publication="local-only", chocolateyFiles=binaries)


def _mono(tmp_path, packages_and_versions=None, dependency="1.3.3"):
    raw, foundation = _mono_inputs(tmp_path, packages_and_versions, dependency)
    return raw, acquisition(raw, tmp_path, foundation)


def test_signed_offline_inputs_and_overlap(tmp_path):
    from runtime.shared_flatpak.launch import select_input
    raw, delivery = _mono(tmp_path)
    env, manifest, plan, script = pilot.compile_plan(raw, REF, COMMIT, mono=delivery)
    assert select_input(manifest) is None
    assert "wineconsole" in script and "/app/extra" in script and "--allow-unofficial-build" in script
    downloads = delivery["downloads"]
    assert [item["name"] for item in downloads] == ["chocolatey-core.extension.1.3.3.nupkg", "7zip.install.26.6.0.nupkg"]
    for item in downloads:
        data = (tmp_path / item["name"]).read_bytes()
        assert item["size"] == len(data) and item["sha256"] == hashlib.sha256(data).hexdigest()
        assert item["url"].startswith("https://community.chocolatey.org/api/v2/package/")
    approval, expected = pilot.compile_overlap(env, plan, "c" * 64)
    _, verified, _, other = pilot.verify_delivery(pilot.canonical(env), mounted(), pilot.canonical(approval))
    assert verified == plan and other == expected == pilot.compile_plan(raw, REF, "c"*64, mono=delivery)[2]
    assert pilot.launch_plan(raw, plan, {})["payloadSha256"] == pilot.launch_plan(raw, other, {})["payloadSha256"]
    downloads.reverse()
    with pytest.raises(DesktopError):
        pilot.verify_delivery(pilot.canonical(env), mounted())


@pytest.mark.parametrize("change", ["pin", "order", "bytes", "source", "missing", "version"])
def test_offline_closure_refuses_before_signing(tmp_path, change):
    raw, foundation = _mono_inputs(tmp_path)
    module = raw["modules"][0]
    packages = module["install"]["packages"]
    if change == "pin":
        del packages[1]["sha512"]
    elif change == "bytes":
        next(tmp_path.glob("7zip.install.*.nupkg")).write_bytes(b"changed")
    elif change == "source":
        module["packageSource"] = "https://user:secret@example.org/"
    elif change == "missing":
        packages.pop(0)
    elif change == "version":
        packages[1]["version"] = "latest"
    else:
        packages.reverse()
    with pytest.raises(ValueError):
        acquisition(raw, tmp_path, foundation)


@pytest.mark.parametrize("suffix", ["?", "#", " bad", "\\x", ":65537"])
def test_invalid_extra_data_feed(tmp_path, suffix):
    raw, foundation = _mono_inputs(tmp_path)
    raw["modules"][0]["packageSource"] = "https://feed.example" + suffix
    with pytest.raises(ValueError):
        acquisition(raw, tmp_path, foundation)


@pytest.mark.parametrize("dependency", ["1.0.0", "[1.3.3,)", "*", " "])
def test_dependency_must_match_earlier_pin(tmp_path, dependency):
    with pytest.raises(DesktopError):
        _mono(tmp_path, dependency=dependency)


def _installer(tmp_path, name):
    (tmp_path / name).write_bytes(b"application")
    return dict(name=name, url="https://vendor.example/" + name, sha256=PIN)


@pytest.mark.parametrize("field", ["_native_files", "_installer_urls"])
def test_compiler_inputs_are_never_recipe_fields(tmp_path, field):
    raw, delivery = _mono(tmp_path)
    raw["modules"][0][field] = {"fake": "untrusted"}
    with pytest.raises(ValueError):
        pilot.compile_plan(raw, REF, COMMIT, mono=delivery)


def test_scoped_installer_overrides(tmp_path):
    raw, delivery = _mono(tmp_path, [("jq", "1.8.1"), ("Example.Tool", "2.1.0")], dependency=None)
    _, _, _, ordinary = pilot.compile_plan(raw, REF, COMMIT, mono=delivery)
    assert "ChocolateyUrl" not in ordinary
    slots = {"ChocolateyUrlOverride": _installer(tmp_path, "x86.exe"),
             "ChocolateyUrl64bitOverride": _installer(tmp_path, "x64.exe")}
    raw["modules"][0]["install"]["installerOverrides"] = {"jq": slots}
    delivery = acquisition(raw, tmp_path, delivery["foundation"])
    env, _, plan, script = pilot.compile_plan(raw, REF, COMMIT, mono=delivery)
    override, = [line for line in script.splitlines() if "ChocolateyUrl" in line]
    assert override.lstrip().startswith("ChocolateyUrlOverride=")
    assert " ChocolateyUrl64bitOverride=" in override
    assert all(item["name"] in override for item in slots.values())
    assert " install_packages jq --version 1.8.1 " in override
    assert "  install_packages Example.Tool --version 2.1.0 " in script
    assert not any("Override" in key for key in pilot.launch_plan(raw, plan, {})["environment"])
    # Run the generated call sites with a probe instead of Chocolatey.
    import shlex
    install, = [part for part in shlex.split(script, comments=True) if "ChocolateyUrl" in part]
    calls = [line for line in install.splitlines() if " install_packages " in line and " --version " in line]
    probe = 'install_packages() ( echo "$1:${ChocolateyUrlOverride-unset}:${ChocolateyUrl64bitOverride-unset}"; )'
    result = subprocess.check_output(["/bin/bash", "--norc", "-ec", "\n".join([probe, *calls])], env={}, text=True)
    assert result.splitlines() == [r"jq:Z:\app\extra\x86.exe:Z:\app\extra\x64.exe", "Example.Tool:unset:unset"]
    assert len(delivery["downloads"]) == 4
    env["recipe"]["modules"][0]["install"]["installerOverrides"] = {"Example.Tool": slots}
    with pytest.raises(DesktopError):
        pilot.verify_delivery(pilot.canonical(env), mounted())


@pytest.mark.parametrize("change", ["unknown", "dependency", "variable", "linked", "bytes", "duplicate",
                                    "escape", "shell", "http", "credentials", "nupkg", "extra"])
def test_override_refused_before_signing(tmp_path, change):
    raw, foundation = _mono_inputs(tmp_path)
    item = _installer(tmp_path, "vendor.exe")
    slots = {"ChocolateyUrlOverride": item}
    package = {"unknown": "absent", "dependency": "7zip.install"}.get(change, "chocolatey-core.extension")
    raw["modules"][0]["install"]["installerOverrides"] = {package: slots}
    if change == "variable":
        slots["PATH"] = slots.pop("ChocolateyUrlOverride")
    elif change == "linked":
        (tmp_path / "alias.exe").symlink_to("vendor.exe")
        item["name"] = "alias.exe"
    elif change == "bytes":
        item["sha256"] = COMMIT
    elif change == "duplicate":
        slots["ChocolateyUrl64bitOverride"] = item
    elif change in {"escape", "shell", "nupkg"}:
        item["name"] = {"escape": "../x.exe", "shell": "x'&.exe", "nupkg": "x.nupkg"}[change]
        if change != "escape":
            (tmp_path / item["name"]).write_bytes(b"application")
    elif change == "http":
        item["url"] = "http://vendor.example/x"
    elif change == "credentials":
        item["url"] = "https://u:p@vendor.example/x"
    elif change == "extra":
        item["arguments"] = "unsafe"
    with pytest.raises(DesktopError):
        acquisition(raw, tmp_path, foundation)


def test_foundation_and_portal_binding(tmp_path):
    from runtime.shared_flatpak import chocolatey as choco
    raw, delivery = _mono(tmp_path)
    _, _, plan, _ = pilot.compile_plan(raw, REF, COMMIT, mono=delivery)
    with patch.object(choco, "MONO", tmp_path / "mono"):
        file = tmp_path / "component-sources.json"
        file.write_text(json.dumps(dict(runtime=REF, mono=delivery["foundation"])))
        choco.check_foundation(plan)
        file.write_text(json.dumps(dict(runtime=REF, mono=dict(delivery["foundation"], contractSha256=COMMIT))))
        with pytest.raises(DesktopError):
            choco.check_foundation(plan)
    info = mounted() + f"runtime-extensions=io.github.Pelagians.Cage.Policy={'1'*64};\nsandbox=true\n"
    expected = choco._mounted(choco.flatpak_instance(info))
    with patch.object(choco.Path, "glob", return_value=[]):
        choco._isolated(info, expected, tmp_path)
        for other in (info.replace("true", "false"), info + "instance-path=/home/user\n",
                      info.replace(COMMIT, "e"*64), info.replace("1"*64, "2"*64)):
            with pytest.raises(DesktopError):
                choco._isolated(other, expected, tmp_path)
        for directory in ("doc", "pulse/native"):
            denied = tmp_path / directory
            denied.mkdir(parents=True)
            with pytest.raises(DesktopError):
                choco._isolated(info, expected, tmp_path)
            denied.rmdir()


@pytest.mark.parametrize("damage", ["none", "installed", "report", "documents", "entrypoint", "linked", "pin"])
def test_installer_cannot_supply_parent_evidence(tmp_path, damage):
    from runtime.shared_flatpak import chocolatey as choco
    from pathlib import Path
    from shutil import copyfile
    from unittest.mock import MagicMock

    raw, delivery = _mono(tmp_path)
    scratch = tmp_path / "tmp/cage-first-launch"
    extra = tmp_path / "extra"
    extra.mkdir()
    for file in tmp_path.glob("*.nupkg"):
        file.rename(extra / file.name)
    mounted_package = extra / delivery["downloads"][0]["name"]
    if damage == "linked":
        original_package = mounted_package.rename(tmp_path / "outside")
        mounted_package.symlink_to(original_package)
    elif damage == "pin":
        raw["modules"][0]["install"]["packages"][0]["sha512"] = "f" * 128
    original_ctime = mounted_package.stat().st_ctime_ns
    (tmp_path / "seed").mkdir()
    delivery["foundation"]["seedDigest"] = pilot.digest_json([])
    _, manifest, plan, _ = pilot.compile_plan(raw, REF, COMMIT, mono=delivery)
    scratch.mkdir(parents=True)
    out = scratch / "out"
    seed = out / "prefix"
    aggregate = out / "metadata/chocolatey-package-evidence.json"

    def child(argv, **kwargs):
        assert damage not in {"linked", "pin"}
        assert list(scratch.iterdir()) == [out]
        assert mounted_package.stat().st_ctime_ns == original_ctime
        assert "--sandbox" in argv and "--no-network" in argv and "--clear-env" in argv
        assert [v for v in argv if v.startswith("--sandbox-expose")] == [f"--sandbox-expose-path={out}"]
        assert not any("--forward-fd" in v for v in argv)
        (seed / "dosdevices").mkdir(parents=True)
        (seed / "dosdevices/c:").symlink_to("../drive_c")
        docs = seed / "drive_c/users/Public/Documents"
        docs.mkdir(parents=True)
        if damage == "documents":
            (docs / "unexpected").touch()
        exe = seed / "drive_c/Program Files/Portable/app.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"changed" if damage == "entrypoint" else b"application")
        aggregate.parent.mkdir()
        aggregate.with_name("chocolatey-package-evidence-1.json").write_text("{}")
        if damage == "report":
            aggregate.touch()
        for name, version, _ in manifest.modules[0].package_requests():
            lib = seed / "drive_c/ProgramData/chocolatey/lib" / name
            lib.mkdir(parents=True)
            package = lib / (name + ".nupkg")
            copyfile(extra / f"{name}.{version}.nupkg", package)
            with zipfile.ZipFile(package) as archive:
                (lib / (name + ".nuspec")).write_bytes(archive.read(name + ".nuspec"))
            if damage == "installed":
                package.write_bytes(b"changed")
        process = MagicMock()
        process.__enter__.return_value.wait.return_value = 0
        return process

    def guard(operation=None):
        if operation:
            with patch.object(choco.subprocess, "Popen", child):
                return operation()

    original = Path.read_text
    def read(path, *args, **kwargs):
        if path == Path("/.flatpak-info"):
            return mounted() + "runtime-extensions=example\n"
        return original(path, *args, **kwargs)

    with patch.object(choco, "MONO", tmp_path), patch.object(choco, "EXTRA", extra), \
            patch.dict(choco.os.environ, XDG_CACHE_HOME=str(tmp_path)), patch.object(Path, "read_text", read):
        if damage == "none":
            assert choco.build(manifest, plan, scratch, 4, guard)[0] == seed
            assert len(json.loads(aggregate.read_bytes())["requested"]) == 2
        else:
            with pytest.raises(DesktopError):
                choco.build(manifest, plan, scratch, 4, guard)


def _shared(item, grant=False):
    from artifact.desktop import desktop_target
    from core.capabilities import TARGET_FIELDS
    app = item["desktop"]["id"]
    item.update(schemaVersion="cage.app/v1", id=app,
                execution=dict(environment="local-desktop", targets=["flatpak"], runtimeTargets=[
                    {k: target[k] for k in TARGET_FIELDS}
                    for target in (desktop_target(), desktop_target("wine-arm64ec"))]),
                permissions=dict(requests=[dict(id="display", kind="display", backend="x11",
                                                required=True, reason="Display application windows")]))
    del item["runtime"]["network"]
    if grant:
        item["permissions"]["requests"].append(dict(id="mixed", kind="multiarch", required=True,
                                                    reason="Run a verified PE32 installer"))
    return item


def test_shared_pe32_needs_installed_wow64(tmp_path, monkeypatch):
    from tests.test_static_analysis import pe
    raw = _shared(recipe()[0])
    raw["execution"]["runtimeTargets"][0]["windowsArchitecture"] = "i386"
    envelope = pilot.compile_plan(raw, REF, COMMIT)[0]
    monkeypatch.setattr(pilot, "RUNTIME", tmp_path)
    monkeypatch.setattr(pilot, "_signed_bytes", lambda _: pilot.canonical(envelope))
    dll = tmp_path / "lib/wine/i386-windows/ntdll.dll"
    with pytest.raises(DesktopError, match="i386"):
        pilot.authenticate(mounted())
    dll.parent.mkdir(parents=True)
    dll.write_bytes(pe(dll=True))
    with pytest.raises(DesktopError, match="i386"):
        pilot.authenticate(mounted())
    dll.write_bytes(pe(0x14C, dll=True))
    assert pilot.authenticate(mounted())[1]["target"]["windowsArchitecture"] == "i386"


@pytest.mark.parametrize("arm_primary", [False, True])
def test_shared_wine_selection_preserves_recipe_and_reconstructs(arm_primary):
    from artifact.desktop import desktop_target
    from artifact.revisions import identity
    from core.capabilities import CapabilityError, compile_capabilities
    from core.manifest import Manifest

    raw = _shared(recipe()[0])
    rows = raw["execution"]["runtimeTargets"]
    if arm_primary:
        raw["runtime"].update(provider=rows[1]["provider"], version=rows[1]["version"])
    pin = desktop_target()["version"]
    implicit = pilot.compile_plan(raw, REF, COMMIT)[2]
    assert pilot.compile_plan(raw, REF, COMMIT, wine_version=pin)[2] == implicit
    with pytest.raises(DesktopError, match="not requested"):
        pilot.compile_plan(raw, REF, COMMIT, wine_version="11.22")
    rows.append(dict(rows[0], version="11.22"))
    declared = Manifest.from_dict(raw)
    for version in (pin, "11.22"):
        rows.reverse()
        envelope, bound, plan, script = pilot.compile_plan(raw, REF, COMMIT, wine_version=version)
        assert bound.runtime.version == pin
        assert bound.runtime_target["version"] == plan["target"]["version"] == version
        assert bound.to_dict() == declared.to_dict() and identity(bound) == identity(declared)
        assert pilot.verify_delivery(pilot.canonical(envelope), mounted()) == (bound, plan, script, None)
        with pytest.raises(ValueError, match="conflicting"):
            bound.for_target("arm64")
    with pytest.raises(CapabilityError):
        compile_capabilities(bound, "flatpak")  # A signed alternate is not an eager carrier.
    if arm_primary:
        with pytest.raises(DesktopError, match="ambiguous"):
            pilot.compile_plan(raw, REF, COMMIT)
    else:
        assert pilot.compile_plan(raw, REF, COMMIT)[2]["target"]["version"] == pin


def test_explicit_execution_targets_and_portable_grant():
    from core.capabilities import CapabilityError, compile_capabilities
    raw = _shared(recipe()[0], True)
    with pytest.raises(CapabilityError):
        compile_capabilities(raw, "flatpak")
    with pytest.raises(DesktopError, match="multiarch"):
        pilot.compile_plan(raw, REF, COMMIT)
    envelope, _, plan, _ = pilot.compile_plan(raw, REF, COMMIT, multiarch_for=APP)
    assert plan["multiarchFor"] == APP
    assert plan["target"]["architecture"] == plan["target"]["windowsArchitecture"] == "x86_64"
    pilot.compile_overlap(envelope, plan, "b"*64)
    targets = raw["execution"]["runtimeTargets"]
    arm_ref = REF.replace("x86_64", "aarch64")
    arm, _, arm_plan, _ = pilot.compile_plan(raw, arm_ref, COMMIT, multiarch_for=APP)
    assert arm_plan["target"]["provider"] == "wine-arm64ec"
    assert arm_plan["target"]["wineVersionOutput"] == "wine-11.20 (Staging)"
    assert arm["constructionDigest"] != envelope["constructionDigest"]
    with pytest.raises(DesktopError):
        pilot.compile_plan(raw, arm_ref, COMMIT, wine_version="11.0", multiarch_for=APP)
    with pytest.raises(DesktopError):
        pilot.compile_plan(raw, REF, COMMIT, wine_version="11.2", multiarch_for=APP)
    targets.append(dict(targets[0], version="11.2"))
    other = pilot.compile_plan(raw, REF, "b"*64, wine_version="11.2", multiarch_for=APP)[0]
    primary = pilot.compile_plan(raw, REF, COMMIT, multiarch_for=APP)[0]
    assert primary["constructionDigest"] != other["constructionDigest"]
    for extra in ("features=multiarch;devel;", "features=multiarch;\nshared=ipc;network;"):
        with pytest.raises(DesktopError):
            pilot.verify_delivery(pilot.canonical(primary), mounted() + "[Context]\n" + extra)
    del raw["execution"]["runtimeTargets"]
    with pytest.raises(DesktopError, match="not requested"):
        pilot.compile_plan(raw, REF, COMMIT, wine_version="11.2", multiarch_for=APP)
    raw["execution"]["runtimeTargets"] = targets
    targets.pop(0)
    with pytest.raises(DesktopError, match="not requested"):
        pilot.compile_plan(raw, REF, COMMIT, multiarch_for=APP)
    targets[0]["architecture"] = "x86_64"
    with pytest.raises(DesktopError, match="unknown runtime"):
        pilot.compile_plan(raw, REF, COMMIT, multiarch_for=APP)


@pytest.fixture
def publication():
    from datetime import date
    return dict(updates=dict(profile="editor/v1", settings=[], documents=[]),
                reviewer=b"test", sign=None, release_date=date.today())


@pytest.mark.parametrize("package,version", [("notepadplusplus.install", "8.8.7"), ("Example", "3.4.5")])
def test_multiarch_requires_explicit_app_and_reviewed_installer(tmp_path, package, version, publication):
    from artifact import shared_flatpak as publisher

    raw, delivery = _mono(tmp_path, [(package, version)])
    with pytest.raises(DesktopError, match="multiarch"):
        publisher.stage_application(tmp_path, recipe()[0], REF, COMMIT, multiarch_for=APP, **publication)
    with pytest.raises(DesktopError, match="multiarch"):
        pilot.compile_plan(raw, REF, COMMIT, mono=delivery, multiarch_for=APP)

    for grant in (None, APP):
        if grant:
            _shared(raw, True)
            with pytest.raises(DesktopError, match="multiarch"):
                pilot.compile_plan(raw, REF, COMMIT, mono=delivery, multiarch_for=APP + "Other")
        with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
              patch.object(publisher, "_signed") as signed, patch.object(subprocess, "run") as finish):
            publisher.stage_application(tmp_path / str(grant), raw, REF, COMMIT, mono=(tmp_path, delivery["foundation"]),
                                        multiarch_for=grant, **publication)
        args = finish.call_args.args[0]
        assert ("--allow=multiarch" in args) == bool(grant)
        assert "--unshare=network" in args
        envelope = signed.call_args_list[0].args[1]
        assert envelope.get("multiarchFor") == grant
        features = "[Context]\nfeatures=multiarch;\n"
        pilot.verify_delivery(pilot.canonical(envelope), mounted() + (features if grant else ""))
        with pytest.raises(DesktopError):
            pilot.verify_delivery(pilot.canonical(envelope), mounted() + ("" if grant else features))
        if grant:
            del envelope["multiarchFor"]
            with pytest.raises(DesktopError):
                pilot.verify_delivery(pilot.canonical(envelope), mounted())


@pytest.mark.parametrize("change", ["optional", "duplicate", "fallback", "wayland", "foreign", "duplicate-target"])
def test_shared_recipe_rejects_ambiguous_grants(change):
    raw = _shared(recipe()[0], True)
    requests = raw["permissions"]["requests"]
    execution = raw["execution"]
    if change == "optional":
        requests[1]["required"] = False
    elif change == "duplicate":
        requests.append(dict(requests[1], id="second"))
    elif change == "fallback":
        execution["fallbacks"] = [dict(target="flatpak", request="mixed", grant=dict(kind="network"))]
    elif change == "wayland":
        requests[0]["backend"] = "wayland"
    elif change == "foreign":
        raw["id"] += "Other"
    else:
        execution["runtimeTargets"] *= 2
    with pytest.raises((ValueError, DesktopError)):
        pilot.compile_plan(raw, REF, COMMIT, multiarch_for=APP)


def _download(executable=False):
    raw, data = recipe()
    source = raw["sources"][0]
    mapping = raw["modules"][0]["mappings"][0]
    if executable:
        data = b"application"
        source.update(type="files", path="sources/app.exe", sha256=PIN)
        mapping.update(source=source["path"], target=EXE, mode="copy")
    else:
        mapping.update(source="sources/portable/media", exclude=["updater"])
    source.update(policy="redistributable", url="https://example.org/" + source["path"])
    return raw, data


@pytest.mark.parametrize("executable", [False, True])
def test_portable_extra_data(tmp_path, executable, publication):
    from artifact import shared_flatpak as publisher
    from runtime.shared_flatpak import launch

    raw, data = _download(executable)
    src = raw["sources"][0]
    extra = tmp_path / "extra"
    extra.mkdir()
    local = extra / src["path"].split("/")[-1]
    local.write_bytes(data)
    with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
          patch.object(publisher.authorization, "recovery_approval", wraps=publisher.authorization.recovery_approval) as approve,
          patch.object(publisher, "_signed") as signed, patch.object(subprocess, "run") as finish):
        publisher.stage_application(tmp_path / "app", raw, REF, COMMIT, portable=local, **publication)
    approve.assert_called_once()
    args = finish.call_args.args[0]
    assert f"--extra-data={local.name}:{src['sha256']}:{len(data)}:{len(data)}:{src['url']}" in args
    assert "--unshare=network" in args and "--allow=multiarch" not in args
    assert not (tmp_path / "app/files/extra").exists()
    env = signed.call_args_list[0].args[1]
    _, _, original, _ = pilot.compile_plan(raw, REF, COMMIT, portable_size=len(data),
                                            portable_budget=pilot.portable_inventory(local, not executable))
    approval, _ = pilot.compile_overlap(env, original, "c"*64)
    manifest, plan, _, alternate = pilot.verify_delivery(pilot.canonical(env), mounted(), pilot.canonical(approval))
    assert alternate["target"]["commit"] == "c"*64
    with patch.object(pilot, "EXTRA", extra), patch("subprocess.run") as chooser:
        assert launch.select_input(manifest) is None
        inputs = pilot.stage(None, manifest, plan, tmp_path / "scratch")
        assert (inputs / ("sources/app.exe" if executable else "sources/portable/media/app.exe")).read_bytes() == b"application"
        with pytest.raises(DesktopError):
            pilot.stage(local, manifest, plan, tmp_path / "fallback")
        local.write_bytes(bytes(len(data)))
        with pytest.raises(DesktopError):
            pilot.stage(None, manifest, plan, tmp_path / "changed")
        local.unlink()
        with pytest.raises(DesktopError):
            pilot.stage(None, manifest, plan, tmp_path / "missing")
        chooser.assert_not_called()
    env["portableSize"] += 1
    with pytest.raises(DesktopError):
        pilot.verify_delivery(pilot.canonical(env), mounted())


def test_standalone_optional_mapping_pin_preserves_signed_contract():
    raw, data = _download(True)
    raw["modules"][0]["mappings"][0]["sha256"] = None
    env, _, _, _ = pilot.compile_plan(raw, REF, COMMIT, portable_size=len(data))
    # Signed at 4e5171b. The source and executable pins are still mandatory.
    assert env["constructionDigest"] == "cf58db8ab5748cd49691ba3b9fdca8e461136287901abcffaa67d80a63c37638"


@pytest.mark.parametrize("change", ["byo", "http", "credentials", "query", "wrong-target", "wrong-pin", "module-pin", "missing-path",
                                     "unreviewed", "missing", "oversize", "bool", "other-input"])
def test_portable_download_authorization(change):
    raw, data = _download(True)
    source = raw["sources"][0]
    mapping = raw["modules"][0]["mappings"][0]
    size = len(data)
    if change == "byo":
        source["policy"] = "bring-your-own-files"
    elif change in ("http", "credentials", "query"):
        source["url"] = dict(http="http://example.org", credentials="https://u@x.org", query="https://x.org/?x")[change]
    elif change == "wrong-target":
        mapping["target"] = "C:/Program Files/Other/app.exe"
    elif change == "missing-path":
        del source["path"]
    elif change == "module-pin":
        mapping["sha256"] = "a"*64
    elif change == "wrong-pin":
        source["sha256"] = "a"*64
    elif change == "unreviewed":
        source["type"] = "installer"
    elif change == "other-input":
        source["source"] = "second.exe"
    else:
        size = dict(missing=None, oversize=pilot.ZIP_LIMIT + 1, bool=True)[change]
    with pytest.raises(ValueError):
        pilot.compile_plan(raw, REF, COMMIT, portable_size=size)


@pytest.mark.parametrize("name", ["_stage", "-stage", "payload.zip", "foo/other"])
def test_download_rejects_invalid_or_colliding_stage(name):
    raw, data = _download()
    raw["modules"][0]["mappings"][0]["source"] = f"sources/{name}/media"
    with pytest.raises(ValueError):
        pilot.compile_plan(raw, REF, COMMIT, portable_size=len(data))


def test_portable_publisher_rejects_substitution_before_signing(tmp_path, publication):
    from artifact.shared_flatpak import stage_application
    raw, data = _download(True)
    wrong = tmp_path / "other.exe"
    wrong.write_bytes(bytes(len(data)))
    valid = tmp_path / "app.exe"
    valid.write_bytes(data)
    linked = tmp_path / "linked.exe"
    linked.symlink_to(valid)
    for recipe_data, path, reason in [(raw, wrong, "incorrect installer input or portable source"),
                                     (raw, linked, "regular publisher input"), (raw, None, "explicit portable acquisition"),
                                     (recipe()[0], valid, "incorrect installer input or portable source")]:
        with patch("artifact.shared_flatpak._signed") as signer, pytest.raises(DesktopError, match=reason):
            stage_application(tmp_path / "app", recipe_data, REF, COMMIT, portable=path, **publication)
        signer.assert_not_called()
    assert not (tmp_path / "app").exists()


@pytest.mark.parametrize("case,target,reason", [
    ("arm", "flatpak", "native x86_64 Wine 11.0"),
    ("arm", "appimage", "native x86_64 Wine 11.0"),
    ("arm", "container", "native x86_64 Wine 11.0"),
    ("arm-direct", "container", "native x86_64 Wine 11.0"),
    ("arm-direct", "flatpak", "native x86_64 Wine 11.0"),
    ("targets", "flatpak", "unknown runtime target"),
    ("mixed", "flatpak", "shared Flatpak"),
    ("targets", "container", "unknown runtime target"),
    ("mixed", "container", "shared Flatpak"),
    ("eager", "appimage", "not selected"),
])
@pytest.mark.parametrize("dry", [False, True])
def test_eager_preflight_before_sources(tmp_path, capsys, case, target, reason, dry, monkeypatch):
    from cage.cli import main

    raw = _shared(recipe()[0], case == "mixed")
    if case.startswith("arm"):
        monkeypatch.setattr("platform.machine", lambda: "aarch64")
        raw["execution"]["targets"] = ["oci" if target == "container" else target]
        if case == "arm-direct":
            del raw["execution"]["runtimeTargets"]
            raw["runtime"].update(provider="wine-arm64ec", version="11.20")
    elif case == "targets":
        raw["execution"]["runtimeTargets"][1]["provider"] = "unknown"
    else:
        del raw["execution"]["runtimeTargets"]
    path = tmp_path / "app.json"
    path.write_text(json.dumps(raw))
    with (patch("builder.flatpak.preflight_sources", side_effect=AssertionError("reached sources")),
          patch("cage.cli.create_bundle", side_effect=AssertionError("reached bundle creation"))):
        assert main(["build", str(path), "--target", target, "--output", str(tmp_path / "out"),
                     *(["--dry-run"] if dry else [])]) == 2
    assert reason in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("target", ["flatpak", "appimage", "container"])
def test_installer_overrides_require_shared_construction(tmp_path, capsys, target):
    from pathlib import Path
    from builder.pipeline import generate_build_script
    from cage.cli import main
    from core.manifest import ManifestError

    raw, _ = _mono_inputs(tmp_path, [("jq", "1.8.1")])
    if target == "flatpak":
        _shared(raw)
        del raw["execution"]["runtimeTargets"]
    overrides = Path(__file__).parent / "fixtures/chocolatey-feed/jq-overrides.json"
    raw["modules"][0]["install"]["installerOverrides"] = json.loads(overrides.read_bytes())
    path = tmp_path / "app.json"
    path.write_text(json.dumps(raw))
    args = ["build", str(path), "--target", target, "--mono-foundation",
            "--foundation-offline", "--verified-chocolatey-inputs"]
    assert main([*args, "--dry-run"]) == 2
    assert "installerOverrides" in capsys.readouterr().err
    with pytest.raises(ManifestError, match="installerOverrides"):
        generate_build_script(pilot.Manifest.from_dict(raw))


def test_documented_shared_yaml(tmp_path):
    from pathlib import Path
    from core.manifest import load_manifest

    text = (Path(__file__).parents[1] / "docs/shared-flatpak.md").read_text()
    block = text.split("### Shared recipe authorization")[1].split("```yaml\n")[1].split("```")[0]
    path = tmp_path / "recipe.yaml"
    path.write_text(block)
    loaded = load_manifest(path)
    envelope, _, plan, _ = pilot.compile_plan(loaded.to_dict(), REF, COMMIT, multiarch_for=APP)
    assert envelope["multiarchFor"] == plan["multiarchFor"] == APP


def test_locked_eager_target_before_closure(tmp_path):
    from builder import dependency_lock
    from core.capabilities import CapabilityError
    raw = _shared(recipe()[0], False)
    del raw["execution"]["runtimeTargets"]
    raw["compatibility"] = {"arch": "win64"}
    raw["build"] = {"network": "none"}
    lock = dict(schemaVersion=dependency_lock.LOCK, manifest=raw)
    from artifact.desktop import desktop_target
    lock["desktopConstruction"] = dict(format="appimage", target=desktop_target())
    with patch.object(dependency_lock, "read_document", return_value=(lock, "a"*64)), \
            patch.object(dependency_lock, "_closure", side_effect=AssertionError("read source")), \
            pytest.raises(CapabilityError, match="not selected"):
        dependency_lock.read_lock(tmp_path / "lock", "a"*64, tmp_path, None, target="appimage")


def test_shared_publisher_and_consumer_bind_the_same_normalized_build(tmp_path, publication, monkeypatch):
    from artifact import revision_ledger, revisions, shared_flatpak as publisher
    from core.manifest import Manifest
    from runtime.shared_flatpak import authorization
    from tests.test_app_revisions import build

    plan_file = tmp_path / "input.json"
    receipt = tmp_path / "input.json.built"
    monkeypatch.setenv("CAGE_REVISION_PLAN", str(plan_file))
    monkeypatch.setenv("CAGE_REVISION_RECEIPT", str(receipt))
    monkeypatch.setenv("CAGE_REVISION_DIR", str(tmp_path / "counters"))
    raw, _ = recipe()
    history = []
    for number, summary in enumerate(("Local proof", "Revised summary"), 1):
        raw["desktop"]["summary"] = summary
        manifest = Manifest.from_dict(raw)
        key, digest = revisions.identity(manifest)
        proposal = dict(schemaVersion=revision_ledger.PLAN, key=key, inputsSha256=digest, appRevision=number,
                        baseCommit=None if number == 1 else "1" * 40, branch="cage-revisions-qa")
        plan_file.write_text(json.dumps(proposal))
        with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
              patch.object(publisher, "_signed") as signed, patch.object(subprocess, "run")):
            destination = publisher.stage_application(tmp_path / str(number), raw, REF, COMMIT,
                                                      histories=history, **publication)
        assert not receipt.exists()  # Shared staging is never an eager build.
        envelope, migration = (call.args[1] for call in signed.call_args_list)
        for value in (envelope, migration, destination):
            assert not any(k in json.dumps(value) for k in ("baseCommit", "cage-revisions-qa", str(plan_file)))
        assert "appRevision" not in envelope["recipe"]
        checked, plan, _, _ = pilot.verify_delivery(pilot.canonical(envelope), mounted())
        assert pilot.launch_plan(checked.to_dict(), plan, publication["updates"]) == destination
        assert authorization.desktop_routes(destination, migration["routes"]) == migration
        assert destination["application"] == dict(name="portable", version="1", appRevision=number, inputsSha256=digest)
        if history:
            previous = history[0][0][0]
            assert destination["payloadSha256"] == previous["payloadSha256"]
            assert digest != previous["application"]["inputsSha256"]
        history = [([destination], ["1" * 64])]
        bundle = build(tmp_path / "eager", manifest)
        stored, _, provenance, fields = revisions.read_build(bundle)
        assert revisions.revision_key(stored) == key and fields["appRevision"] == number
        assert provenance["appBuild"]["inputsSha256"] == digest
        assert json.loads(receipt.read_bytes()) == revisions.build_receipt(proposal, receipt)
        receipt.unlink()
    assert not (tmp_path / "counters").exists()
    for fields in ({"appRevision": True}, {"appRevision": 0}, {"inputsSha256": "f"*64},
                   {"inputsSha256": None}, {"appRevision": 3}, {}):
        value = dict(envelope, **fields)
        if not fields:
            del value["appRevision"], value["inputsSha256"]
        with pytest.raises(DesktopError):
            pilot.verify_delivery(pilot.canonical(value), mounted())
    raw["desktop"]["summary"] = "unplanned"
    for remove in (False, True):
        if remove:
            plan_file.unlink()
        with patch.object(publisher, "_signed") as signer, pytest.raises(DesktopError):
            publisher.stage_application(tmp_path / "bad", raw, REF, COMMIT, **publication)
        signer.assert_not_called()
        assert not (tmp_path / "bad").exists()


def test_reviewed_local_media_binds_inventory_without_acquisition(tmp_path, publication, monkeypatch):
    from artifact import shared_flatpak as publisher
    from runtime.shared_flatpak import launch

    raw, payload = recipe()
    local = tmp_path / "payload.zip"
    local.write_bytes(payload)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(pilot, "ZIP_LIMIT", len(payload) - 1)
    monkeypatch.setattr(pilot, "EXPANDED_LIMIT", 1)
    monkeypatch.setattr(pilot, "ENTRY_LIMIT", 0)
    with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
          patch.object(publisher, "_signed") as signed, patch.object(subprocess, "run") as finish):
        publisher.stage_application(tmp_path / "app", raw, REF, COMMIT, portable=local, **publication)
    assert not any("--extra-data=" in str(arg) for arg in finish.call_args.args[0])
    envelope = signed.call_args_list[0].args[1]
    assert "portableSize" not in envelope
    manifest, plan, _, _ = pilot.verify_delivery(pilot.canonical(envelope), mounted())
    assert plan["portableBudget"] == dict(size=len(payload), expanded=11, entries=1)
    assert launch.select_input(manifest, plan) == local
    inputs = pilot.stage(local, manifest, plan, tmp_path / "ok")
    assert (inputs / "sources/local/media/app.exe").read_bytes() == b"application"
    for field in plan["portableBudget"]:
        changed = dict(plan["portableBudget"])
        changed[field] += 1
        with pytest.raises(DesktopError, match="digest"):
            pilot.verify_delivery(pilot.canonical(dict(envelope, portableBudget=changed)), mounted())
        with patch.object(pilot, "stage_media") as extract, pytest.raises(DesktopError, match="reviewed"):
            pilot.stage(local, manifest, dict(plan, portableBudget=changed), tmp_path / field)
        extract.assert_not_called()


def test_reviewed_extra_data_and_legacy_limits():
    raw, data = _download(True)
    size = pilot.ZIP_LIMIT + 1
    budget = dict(size=size, expanded=size, entries=1)
    _, _, plan, _ = pilot.compile_plan(raw, REF, COMMIT, portable_size=size, portable_budget=budget)
    assert plan["downloads"][0]["size"] == size
    for bad in (None, {}, dict(budget, size=size-1), dict(budget, entries=True),
                dict(budget, expanded=0), dict(budget, entries=2), dict(budget, unknown=1)):
        with pytest.raises(DesktopError):
            pilot.compile_plan(raw, REF, COMMIT, portable_size=size, portable_budget=bad)


@pytest.mark.parametrize("separate", [True, False])
def test_portable_space_before_work(tmp_path, monkeypatch, separate):
    from types import SimpleNamespace
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(pilot, "SCRATCH", scratch / "work")
    stat = type(tmp_path).stat
    if separate:
        monkeypatch.setattr(type(tmp_path), "stat", lambda p, **kw:
                            SimpleNamespace(st_dev=-1) if p == scratch else stat(p, **kw))
    budget = dict(size=200, expanded=700, entries=2)
    payload = 700 + 2 * 16384
    mib = 1024**2
    free = {tmp_path: 1408*mib + payload}
    free[scratch if separate else tmp_path] = free.get(scratch if separate else tmp_path, 0) + (
        (2688 if separate else 2560) * mib + 200 + 2 * payload)
    monkeypatch.setattr(pilot.shutil, "disk_usage", lambda p: SimpleNamespace(free=free[p]))
    pilot.admit_construction(tmp_path, budget=budget)
    for directory in free:
        free[directory] -= 1
        with pytest.raises(DesktopError, match="Insufficient"):
            pilot.admit_construction(tmp_path, budget=budget)
        free[directory] += 1


@pytest.mark.parametrize("flags", [1, 9, 0, 3, 17, 0x20001])
def test_portable_il_library_only(tmp_path, flags):
    import struct
    from tests.test_static_analysis import pe

    data = pe(machine=0x14C, dll=True)
    optional = 0x98
    struct.pack_into("<H", data, optional, 0x10B)
    struct.pack_into("<I", data, optional + 92, 16)
    struct.pack_into("<II", data, optional + 96 + 8, 0x1000, 40)
    struct.pack_into("<II", data, optional + 96 + 14*8, 0x1180, 72)
    struct.pack_into("<IIII", data, 0x200, 0x1040, 0, 0, 0x1100)
    struct.pack_into("<I", data, 0x240, 0x1060)
    data[0x262:0x26d] = b"_CorDllMain"
    data[0x300:0x30b] = b"mscoree.dll"
    struct.pack_into("<IHHIII", data, 0x380, 72, 2, 5, 0x1200, 150, flags)
    data[0x400:0x404] = b"BSJB"
    struct.pack_into("<I", data, 0x40c, 12)
    data[0x410:0x41c] = b"v4.0.30319\0\0"

    def check(name, blob):
        (tmp_path / name).write_bytes(blob)
        pilot.check_portable_architecture(tmp_path, [{"path": name}], 0x8664, allow_il=True)

    if flags in (1, 9):
        check("library.dll", data)
    else:
        with pytest.raises(DesktopError):
            check("library.dll", data)
    for name, bad in [("entry.exe", data), ("library.dll", data.replace(b"BSJB", b"xxxx")),
                      ("library.dll", data.replace(b"_CorDllMain", b"OtherSymbol")),
                      ("native.dll", pe(machine=0x14C, dll=True))]:
        with pytest.raises(DesktopError, match="architecture"):
            check(name, bad)


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_shared_registry_uses_existing_wine_pipeline(arch):
    raw = _shared(recipe()[0])
    files, check = raw["modules"]
    path = "C:/Games/Portable"
    files["mappings"][0]["target"] = path
    raw["launch"]["entrypoint"] = check["file"]["path"] = path + "/app.exe"
    raw["modules"].insert(1, dict(type="registry", changes=[
        dict(action="set", key=r"HKLM\Software\Demo", name="Path", value=path)]))
    ref = REF.replace("x86_64", arch)
    envelope, manifest, plan, script = pilot.compile_plan(raw, ref, COMMIT)
    assert "wine regedit /S" in script
    assert plan["operationsDigest"] == pilot.digest_json(pipeline.build_plan(manifest))
    assert pilot.verify_delivery(pilot.canonical(envelope), mounted().replace(REF, ref))[1] == plan
    raw["modules"][1] = dict(type="registry", file="sources/other.reg", sha256=PIN)
    with pytest.raises(DesktopError, match="inline"):
        pilot.compile_plan(raw, ref, COMMIT)


def test_portable_launch_settings_do_not_change_setup():
    raw = _shared(recipe()[0])
    ref = REF.replace("x86_64", "aarch64")
    _, _, _, original = pilot.compile_plan(raw, ref, COMMIT)
    env = raw["launch"]["env"] = dict(TZ="UTC", FEX_MONOHACKS="0")
    envelope, manifest, plan, script = pilot.compile_plan(raw, ref, COMMIT)
    assert pilot.verify_delivery(pilot.canonical(envelope), mounted().replace(REF, ref))[1] == plan
    assert original.partition("Configuring launch")[0] == script.partition("Configuring launch")[0]
    assert pilot.launch_plan(manifest.to_dict(), plan, {})["environment"] == env
    for key, value in [("TZ", "/tmp/file"), ("FEX_MONOHACKS", "1"), ("LD_PRELOAD", "library")]:
        raw["launch"]["env"] = {key: value}
        with pytest.raises(DesktopError, match="environment"):
            pilot.compile_plan(raw, ref, COMMIT)


def test_portable_requires_isolated_build(tmp_path):
    from runtime.shared_flatpak import chocolatey
    raw, payload = recipe()
    _shared(raw)["permissions"]["requests"].append(
        dict(id="sound", kind="audio", access="playback-and-capture", reason="Voice"))
    local = tmp_path / "payload.zip"
    local.write_bytes(payload)
    scratch = tmp_path / "scratch"
    with (patch.object(pilot, "SCRATCH", scratch), patch.object(pilot, "admit_construction"),
          patch("compat.static_analysis.pe_file_machine", return_value=0x8664),
          patch.object(chocolatey, "isolated_build", side_effect=DesktopError("portal unavailable")) as spawn,
          patch.object(subprocess, "Popen") as direct):
        _, manifest, plan, script = pilot.compile_plan(raw, REF, COMMIT)
        with pytest.raises(DesktopError, match="portal unavailable"):
            with pilot.prepared_seed(local, manifest, plan, script, 1, owner=tmp_path, check=allow):
                pytest.fail("unisolated seed")
        spawn.assert_called_once_with(scratch, 1, allow)
        direct.assert_not_called()
        assert not scratch.exists()


@pytest.mark.parametrize("provider", ["wine", "test-x86_64", "test-aarch64"])
def test_shared_graphics_extensions(tmp_path, monkeypatch, publication, provider):
    from artifact import shared_flatpak as publisher
    from tests.test_shared_proton import proton_recipe

    raw, _ = recipe() if provider == "wine" else proton_recipe(monkeypatch)
    ref = REF.replace("x86_64", "aarch64") if provider == "test-aarch64" else REF
    approval = APP if provider == "test-x86_64" else None
    output = tmp_path / "app"
    with (patch.object(publisher, "_stage_launcher"), patch.object(publisher, "_public_key", return_value=b"key"),
          patch.object(publisher, "_signed"), patch("subprocess.run") as finish):
        publisher.stage_application(output, raw, ref, COMMIT, multiarch_for=approval, **publication)
    args = finish.call_args.args[0]
    assert ("--allow=multiarch" in args) == bool(approval)
    assert not (output / "files/lib/i386-linux-gnu").exists()
    assert not any(str(arg).startswith("--extension=") for arg in args)


def test_partial_sharing_resumes_at_reported_offset(tmp_path):
    import struct

    size = 1024**2
    calls = []

    def ioctl(src, op, packet):
        offset, length = struct.unpack_from("=QQ", packet)
        calls.append((offset, length))
        struct.pack_into("=Q", packet, 40, size)

    for name in ("old", "new"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "app").write_bytes(b"x" * (4 * size))
    with patch("fcntl.ioctl", side_effect=ioctl):
        pilot._share_files([(tmp_path / "old", tmp_path / "new", ["app"])])
    assert calls == [(i * size, (4 - i) * size) for i in range(4)]


def test_dedupe_short_success_difference_and_tail(tmp_path):
    import struct

    window = 64 * 1024**2
    calls = []
    with (tmp_path / "dst").open("wb") as dst:
        def ioctl(src, op, packet):
            off, size, count, _, _, fd, dest, done, status, _ = struct.unpack("=QQHHIqQQiI", packet)
            assert src is dst and op == 0xc0189436 and fd == dst.fileno()
            assert dest == off and count == 1 and done == status == 0
            calls.append((off, size))
            answer = [(16384, 0), (0, 1), (window, 0), (7, 0)][len(calls) - 1]
            struct.pack_into("=Qi", packet, 40, *answer)

        with patch("fcntl.ioctl", side_effect=ioctl):
            pilot._dedupe_ranges(dst, dst, 2 * window + 16384 + 7)
    assert calls == [(0, window), (16384, window), (16384 + window, window), (16384 + 2 * window, 7)]


@pytest.mark.parametrize("done,status", [(0, 0), (100, -5), (100, 2), (500, 0), (3, 0)])
def test_dedupe_stops_on_error_or_invalid_progress(tmp_path, done, status):
    import struct

    def ioctl(src, op, packet):
        struct.pack_into("=Qi", packet, 40, done, status)

    with (tmp_path / "dst").open("wb") as dst, patch("fcntl.ioctl", side_effect=ioctl) as call:
        pilot._dedupe_ranges(dst, dst, 200)
        call.assert_called_once()


def test_interrupted_sharing_keeps_independent_files(tmp_path):
    import struct

    old, new = tmp_path / "old", tmp_path / "new"
    for folder in (old, new):
        folder.mkdir()
        (folder / "file").write_bytes(b"A" * 32768)

    def ioctl(src, op, packet):
        if struct.unpack_from("=Q", packet)[0]:
            raise InterruptedError()
        struct.pack_into("=Q", packet, 40, 16384)

    with patch("fcntl.ioctl", side_effect=ioctl) as call:
        pilot._share_files([(old, new, ["file"])])
        assert call.call_count == 2
    assert (new / "file").read_bytes() == (old / "file").read_bytes()
    (new / "file").write_bytes(b"edit")
    assert (old / "file").read_bytes() == b"A" * 32768
