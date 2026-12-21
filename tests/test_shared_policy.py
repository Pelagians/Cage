"""Ordinary Flatpak launch boundaries, without requiring a desktop."""
import json
import os
from pathlib import Path
import subprocess
from unittest.mock import patch

import pytest

from artifact import storage
from artifact.oci import _INITIAL_PREFIX
from runtime import desktop_launch as desktop
from runtime.shared_flatpak import first_launch, launch, policy
from tests.test_first_launch import APP, COMMIT, REF, mounted, recipe


def instance():
    return (mounted() + "arch=x86_64\nbranch=stable\nruntime-extensions="
            + policy.EXTENSION + "=" + "c" * 64 + ";\n")


def decision(sequence=1, **changes):
    args = dict(revoked=[], approved={COMMIT: REF}, retired={})
    args.update(changes)
    return policy.runtime_policy(sequence, **args)


@pytest.fixture
def approve(tmp_path, monkeypatch):
    pin = tmp_path / "reviewer.gpg"
    pin.write_bytes(b"fixture")
    monkeypatch.setattr(first_launch, "DELIVERY", tmp_path / "plan.json")

    def apply(value, info=None):
        with patch.object(first_launch, "_signed_bytes", return_value=first_launch.canonical(value)):
            return policy.authorize(tmp_path, policy.flatpak_instance(info or instance()))[-1]
    return apply


def test_denial_is_durable_even_during_an_active_session(approve, tmp_path):
    previous = approve(decision())
    previous()
    denied = decision(2, approved={}, revoked=[COMMIT])
    with desktop.lifecycle_lock(tmp_path):
        with pytest.raises(policy.Refusal, match="withdrawn"):
            approve(denied)
        with pytest.raises(desktop.DesktopError):
            previous(existing=True)
    path = tmp_path / "runtime-policy.json"
    assert json.loads(path.read_bytes())["policy"] == denied
    for invalid in (decision(), decision(2), decision(3)):
        with pytest.raises(desktop.DesktopError):
            approve(invalid)
    (tmp_path / "reviewer.gpg").write_bytes(b"foreign")
    with pytest.raises(desktop.DesktopError, match="authority"):
        approve(denied)
    assert json.loads(path.read_bytes())["policy"] == denied


@pytest.mark.parametrize("damage", ["wrong-app", "unknown", "arch", "family", "override", "app-override",
                                    "branch", "missing", "local", "duplicate", "injected", "app-extension"])
def test_denied_ordinary_entry_never_dispatches_wine_or_activation(tmp_path, monkeypatch, damage):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(first_launch, "DELIVERY", tmp_path / "plan.json")
    (tmp_path / "reviewer.gpg").write_bytes(b"fixture")
    mount = policy.EXTENSION + "=" + "c" * 64
    changes = {"wrong-app": ("app-commit=" + "b" * 64, "app-commit=local"), "unknown": (COMMIT, "d" * 64),
               "arch": ("arch=x86_64", "arch=aarch64"), "family": (REF, "org.other.Wine/x86_64/11"),
               "override": ("arch=", "original-runtime-path=/other\narch="),
               "app-override": ("arch=", "original-app-path=/other\narch="),
               "branch": ("branch=stable", "branch=test"), "missing": (mount, ""),
               "local": (mount, policy.EXTENSION + "=local"), "duplicate": (mount, mount + ";" + mount),
               "injected": (mount, mount + ";org.other.Extension=" + COMMIT),
               "app-extension": ("arch=", "app-extensions=org.other.Extension=local\narch=")}
    info = instance().replace(*changes[damage])
    with (patch.object(Path, "read_text", return_value=info),
          patch.object(first_launch, "_signed_bytes", return_value=first_launch.canonical(decision())),
          patch.object(launch.activation, "forward") as forward, patch.object(first_launch, "construct") as build,
          patch.object(subprocess, "Popen") as wine, pytest.raises(ValueError)):
        launch.inside(["/file"])
    forward.assert_not_called()
    build.assert_not_called()
    wine.assert_not_called()
    assert not (tmp_path / APP / "prefix").exists()


def test_retirement_and_interruption(approve, tmp_path):
    check = approve(decision(2, approved={}, retired={COMMIT: REF}))
    check(existing=True)
    with pytest.raises(policy.Refusal):
        check()
    with patch.object(desktop, "_write_state_record", side_effect=OSError), pytest.raises(OSError):
        approve(decision(3))
    check(existing=True)
    (tmp_path / "runtime-policy.json").unlink()
    (tmp_path / "origin.json").touch()
    with pytest.raises(desktop.DesktopError, match="missing"):
        approve(decision())


def test_bad_signature_and_noncanonical_bytes_never_replace_receipt(tmp_path, approve):
    check = approve(decision())
    parser = policy.flatpak_instance(instance())
    for kwargs in (dict(return_value=b"{} "), dict(side_effect=subprocess.CalledProcessError(1, "gpgv"))):
        with patch.object(first_launch, "_signed_bytes", **kwargs), pytest.raises((ValueError, subprocess.SubprocessError)):
            policy.authorize(tmp_path, parser)
        check()


def test_unmanaged_prefix_never_erases_user_files(tmp_path):
    prefix = tmp_path / "data/prefix"
    bundle = tmp_path / "bundle"
    env = dict(os.environ, CAGE_BUNDLE=str(bundle), WINEPREFIX=str(prefix))
    args = ["bash", "-eu", "-c", _INITIAL_PREFIX]
    seed = bundle / "prefix"
    seed.mkdir(parents=True)
    assert subprocess.run(args, env=env).returncode and not prefix.exists()
    (seed / "drive_c").mkdir()
    (seed / "marker").write_text("initial")
    copies = [subprocess.Popen(args, env=env) for _ in range(3)]
    assert [child.wait(timeout=15) for child in copies] == [0] * 3
    assert (prefix / "marker").read_text() == "initial"
    (prefix / "drive_c").rmdir()
    sentinel = prefix / "marker"
    sentinel.write_text("retained")
    assert subprocess.run(args, env=env).returncode and sentinel.read_text() == "retained"


def test_mixed_release_receipts_remain_visible(tmp_path):
    for i, version in enumerate(("1", "bad", "2")):
        path = tmp_path / f"installed/org.test.App{i}/flatpak/installation.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(dict(schemaVersion="cage.release-installation/v" + version,
                                       applicationId=path.parents[1].name, format="flatpak")))
    result = storage.inspect_release_cache(tmp_path)
    assert len(result["errors"]) == 1
    assert [item["applicationId"] for item in result["installations"]] == ["org.test.App0", "org.test.App2"]


def test_scratch_swapped_during_prompt_is_retained(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir(mode=0o700)
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    token = dict(nonce="c" * 32, inode=scratch.stat().st_ino)
    for path in (scratch / ".owner", tmp_path / "work.json"):
        desktop._write_state_record(path, token)
    (foreign / "keep").write_text("retained")

    def consent():
        scratch.rename(tmp_path / "owned")
        scratch.symlink_to(foreign)

    with patch.object(first_launch, "SCRATCH", scratch), pytest.raises(desktop.DesktopError, match="changed"):
        first_launch.recover_construction(tmp_path, {}, consent)
    assert (foreign / "keep").read_text() == "retained"


def test_application_cannot_become_a_retirable_runner_file():
    raw, _ = recipe()
    raw["modules"][0]["mappings"][0]["target"] = "C:/windows/Portable"
    with pytest.raises(desktop.DesktopError, match="Program Files"):
        first_launch.compile_plan(raw, REF, COMMIT)


def test_denial_during_staging_precedes_construction_wine(tmp_path, approve):
    check = approve(decision())
    raw, payload = recipe()
    archive = tmp_path / "payload.zip"
    archive.write_bytes(payload)
    _, manifest, plan, script = first_launch.compile_plan(raw, REF, COMMIT)
    original = first_launch.verify_staging

    def withdraw(*args):
        original(*args)
        with pytest.raises(policy.Refusal):
            approve(decision(2, approved={}, revoked=[COMMIT]))

    with (patch.object(first_launch, "SCRATCH", tmp_path / "scratch"),
          patch.object(first_launch, "admit_construction"),
          patch("compat.static_analysis.pe_file_machine", return_value=0x8664),
          patch.object(first_launch, "verify_staging", side_effect=withdraw),
          patch.object(subprocess, "Popen") as run, pytest.raises(desktop.DesktopError)):
        with first_launch.prepared_seed(archive, manifest, plan, script, 1, owner=tmp_path, check=check):
            pytest.fail("no seed may be published")
    run.assert_not_called()
    assert not (tmp_path / "state.json").exists()


def test_denial_while_flushing_trial_retains_active_pointer(tmp_path, approve):
    check = approve(decision())
    path = tmp_path / "state.json"
    desktop._write_state_record(path, {"sentinel": "kept"})
    trial = tmp_path / "candidate"
    (trial / "drive_c").mkdir(parents=True)
    desktop._write_state_record(trial / ".cage-state.json", {})
    pending = dict(active="candidate", generations=[dict(prefix="candidate", identity={})])

    def deny(prefix):
        with pytest.raises(policy.Refusal):
            approve(decision(2, approved={}, revoked=[COMMIT]))

    with patch.object(desktop, "_flush_tree", side_effect=deny), pytest.raises(desktop.DesktopError):
        desktop.commit_generation(tmp_path, pending, before_commit=lambda _, publish: check(operation=publish))
    assert json.loads(path.read_bytes()) == {"sentinel": "kept"}


def test_machine_and_archive_change(tmp_path, monkeypatch):
    raw, payload = recipe()
    archive = tmp_path / "payload.zip"
    archive.write_bytes(payload)
    _, manifest, plan, script = first_launch.compile_plan(raw, REF, COMMIT)
    with (patch.object(first_launch, "SCRATCH", tmp_path / "scratch"),
          patch.object(first_launch, "admit_construction"),
          patch("compat.static_analysis.pe_file_machine", return_value=0x14c),
          pytest.raises(desktop.DesktopError, match="unsupported portable")):
        with first_launch.prepared_seed(archive, manifest, plan, script, 1, owner=tmp_path):
            pytest.fail("not an x64 application")
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert launch.select_input(manifest) == archive
    archive.write_bytes(b"old")
    with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "/new.zip\n")):
        assert launch.select_input(manifest) == Path("/new.zip")
    assert archive.read_bytes() == b"old"


def test_reuse_cannot_override_a_mandatory_step(tmp_path):
    from datetime import date
    from artifact.shared_flatpak import stage_application
    from runtime.shared_flatpak import authorization

    raw, _ = recipe()
    with pytest.raises(desktop.DesktopError, match="unambiguous"):
        stage_application(tmp_path, raw, REF, COMMIT, updates={}, reviewer=b"", sign=None,
                          release_date=date.today(), mandatory=True, reuse_commit="d" * 64)
    updates = dict(profile="portable/v1", settings=[], documents=[])
    contracts = []
    for digit in "def":
        _, manifest, plan, script = first_launch.compile_plan(raw, REF, digit * 64)
        contracts.append(launch.launch_plan(manifest.to_dict(), plan, updates))
    a, b, c = contracts
    middle = authorization.recovery_approval(c, [b], ["2" * 64])
    chain = authorization.recovery_approval(c, [a, b], ["1" * 64, "2" * 64])
    fresh = authorization.recovery_approval(c, [], [])
    signed = authorization.desktop_routes(c, [fresh, middle, chain], mandatory=True)
    compatible = first_launch.compile_plan(raw, REF, "d" * 64)[2]
    with (patch.object(first_launch, "authenticate", return_value=(manifest, plan, script, compatible)),
          patch.object(first_launch, "_signed_bytes", return_value=first_launch.canonical(signed)),
          pytest.raises(desktop.DesktopError, match="authorization mismatch")):
        launch._delivery(instance())


def test_denial_during_first_flush_stops_prefix_promotion(tmp_path, approve):
    check = approve(decision())
    seed = tmp_path / "seed"
    (seed / "drive_c").mkdir(parents=True)

    def withdraw(partial):
        with pytest.raises(policy.Refusal):
            approve(decision(2, approved={}, revoked=[COMMIT]))

    with patch.object(desktop, "_flush_tree", side_effect=withdraw), pytest.raises(desktop.DesktopError):
        desktop.initialize_state(seed, desktop.inventory_tree(seed), tmp_path, {}, durable=True, authorize=check)
    assert not (tmp_path / "prefix").exists()
    assert not (tmp_path / "state.json").exists()


def test_c_drive_cannot_redirect_the_verified_executable(tmp_path):
    devices = tmp_path / "prefix/dosdevices"
    devices.mkdir(parents=True)
    (devices / "c:").symlink_to("../other")
    with pytest.raises(desktop.DesktopError, match="drive"):
        launch.check_executable(tmp_path, {"prefix": "prefix"}, None)


def test_revocation_between_quiescence_probes_stops_next_server(tmp_path, approve):
    check = approve(decision())
    (tmp_path / "prefix").mkdir()
    (tmp_path / "generations/other").mkdir(parents=True)

    def authorize(operation):
        check(existing=True, operation=operation)
        with pytest.raises(policy.Refusal):
            approve(decision(2, approved={}, revoked=[COMMIT]))

    with patch.object(subprocess, "run") as run, pytest.raises(desktop.DesktopError):
        desktop.assert_quiescent(tmp_path, "server", {}, authorize=authorize)
    assert run.call_count == 1
    assert run.call_args.args[0] == ["server", "-w"]


def test_denied_initial_dispatch_never_starts_cleanup(tmp_path, approve):
    check = approve(decision())
    drives = tmp_path / "prefix/dosdevices"
    drives.mkdir(parents=True)
    (drives / "z:").symlink_to("/")

    def withdraw(prefix, operation):
        with pytest.raises(policy.Refusal):
            approve(decision(2, approved={}, revoked=[COMMIT]))
        return check(existing=True, operation=operation)

    session = launch.activation.session(tmp_path, b"a" * 64, ["editor"], None, withdraw)
    with patch.object(subprocess, "Popen") as start, patch.object(subprocess, "run") as stop:
        with pytest.raises(desktop.DesktopError, match="stale"):
            desktop._run_application(["wine"], "server", {"WINEPREFIX": str(drives.parent)},
                                     tmp_path, tmp_path, session=session)
    start.assert_not_called()
    stop.assert_not_called()


def test_unsigned_policy_cannot_leave_an_exportable_context(tmp_path):
    from artifact import shared_flatpak

    target = tmp_path / "extension"
    with (patch.object(shared_flatpak, "_public_key", return_value=b"public"),
          patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, "gpgv")),
          pytest.raises(subprocess.CalledProcessError)):
        shared_flatpak.stage_policy(target, REF, decision(), lambda data: b"wrong", reviewer=b"test")
    assert not (target / "metadata").exists()
