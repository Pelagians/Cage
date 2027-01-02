"""Ordinary Flatpak launch boundaries, without requiring a desktop."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile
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
        first_launch.recover_construction(tmp_path, {}, consent, app_commit=COMMIT)
    assert (foreign / "keep").read_text() == "retained"


def test_application_cannot_become_a_retirable_runner_file():
    raw, _ = recipe()
    raw["modules"][0]["mappings"][0]["target"] = "C:/windows/Portable"
    with pytest.raises(desktop.DesktopError, match="Program Files"):
        first_launch.compile_plan(raw, REF, COMMIT)


def revoke(approve):
    with pytest.raises(policy.Refusal):
        approve(decision(2, approved={}, revoked=[COMMIT]))


def test_denial_during_staging_precedes_construction_wine(tmp_path, approve):
    check = approve(decision())
    raw, payload = recipe()
    archive = tmp_path / "payload.zip"
    archive.write_bytes(payload)
    _, manifest, plan, script = first_launch.compile_plan(raw, REF, COMMIT)
    original = first_launch.verify_staging

    def withdraw(*args):
        original(*args)
        revoke(approve)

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
        revoke(approve)

    with patch.object(desktop, "_flush_tree", side_effect=deny), pytest.raises(desktop.DesktopError):
        desktop.commit_generation(tmp_path, pending, before_commit=lambda _, publish: check(operation=publish))
    assert json.loads(path.read_bytes()) == {"sentinel": "kept"}


def test_machine_and_archive_change(tmp_path, monkeypatch, approve):
    raw, payload = recipe()
    archive = tmp_path / "payload.zip"
    archive.write_bytes(payload)
    _, manifest, plan, script = first_launch.compile_plan(raw, REF, COMMIT)
    with (patch.object(first_launch, "SCRATCH", tmp_path / "scratch"),
          patch.object(first_launch, "admit_construction"),
          patch("compat.static_analysis.pe_file_machine", return_value=0x14c),
          pytest.raises(desktop.DesktopError, match="unsupported portable")):
        with first_launch.prepared_seed(archive, manifest, plan, script, 1, owner=tmp_path, check=approve(decision())):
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
        contracts.append(first_launch.launch_plan(manifest.to_dict(), plan, updates))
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
        revoke(approve)

    with patch.object(desktop, "_flush_tree", side_effect=withdraw), pytest.raises(desktop.DesktopError):
        desktop.initialize_state(seed, desktop.inventory_tree(seed), tmp_path, {}, durable=True, authorize=check)
    assert not (tmp_path / "prefix").exists()
    assert not (tmp_path / "state.json").exists()


def test_c_drive_cannot_redirect_the_verified_executable(tmp_path):
    devices = tmp_path / "prefix/dosdevices"
    devices.mkdir(parents=True)
    (devices / "c:").symlink_to("../other")
    with pytest.raises(desktop.DesktopError, match="drive"):
        first_launch.check_executable(tmp_path, "prefix", None)


def test_revocation_between_quiescence_probes_stops_next_server(tmp_path, approve):
    check = approve(decision())
    (tmp_path / "prefix").mkdir()
    (tmp_path / "generations/other").mkdir(parents=True)

    def authorize(operation):
        check(existing=True, operation=operation)
        revoke(approve)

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
        revoke(approve)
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


@pytest.fixture
def installed(tmp_path, monkeypatch, request):
    """Run the installed entry and real prefix lifecycle with deterministic Wine and signed inputs."""
    from contextlib import nullcontext
    from runtime.shared_flatpak import authorization as auth

    managed = getattr(request, "param", None) == "managed"
    proton = managed or getattr(request, "param", None) == "proton"
    seed = tmp_path / "seed"
    if proton:
        from tests.test_shared_proton import APP_EXTENSIONS, NATIVE, proton_recipe
        native, extensions = (NATIVE[:-1] + APP_EXTENSIONS[:2], []) if managed else (NATIVE, APP_EXTENSIONS)
        raw, payload = proton_recipe(monkeypatch)
        if managed:
            # The fixture can live on a small tmpfs. Give construction a
            # deterministic allowance unless a test overrides it.
            from types import SimpleNamespace
            monkeypatch.setattr(first_launch.shutil, "disk_usage", lambda path: SimpleNamespace(free=8 * 1024**3))
            raw["sources"][0].update(policy="redistributable", url="https://fixture.invalid/payload.zip")
            monkeypatch.setattr(first_launch, "EXTRA", tmp_path / "extra")
            first_launch.EXTRA.mkdir()
            (first_launch.EXTRA / "payload.zip").write_bytes(payload)
        runtime = tmp_path / "cage"
        runtime.mkdir()
        for name in ("ge", "depot"):
            (runtime / name).symlink_to(f"../share/cage/{name}/extra/{name}")
            base = tmp_path / "share/cage" / name
            (base / "extra" / name).mkdir(parents=True)
            (base / ".ref").touch()
        monkeypatch.setattr(first_launch, "RUNTIME", runtime)
        from runtime.shared_flatpak import proton as provider
        target = provider.lock(raw["runtime"]["provider"])
        target["extraDigest"] = desktop.digest_json([
            row for name in provider.PAYLOADS for row in desktop.inventory_tree(tmp_path / "share/cage" / name / "extra")
        ])
        (runtime / "tools").mkdir()
        (runtime / "tools/pv").symlink_to("../../share/cage/depot/extra/pv")
        tools = tmp_path / "share/cage/depot/extra/pv"
        (tools / "bin").mkdir(parents=True)
        (tools / "stock-bin").mkdir()
        (tools / "bin/.ref").touch()
        for name in ("umu-run", "pressure-vessel-wrap", "pressure-vessel-unruntime"):
            program = tools / "bin" / name
            program.write_bytes(b"approved")
            program.chmod(0o755)
        monkeypatch.setattr("compat.static_analysis.pe_file_machine", lambda path: 0x8664)
        seed /= "pfx"
    else:
        raw, payload = recipe()
    for file in ("drive_c/Program Files/Portable/app.exe", "drive_c/windows/core.dll"):
        (seed / file).parent.mkdir(parents=True)
        (seed / file).write_bytes(b"application")
    (seed / "dosdevices").mkdir()
    (seed / "dosdevices/c:").symlink_to("../drive_c")
    if proton:
        for name in ("system.reg", "user.reg", "userdef.reg"):
            (seed / name).write_bytes(b"WINE REGISTRY Version 2\n#arch=win64\n")
        seed = seed.parent
        for name in ("version", "tracked_files"):
            (seed / name).write_bytes(b"setup")
    root = tmp_path / APP
    info = tmp_path / "info"
    (tmp_path / "reviewer.gpg").write_bytes(b"fixture")
    monkeypatch.setattr(first_launch, "DELIVERY", tmp_path / "plan.json")
    monkeypatch.setattr(launch, "Path", lambda path: info if path == "/.flatpak-info" else Path(path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    (tmp_path / "payload.zip").write_bytes(payload)
    monkeypatch.setattr(first_launch, "prepared_seed", lambda *a, **kw: nullcontext((seed, desktop.inventory_tree(seed))))
    monkeypatch.setattr(desktop, "assert_quiescent", lambda *a, **kw: None)
    updates = dict(profile="portable/v1", settings=[], documents=[] if proton else getattr(request, "param", []))

    def run(tip, runtime, *history, reuse=None, version="1", policy_value=None, rollback=False, status=0,
            revision=None, summary="Local proof", check=False, lock_fd=None, replacement=None):
        source = dict(raw, version=version, desktop=dict(raw["desktop"], summary=summary))
        size = len(payload) if managed else None
        if replacement is not None:
            archive = first_launch.EXTRA / "payload.zip"
            with zipfile.ZipFile(archive, "w") as output:
                output.writestr(zipfile.ZipInfo("app.exe"), replacement)
            size = archive.stat().st_size
            source["sources"] = [dict(raw["sources"][0], sha256=first_launch.sha256_file(archive))]
            files, verify = raw["modules"]
            source["modules"] = [files, dict(verify, file=dict(verify["file"], sha256=hashlib.sha256(replacement).hexdigest()))]
            (seed / "pfx/drive_c/Program Files/Portable/app.exe").write_bytes(replacement)
        envelope, manifest, plan, _ = first_launch.compile_plan(
            source, REF, runtime, multiarch_for=APP if proton else None, portable_size=size)
        if revision is not None:
            from artifact.revisions import identity
            first_launch.bind_revision(envelope, plan, dict(appRevision=revision, inputsSha256=identity(manifest)[1]))
        contract = first_launch.launch_plan(manifest.to_dict(), plan, updates)
        run.release = (contract, tip)
        histories = [([], [])]
        if history:
            contracts, commits = zip(*history)
            histories.append((list(contracts), list(commits)))
        signed = {"plan.json": envelope, "migration.json": auth.compile_routes(contract, histories),
                  "runtime-policy.json": policy_value or decision(approved={k * 64: REF for k in "abcd"})}
        overlap = tmp_path / "overlap.json"
        if reuse:
            signed[overlap.name], _ = first_launch.compile_overlap(envelope, plan, reuse)
            overlap.touch()
        else:
            overlap.unlink(missing_ok=True)
        mounted = instance().replace("b" * 64, tip).replace(COMMIT, runtime)
        if proton:
            tool = "e" * 64
            approved = signed["runtime-policy.json"]["approved"].copy()
            signed["runtime-policy.json"] = dict(signed["runtime-policy.json"], approved=approved)
            for parent in list(approved):
                key, ref = policy.tools_approval(plan["target"]["provider"], REF, parent, tool, tools,
                                                 native=native, app=extensions)
                approved[key] = ref
            mounted = mounted.rstrip() + ";".join([*native, f"{policy.TOOLS}={tool}"]) + "\n"
            mounted += f"app-extensions={';'.join(extensions)}\n[Context]\nfeatures=multiarch;\n"
        info.write_text(mounted)

        def session(root, release, args, folder, verify):
            return lambda *a, env, **kw: verify(Path(env["WINEPREFIX"]), lambda: status)

        with (patch.object(first_launch, "_signed_bytes", lambda p: first_launch.canonical(signed[p.name])),
              patch.object(subprocess, "check_output", return_value=plan["target"].get("wineVersionOutput")),
              patch.object(launch.activation, "session", session)):
            assert launch.inside([], rollback=rollback, check_only=check, lock_fd=lock_fd) == status
        return contract, tip

    return root, run


@pytest.mark.parametrize("installed", ["proton"], indirect=True)
@pytest.mark.parametrize("directory", ["depot/extra/pv/bin", "ge", "depot"])
def test_proton_session_retains_tools_deployment(installed, directory):
    root, run = installed
    marker = root.parent / "share/cage" / directory / ".ref"

    def busy():
        probe = """import fcntl, sys
with open(sys.argv[1], 'r+b') as stream:
    try:
        fcntl.lockf(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit(42)
"""
        result = subprocess.run([sys.executable, "-I", "-c", probe, marker])
        assert result.returncode in (0, 42)
        return result.returncode == 42

    real = desktop._launch_locked

    def check(*args, **kwargs):
        assert busy()
        return real(*args, **kwargs)

    with patch.object(desktop, "_launch_locked", check):
        run("1" * 64, COMMIT)
    assert not busy()
    marker.unlink()
    with pytest.raises(FileNotFoundError):
        run("1" * 64, COMMIT)


@pytest.mark.parametrize("installed", ["proton"], indirect=True)
@pytest.mark.parametrize("cut", ["intent", "partial", "promoted", "nonzero", "origin", "state", "cleanup"])
@pytest.mark.parametrize("successor", [False, True])
def test_first_proton_trial(installed, cut, successor):
    root, run = installed
    write, unlink = desktop._write_state_record, Path.unlink

    def interrupt(path, value):
        write(path, value)
        if path.name == dict(intent="origin.pending", partial="partial.json",
                             origin="origin.json", state="state.json").get(cut):
            raise InterruptedError

    def cleanup(path, *args, **kwargs):
        if path.name == "origin.pending":
            raise InterruptedError
        unlink(path, *args, **kwargs)

    first, second = "1" * 64, "2" * 64
    if cut == "nonzero":
        run(first, COMMIT, status=27)
    elif cut == "promoted":
        with patch.object(desktop, "_launch_locked", side_effect=InterruptedError), pytest.raises(InterruptedError):
            run(first, COMMIT)
    else:
        with (patch.object(desktop, "_write_state_record", interrupt),
              patch.object(Path, "unlink", cleanup), patch.object(desktop.shutil, "rmtree"),
              pytest.raises(InterruptedError)):
            run(first, COMMIT)
    previous = run.release
    intent = (root / "origin.pending").read_bytes()
    committed = cut in ("state", "cleanup")
    assert (root / "state.json").exists() == committed
    save = root / "prefix/pfx/drive_c/save"
    if save.parent.exists():
        save.write_bytes(b"keep")
    if successor:
        with pytest.raises(desktop.DesktopError):
            run(second, COMMIT, version="2")
        assert (root / "origin.pending").read_bytes() == intent
        if cut in ("promoted", "nonzero", "origin"):
            with pytest.raises(desktop.DesktopError, match="initial trial"):
                run(second, COMMIT, previous, version="2")
            assert not (root / "state.json").exists()
            assert (root / "origin.pending").read_bytes() == intent
            run(first, COMMIT)
        run(second, COMMIT, previous, version="2")
    else:
        run(first, COMMIT)
    assert not (root / "origin.pending").exists() and not (root / "partial.json").exists()
    if cut not in ("intent", "partial"):
        assert save.read_bytes() == b"keep"
        assert (root / "origin.json").read_bytes() == intent


@pytest.mark.parametrize("installed", ["proton"], indirect=True)
@pytest.mark.parametrize("damage", ["state.json", "origin.json", "prefix/.cage-state.json", "partial.json", "layout"])
def test_inconsistent_first_trial_keeps_evidence(installed, damage):
    root, run = installed
    with patch.object(first_launch, "_finish_construction", side_effect=InterruptedError), pytest.raises(InterruptedError):
        run("1" * 64, COMMIT)
    previous = run.release
    pending = (root / "origin.pending").read_bytes()
    if damage == "layout":
        (root / "prefix/pfx/drive_c").rename(root / "prefix/drive_c")
    else:
        desktop._write_state_record(root / damage, {})
    for args in [("1" * 64, COMMIT), ("2" * 64, COMMIT, previous)]:
        with pytest.raises(desktop.DesktopError):
            run(*args, version="2" if len(args) == 3 else "1")
        assert (root / "origin.pending").read_bytes() == pending


@pytest.mark.parametrize("installed", ["proton"], indirect=True)
def test_only_approved_successor_reconciles_committed_proton_trial(installed):
    root, run = installed
    with patch.object(first_launch, "_finish_construction", side_effect=InterruptedError), pytest.raises(InterruptedError):
        run("1" * 64, COMMIT)
    previous = run.release
    replacement = "d" * 64
    approved = decision(2, revoked=[COMMIT], approved={replacement: REF})
    with pytest.raises(policy.Refusal):
        run("1" * 64, COMMIT, policy_value=approved)
    assert (root / "origin.pending").exists()
    run("2" * 64, replacement, previous, policy_value=approved)
    assert not (root / "origin.pending").exists()


@pytest.mark.parametrize("cut", ["intent", "empty", "partial", "promoted", "state", "receipt"])
def test_replacement_after_interrupted_first_construction(installed, cut):
    root, run = installed
    write = desktop._write_state_record
    # Simulate a power loss without letting initialize_state clean up the partial.
    def interrupt(path, value):
        if (cut, path.name) in (("empty", "partial.json"), ("promoted", "state.json")):
            raise InterruptedError
        write(path, value)
        if path.name == dict(intent="origin.pending", partial="partial.json",
                             state="state.json", receipt="origin.json").get(cut):
            raise InterruptedError

    with (patch.object(desktop, "_write_state_record", interrupt),
          patch.object(desktop.shutil, "rmtree"),
          pytest.raises(InterruptedError)):
        run("1"*64, COMMIT)
    pending = root / "origin.pending"
    original = pending.read_bytes()
    raw, _ = recipe()
    _, manifest, plan, _ = first_launch.compile_plan(raw, REF, COMMIT)
    updates = dict(profile="portable/v1", settings=[], documents=[])
    old = first_launch.launch_plan(manifest.to_dict(), plan, updates)
    _, _, middle, _ = first_launch.compile_plan(raw, REF, "c"*64)
    intermediate = first_launch.launch_plan(manifest.to_dict(), middle, updates)
    replacement = "d"*64
    approved = decision(2, revoked=[COMMIT], approved={replacement: REF})
    for history in ((), ((old, "3"*64),), ((old, "1"*64), (intermediate, "2"*64))):
        with pytest.raises(desktop.DesktopError):
            run("4"*64, replacement, *history, policy_value=approved)
        assert pending.read_bytes() == original
        if cut == "empty":
            assert (root / "prefix.partial").is_dir()
    with pytest.raises(policy.Refusal):
        run("1"*64, COMMIT, policy_value=approved)
    proof = root / "partial.json"
    if proof.exists():
        saved = proof.read_bytes()
        tree = root / ("prefix.partial" if cut == "partial" else "prefix")
        inode = tree.stat().st_ino
        for change in (dict(inode=inode + 1), dict(identity={})):
            conflict = dict(json.loads(saved), **change)
            write(proof, conflict)
            with pytest.raises(desktop.DesktopError, match="partial"):
                run("4"*64, replacement, (old, "1"*64), policy_value=approved)
            assert storage.read_json(proof) == conflict and pending.read_bytes() == original
            assert tree.stat().st_ino == inode
        proof.write_bytes(saved)
    run("4"*64, replacement, (old, "1"*64), policy_value=approved)
    assert not pending.exists() and not (root / "prefix.partial").exists()
    entries = desktop._read_generations(root)["generations"]
    if cut in ("intent", "empty", "partial"):
        assert len(entries) == 1 and storage.read_json(root / "origin.json")["appCommit"] == "4"*64
    else:
        assert len(entries) == 2 and entries[-1]["appCommit"] == "4"*64
        assert (root / "origin.json").read_bytes() == original


@pytest.mark.parametrize("damage", ["different", "malformed", "link"])
def test_conflicting_unpromoted_marker_is_retained(installed, damage):
    root, run = installed
    with (patch.object(desktop, "_flush_tree", side_effect=InterruptedError),
          patch.object(desktop.shutil, "rmtree"), pytest.raises(InterruptedError)):
        run("1"*64, COMMIT)
    marker = root / "prefix.partial/.cage-state.json"
    original = marker.read_bytes()
    if damage == "link":
        marker.rename(root / "saved")
        marker.symlink_to(root / "saved")
    else:
        marker.write_text("{" if damage == "malformed" else "{}")
    before = desktop.inventory_tree(root, state_snapshot=True)
    with pytest.raises((desktop.DesktopError, storage.StorageError, json.JSONDecodeError)):
        run("1"*64, COMMIT)
    assert desktop.inventory_tree(root, state_snapshot=True) == before
    marker.unlink()
    marker.write_bytes(original)
    run("1"*64, COMMIT)
    assert not marker.parent.exists()


def test_idle_and_reused_prefix_only_need_dispatch_probe(installed):
    _, run = installed
    policy.flatpak_instance.cache_clear()
    first = run("1" * 64, COMMIT)
    assert policy.flatpak_instance.cache_info().misses == 1
    with patch.object(desktop, "assert_quiescent") as probe:
        run("1" * 64, COMMIT)
        run("2" * 64, "b" * 64, first, reuse=COMMIT)
        assert probe.call_count == 2
        assert all(call.kwargs["authorize"] for call in probe.call_args_list)
    assert policy.flatpak_instance.cache_info().misses == 2


def test_post_update_idle_checks_once_and_retires_after_rollback(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    run("2"*64, "b"*64, first, status=1)
    failed = root / storage.read_json(root / "editor-trial.json")["candidate"]
    dll = "drive_c/windows/core.dll"
    (failed / "saved").write_bytes(b"draft")
    run("4"*64, "d"*64, first)
    run("1"*64, COMMIT, rollback=True)
    record = desktop._read_generations(root)
    assert (failed / dll).exists()
    with patch.object(desktop, "assert_quiescent", side_effect=desktop.DesktopError("busy")), pytest.raises(
            desktop.DesktopError, match="busy"):
        run("1"*64, COMMIT)
    assert (failed / dll).exists()
    with patch.object(desktop, "assert_quiescent") as probe:
        run("1"*64, COMMIT)
        probe.assert_called_once()
    assert not (failed / dll).exists()
    assert (failed / "saved").read_bytes() == b"draft"
    assert all((root / g["prefix"] / dll).exists() for g in record["generations"])


def test_idle_update_still_rechecks_live_policy(installed):
    _, run = installed
    first = run("1"*64, COMMIT)
    run("2"*64, "b"*64, first)
    with (patch.object(desktop, "assert_quiescent") as probe,
          patch.object(first_launch, "sha256_file", wraps=first_launch.sha256_file) as sha,
          patch.object(policy, "_record", wraps=policy._record) as record):
        run("2"*64, "b"*64, first)
    probe.assert_called_once()
    assert sum(c.args[0].name == "reviewer.gpg" for c in sha.call_args_list) == 1
    assert record.call_count > 1


@pytest.mark.parametrize("start", ["fresh", "update", "reuse", "retire"])
def test_compatible_deployment_precedes_next_release(installed, start):
    root, run = installed
    a, b = "a" * 64, "b" * 64
    history = []
    if start != "fresh":
        history.append(run("1" * 64, a))
    reuse = a if start in {"reuse", "retire"} else None
    second = run("2" * 64, b, *history, reuse=reuse)
    run("2" * 64, b, *history, reuse=reuse)
    if reuse:
        assert desktop._read_generations(root)["active"] == "prefix"
    if start == "retire":
        run("2" * 64, b, *history, reuse=a, policy_value=decision(2, retired={b: REF}))
    else:
        if reuse:
            history.clear()
        run("3" * 64, b, *history, second, version="2")
        assert len(desktop._read_generations(root)["generations"]) == 2 + (start == "update")


@pytest.fixture
def failed_trial(installed):
    root, run = installed
    first = run("1" * 64, COMMIT)
    failed = run("2" * 64, "b" * 64, first, status=1)
    receipt = storage.read_json(root / "editor-trial.json")
    assert storage.read_json(root / "transaction.json") == dict(
        status="trial", action="update", previous="prefix", candidate=receipt["candidate"],
        runtimeMigration=receipt["runtimeMigration"])
    return root, run, first, failed


@pytest.mark.parametrize("destination", ["b", "d"])
def test_interrupted_trial_replaced_from_committed_parent(failed_trial, destination):
    root, run, first, _ = failed_trial
    trial = root / storage.read_json(root / "editor-trial.json")["candidate"]
    saved = trial / "local.bin"
    saved.write_bytes(b"saved\0work")
    assert desktop._read_generations(root)["active"] == "prefix"
    if destination == "b":
        run("2" * 64, "b" * 64, first)
    else:
        run("4" * 64, "d" * 64, first, policy_value=decision(
            2, revoked=["b" * 64], approved={COMMIT: REF, "d" * 64: REF}))
    record = desktop._read_generations(root)
    assert record["previous"] == "prefix" and root / record["active"] != trial
    assert saved.read_bytes() == b"saved\0work"


@pytest.mark.parametrize("installed", [["drive_c/users/*/Documents/proof.txt"]], indirect=True)
def test_interrupted_editor_retry_copies_committed_document(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    run("1"*64, COMMIT)
    relative = "drive_c/users/Public/Documents/proof.txt"
    committed = root / "prefix" / relative
    committed.parent.mkdir(parents=True, exist_ok=True)
    committed.write_bytes(b"firstreopen")
    run("2"*64, "b"*64, first, status=1)
    trial = root / storage.read_json(root / "transaction.json")["candidate"] / relative
    assert trial.read_bytes() == b"firstreopen"
    trial.write_bytes(b"update")
    run("2"*64, "b"*64, first)
    active = root / desktop._read_generations(root)["active"] / relative
    assert active != trial and active.read_bytes() == committed.read_bytes() == b"firstreopen"
    assert trial.read_bytes() == b"update"


def test_failed_rollback_preserves_both_generations_and_allows_retry(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    run("2"*64, "b"*64, first)
    before = desktop._read_generations(root)
    run("1"*64, COMMIT, rollback=True, status=1)
    trial = root / storage.read_json(root / "transaction.json")["candidate"]
    (trial / "unsaved").write_bytes(b"work")
    assert desktop._read_generations(root) == before
    run("1"*64, COMMIT, rollback=True)
    assert (trial / "unsaved").read_bytes() == b"work"
    assert desktop._read_generations(root)["previous"] == before["active"]


@pytest.mark.parametrize("fault", ["receipt", "transaction", "parent"])
def test_trial_evidence_change_during_replacement_stops_dispatch(failed_trial, monkeypatch, fault):
    root, run, first, _ = failed_trial
    trial = root / "editor-trial.json"
    old = trial.read_bytes()
    saved = root / storage.read_json(trial)["candidate"] / "private"
    saved.write_bytes(b"draft")
    prepare = desktop.prepare_generation

    def interrupt(*args, **kwargs):
        result = prepare(*args, **kwargs)
        if fault == "receipt":
            trial.rename(root / "recovery-copy")
        else:
            tx = root / "transaction.json"
            field = "status" if fault == "transaction" else "previous"
            desktop._write_state_record(tx, dict(storage.read_json(tx), **{field: "wrong"}))
        return result

    monkeypatch.setattr(desktop, "prepare_generation", interrupt)
    with pytest.raises(desktop.DesktopError):
        run("4"*64, "d"*64, first)
    assert (root / "recovery-copy" if fault == "receipt" else trial).read_bytes() == old
    assert desktop._read_generations(root)["active"] == "prefix" and saved.read_bytes() == b"draft"


def test_overlap_cannot_strand_a_recoverable_trial(failed_trial):
    root, run, first, _ = failed_trial
    run("4"*64, "d"*64, first, reuse=COMMIT, policy_value=decision(
        2, approved={COMMIT: REF, "d"*64: REF}, revoked=["b"*64]))
    assert desktop._read_generations(root)["previous"] == "prefix"


def test_origin_commit_has_one_authoritative_source(installed):
    root, run = installed
    first, _ = run("1"*64, COMMIT)
    record = desktop._read_generations(root)
    record["generations"][0]["appCommit"] = "3"*64
    desktop._write_state_record(root / "state.json", record)
    with pytest.raises(desktop.DesktopError):
        run("2"*64, "b"*64, (first, "3"*64), reuse=COMMIT)


def test_series_of_directly_approved_rebuilds_and_real_migrations(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    prefix = root / "prefix"
    marker = prefix / ".cage-state.json"
    provenance = (prefix.stat().st_ino, marker.read_bytes(), (root / "origin.json").read_bytes())
    second = run("2"*64, "b"*64, first, reuse=COMMIT)
    size = (root / "state.json").stat().st_size
    third = run("3"*64, "c"*64, second, reuse=COMMIT)
    run("3"*64, "c"*64, second, reuse=COMMIT)
    from artifact.installed import _state
    observation = _state(root, True, None)
    assert observation["appCommit"] == "3"*64 and observation["activeGeneration"] == "prefix"
    assert observation["constructionIdentity"] != observation["deploymentIdentity"]
    assert (root / "state.json").stat().st_size == size
    assert provenance == (prefix.stat().st_ino, marker.read_bytes(), (root / "origin.json").read_bytes())
    assert not (root / "generations").exists()
    # A pair naming only C cannot authorize the physical A prefix under D.
    fourth = run("4"*64, "d"*64, third, reuse="c"*64)
    migrated = desktop._read_generations(root)
    assert len(migrated["generations"]) == 2
    assert migrated["generations"][-1]["runtimeMigration"]["from"] == migrated["generations"][0]["deployment"]["identity"]
    # A later compatible rebuild can also retain a genuinely migrated generation.
    fifth = run("5"*64, "b"*64, third, fourth, reuse="d"*64)
    assert desktop._read_generations(root)["active"] == migrated["active"]
    run("6"*64, "b"*64, fifth, version="2")
    run("5"*64, "b"*64, third, fourth, rollback=True, reuse="d"*64)
    run("5"*64, "b"*64, third, fourth, reuse="d"*64)
    assert len(desktop._read_generations(root)["generations"]) == 4


@pytest.mark.parametrize("failure", ["nonzero", "write", "withdraw", "retired", "changed-origin"])
def test_advancement_requires_success_and_still_current_authority(installed, monkeypatch, failure):
    root, run = installed
    first = run("1"*64, COMMIT)
    before = (root / "state.json").read_bytes()
    b = "b"*64

    def advance(**options):
        return run("2"*64, b, first, reuse=COMMIT, **options)

    if failure == "nonzero":
        advance(status=1)
    elif failure == "retired":
        with pytest.raises(policy.Refusal):
            advance(policy_value=decision(2, retired={b: REF}))
    elif failure == "write":
        with patch.object(desktop, "_write_state_record", side_effect=OSError("full")), pytest.raises(OSError):
            advance()
    else:
        def interrupt(prefix):
            if failure == "changed-origin":
                path = root / "origin.json"
                desktop._write_state_record(path, dict(storage.read_json(path), appCommit="4"*64))
            else:
                with pytest.raises(policy.Refusal):
                    run("2"*64, b, first, reuse=COMMIT, policy_value=decision(2, revoked=[b]))
        monkeypatch.setattr(desktop, "_flush_tree", interrupt)
        with pytest.raises(desktop.DesktopError):
            advance()
    assert (root / "state.json").read_bytes() == before


@pytest.mark.parametrize("withdrawn", ["a", "b"])
def test_reuse_requires_permitted_construction_and_mounted_deployments(installed, withdrawn):
    root, run = installed
    first = run("1"*64, COMMIT)
    second = run("2"*64, "b"*64, first, reuse=COMMIT)
    newer = decision(2, approved={n*64: REF for n in "abd" if n != withdrawn}, revoked=[withdrawn*64])
    with pytest.raises(policy.Refusal):
        run("2"*64, "b"*64, first, reuse=COMMIT, policy_value=newer)
    run("4"*64, "d"*64, second, reuse=COMMIT, policy_value=newer)
    assert len(desktop._read_generations(root)["generations"]) == 2


def test_reuse_requires_a_complete_signed_path(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    for bad in ([], [(first[0], "4"*64)]):
        with pytest.raises(desktop.DesktopError):
            run("2"*64, "b"*64, *bad, reuse=COMMIT)
    middle = run("2"*64, "b"*64, first, reuse=COMMIT)
    with pytest.raises(desktop.DesktopError):
        run("2"*64, "b"*64, first)  # no overlap
    with pytest.raises(desktop.DesktopError):
        run("3"*64, "c"*64, first, middle)  # starts from a stale predecessor
    barrier = dict(middle[0], constructionDigest="c"*64, target=dict(middle[0]["target"], commit="c"*64))
    with pytest.raises(policy.Refusal, match="intermediate release"):
        run("4"*64, "d"*64, middle, (barrier, "3"*64))
    with pytest.raises(policy.Refusal, match="intermediate runtime"):
        run("4"*64, "d"*64, middle, (barrier, "3"*64), policy_value=decision(
            2, revoked=["c"*64], approved={n*64: REF for n in "abd"}))
    assert desktop._read_generations(root)["active"] == "prefix"


def test_repeated_interrupted_replacements_retire_only_verified_runner_files(installed):
    from artifact.installed import _state

    root, run = installed
    first = run("1"*64, COMMIT)
    prior = []
    for n, runtime in enumerate("bbc", 2):
        run(str(n)*64, runtime*64, first, status=1)
        trial = root / storage.read_json(root / "editor-trial.json")["candidate"]
        (trial / "draft").write_bytes(b"saved\0work")
        prior.append(trial)
    run("5"*64, "d"*64, first)
    active = desktop._read_generations(root)
    # Power loss after publishing state but before updating advisory transaction status.
    desktop._write_state_record(root / "transaction.json", desktop.generation_transaction(
        active["generations"][-1], active["previous"], "trial"))
    assert _state(root, True, None)["status"] == "initialized"
    run("5"*64, "d"*64, first)
    states = {}
    assert _state(root, True, states)["status"] == "initialized"
    assert states[root]["reconciledCandidates"] == sorted(str(p.relative_to(root)) for p in prior)
    for file, error in (("transaction.json", "missing trial transaction"), ("editor-trial.json", "missing editor receipt")):
        path = root / file
        saved = path.rename(root / "saved")
        observation = _state(root, True, None)
        assert observation["status"] == "inconsistent" and error in observation["error"]
        assert not path.exists()
        saved.rename(path)
    (root / "generations" / ("f"*32)).mkdir()
    assert _state(root, True, None)["status"] == "recovery"
    for trial in prior:
        assert (trial / "draft").read_bytes() == b"saved\0work"
        assert not (trial / "drive_c/windows/core.dll").exists()
        assert (trial / "drive_c/Program Files/Portable/app.exe").read_bytes() == b"application"
    for generation in active["generations"]:
        assert (root / generation["prefix"] / "drive_c/windows/core.dll").is_file()


@pytest.mark.parametrize("damage", ["missing", "corrupt", "marker", "transaction", "lost-transaction", "ownership"])
def test_replacement_never_overwrites_ambiguous_recovery_evidence(failed_trial, damage):
    from artifact.installed import _state

    root, run, first, _ = failed_trial
    assert _state(root, True, None)["status"] == "recovery"
    receipt = root / "editor-trial.json"
    old = root / storage.read_json(receipt)["candidate"]
    tx = root / "transaction.json"
    if damage == "missing":
        receipt.rename(root / "saved")
    if damage == "corrupt":
        receipt.write_text("{")
    if damage == "marker":
        (old / ".cage-state.json").write_text("{}")
    if damage == "transaction":
        desktop._write_state_record(tx, dict(storage.read_json(tx), previous="foreign"))
    if damage == "lost-transaction":
        tx.rename(root / "saved")
    if damage == "ownership":
        (old / storage.MARKER).write_text("{}")
    before = desktop.inventory_tree(root, state_snapshot=True)
    assert _state(root, True, None)["status"] == "inconsistent"
    for check in (True, False):
        with pytest.raises(policy.Refusal, match="Restore the interrupted"):
            run("4"*64, "d"*64, first, check=check)
    assert desktop.inventory_tree(root, state_snapshot=True) == before


def test_interrupted_replacement_needs_a_signed_edge_even_if_trial_is_retired(failed_trial):
    root, run, first, failed = failed_trial
    retained = (root / "editor-trial.json").read_bytes()
    retired = decision(2, approved={COMMIT: REF, "d"*64: REF}, retired={"b"*64: REF})
    with pytest.raises(policy.Refusal):
        run("4"*64, "d"*64, failed, policy_value=retired)
    assert (root / "editor-trial.json").read_bytes() == retained
    run("4"*64, "d"*64, first, policy_value=retired)
    assert desktop._read_generations(root)["previous"] == "prefix"


@pytest.mark.parametrize("damage", ["transaction.json", "editor-trial.json", storage.MARKER])
def test_lost_recovery_evidence_before_commit_never_promotes(installed, monkeypatch, damage):
    root, run = installed
    first = run("1"*64, COMMIT)
    before = (root / "state.json").read_bytes()

    def damage_trial(prefix):
        path = (prefix if damage == storage.MARKER else root) / damage
        path.write_text("{}")

    monkeypatch.setattr(desktop, "_flush_tree", damage_trial)
    with pytest.raises((storage.StorageError, desktop.DesktopError)):
        run("2"*64, "b"*64, first)
    assert (root / "state.json").read_bytes() == before


def test_rollback_verifies_active_deployment_even_when_only_reading_documents(installed):
    root, run = installed
    first = run("1"*64, COMMIT)
    second = run("2"*64, "b"*64, first)
    run("3"*64, "c"*64, first, second, reuse="b"*64)
    record = desktop._read_generations(root)
    record["generations"][-1]["deployment"]["historyDigest"] = "0"*64
    desktop._write_state_record(root / "state.json", record)
    with pytest.raises(desktop.DesktopError):
        run("1"*64, COMMIT, rollback=True)


def test_return_to_same_construction_still_requires_a_new_trial(installed):
    root, run = installed
    a = run("1"*64, COMMIT)
    b = run("2"*64, "b"*64, a)
    original = desktop._read_generations(root)
    c = run("3"*64, "c"*64, a, b, reuse="b"*64)
    rebuilt = run("4"*64, COMMIT, c, reuse="b"*64)
    run("5"*64, "b"*64, rebuilt)
    active = desktop._read_generations(root)
    assert active["previous"] == original["active"]
    assert active["generations"][-1]["appCommit"] == "5"*64
    run("5"*64, "b"*64, rebuilt)


def test_stale_committed_receipt_after_next_update_is_not_a_recovery_source(installed):
    root, run = installed
    a = run("1"*64, COMMIT)
    b = run("2"*64, "b"*64, a)
    path = root / "editor-trial.json"
    old = path.read_bytes()
    run("3"*64, "c"*64, a, b)
    path.write_bytes(old)
    with pytest.raises(policy.Refusal, match="Restore"):
        run("3"*64, "c"*64, a, b)
    assert path.read_bytes() == old


@pytest.mark.parametrize("installed", [["drive_c/users/*/Documents"]], indirect=True)
@pytest.mark.parametrize("account", ["Public", "owner"])
def test_interrupted_replacements_share_workspace_and_import_conflict_once(installed, monkeypatch, account):
    root, run = installed
    folder = root.parent / "doc/grant/work"
    folder.mkdir(parents=True)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(root.parent))
    monkeypatch.setattr(launch.workspace, "select_directory", lambda: folder)
    monkeypatch.setattr(subprocess, "call", lambda *a, **kw: 0)
    first = run("1"*64, COMMIT)
    original = folder / "draft.bin"
    original.write_bytes(b"original")
    inode = original.stat().st_ino
    relative = f"drive_c/users/{account}/Documents"
    if account != "Public":
        committed = root / "prefix" / relative
        committed.mkdir(parents=True)
        (committed / original.name).write_bytes(b"original")
    run("2"*64, "b"*64, first, status=1)
    trial = root / storage.read_json(root / "editor-trial.json")["candidate"]
    local = trial / relative
    if account == "Public":
        assert local.readlink() == folder
        local.unlink()
        local.mkdir()
    else:
        assert (local / original.name).read_bytes() == b"original"
    (local / original.name).write_bytes(b"other\0draft")
    (trial / "private.ini").write_bytes(b"old settings")
    value = decision(2, revoked=["b"*64], approved={COMMIT: REF, "d"*64: REF})
    for result in (1, 0):
        run("4"*64, "d"*64, first, policy_value=value, status=result)
        new = root / storage.read_json(root / "editor-trial.json")["candidate"]
        assert (new / launch.workspace.DOCUMENTS).readlink() == folder
        assert not (new / "private.ini").exists()
        claim = storage.read_json(new / storage.MARKER)
        assert claim["recovered"]["prefix"] == str(trial.relative_to(root))
        if result == 1:
            assert claim["documents"][0]["source"] == f"{relative}/{original.name}"
        assert original.stat().st_ino == inode and original.read_bytes() == b"original"
        assert sorted(p.read_bytes() for p in folder.glob("*.bin")) == [b"original", b"other\0draft"]
        assert (local / original.name).read_bytes() == b"other\0draft"
        trial = new


def test_trial_transaction_changes_while_staging(failed_trial, monkeypatch):
    from contextlib import contextmanager
    root, run, first, _ = failed_trial
    path = root / "transaction.json"
    receipt = (root / "editor-trial.json").read_bytes()
    prepare = first_launch.prepared_seed

    @contextmanager
    def interrupt(*args, **kwargs):
        with prepare(*args, **kwargs) as seed:
            path.unlink()
            yield seed

    monkeypatch.setattr(first_launch, "prepared_seed", interrupt)
    with pytest.raises((desktop.DesktopError, storage.StorageError)):
        run("4"*64, "d"*64, first)
    assert not path.exists() and (root / "editor-trial.json").read_bytes() == receipt


@pytest.mark.parametrize("status", ["retired-builder", "revoked-builder", "retired-destination"])
def test_rollback_to_reused_prefix_rechecks_builder_and_destination(installed, status):
    root, run = installed
    b = "b"*64
    first = run("1"*64, COMMIT)
    second = run("2"*64, b, first, reuse=COMMIT)
    run("3"*64, b, second, version="2")
    before = desktop._read_generations(root)
    value = decision(2, approved={b: REF}, retired={COMMIT: REF})
    if status == "retired-builder":
        run("2"*64, b, first, reuse=COMMIT, rollback=True, policy_value=value)
        assert desktop._read_generations(root)["previous"] == before["active"]
    else:
        if status == "revoked-builder":
            value = decision(2, approved={b: REF}, revoked=[COMMIT])
        else:
            value = decision(2, retired={b: REF})
        with pytest.raises(policy.Refusal):
            run("2"*64, b, first, reuse=COMMIT, rollback=True, policy_value=value)
        assert desktop._read_generations(root) == before


def test_native_gl_extensions_require_exact_policy(approve):
    gl = "org.freedesktop.Platform.GL.default=" + "d" * 64 + ";"
    approve(decision(), instance().replace("runtime-extensions=", "runtime-extensions=" + gl + gl))
    with pytest.raises(policy.Refusal):
        approve(decision(), instance().replace("runtime-extensions=", "runtime-extensions=" + gl.replace("d"*64,"local")))


def test_signed_legacy_adoption_rollback_and_revision_recovery(installed):
    from artifact.installed import _state
    root, run = installed
    old = run("1"*64, COMMIT)
    initial = _state(root, True, None)
    assert "appRevision" not in initial
    with pytest.raises(policy.Refusal):
        run("2"*64, COMMIT, revision=1)
    one = run("2"*64, COMMIT, old, revision=1)
    assert _state(root, True, None)["appRevision"] == 1
    run("1"*64, COMMIT, rollback=True)
    assert "appRevision" not in _state(root, True, None)
    assert run("1"*64, COMMIT) == old
    run("2"*64, COMMIT, old, revision=1)
    before = (root / "state.json").read_bytes()
    run("2"*64, COMMIT, old, revision=1)
    with pytest.raises(policy.Refusal):
        run("9"*64, COMMIT, old, revision=1)
    assert (root / "state.json").read_bytes() == before
    run("3"*64, COMMIT, old, one, revision=2, summary="New", status=1)
    interrupted = _state(root, True, None)
    assert interrupted["status"] == "recovery" and interrupted["appRevision"] == 1
    assert (root / "state.json").read_bytes() == before
    run("3"*64, COMMIT, old, one, revision=2, summary="New")
    assert _state(root, True, None)["appRevision"] == 2
    run("2"*64, COMMIT, old, revision=1, rollback=True)
    assert _state(root, True, None)["appRevision"] == 1


@pytest.mark.parametrize("reuse_first", [True, False])
def test_revision_and_compatible_runtime_reuse_in_both_orders(installed, reuse_first):
    from artifact.installed import _state
    root, run = installed
    first = run("1"*64, COMMIT, revision=1)
    runtime = "b"*64
    changes = dict(revision=2, summary="Revised")
    if reuse_first:
        middle = run("2"*64, runtime, first, reuse=COMMIT, revision=1)
        assert _state(root, True, None)["activeGeneration"] == "prefix"
        run("3"*64, runtime, middle, **changes)
    else:
        middle = run("2"*64, COMMIT, first, **changes)
        run("3"*64, runtime, first, middle, reuse=COMMIT, **changes)
    state = _state(root, True, None)
    assert state["appRevision"] == 2 and state["appCommit"] == "3"*64
    assert (state["constructionIdentity"] == state["deploymentIdentity"]) is reuse_first
    assert len(desktop._read_generations(root)["generations"]) == 2
    if reuse_first:
        run("2"*64, runtime, first, reuse=COMMIT, revision=1, rollback=True)
        assert _state(root, True, None)["appRevision"] == 1


def test_withdrawal_during_revision_trial_and_stale_policy_before_launch(installed):
    root, run = installed
    first = run("1"*64, COMMIT, revision=1)
    before = desktop._read_generations(root)
    runtime = "b"*64
    denied = decision(2, revoked=[COMMIT], approved={runtime: REF})

    def withdraw(prefix):
        with pytest.raises(policy.Refusal, match="withdrawn"):
            run("1"*64, COMMIT, revision=1, policy_value=denied)

    with patch.object(desktop, "_flush_tree", withdraw), pytest.raises(desktop.DesktopError, match="stale"):
        run("2"*64, COMMIT, first, revision=2, summary="Revised")
    for current in (denied, decision()):
        with patch.object(launch, "_delivery") as delivery, pytest.raises(desktop.DesktopError):
            run("2"*64, COMMIT, first, revision=2, summary="Revised", policy_value=current)
        delivery.assert_not_called()
        assert desktop._read_generations(root) == before
    migrated = run("3"*64, runtime, first, revision=1, policy_value=denied)
    run("4"*64, runtime, first, migrated, revision=2, summary="Revised", policy_value=denied)
    assert desktop._read_generations(root)["generations"][-1]["application"]["appRevision"] == 2


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_inspect_committed_first_launch_without_promoting_it(installed, capsys):
    root, run = installed
    first, second = "1" * 64, "2" * 64
    old = run(first, COMMIT, revision=1)
    path = root / "state.json"
    initial = path.read_bytes()
    assert json.loads(initial)["schemaVersion"] == "cage.desktop-state/v1"
    with (patch.object(desktop, "prepare_generation") as prepare,
          patch.object(first_launch, "recover_construction") as recover,
          patch.object(desktop, "_launch_locked") as start):
        run(first, COMMIT, revision=1, check=True)
        assert json.loads(capsys.readouterr().out)["action"] == "launch"
        run(second, COMMIT, old, revision=2, summary="Updated", check=True)
        assert json.loads(capsys.readouterr().out)["action"] == "update"
        with pytest.raises(desktop.DesktopError):
            run(second, COMMIT, revision=2, summary="Missing route", check=True)
        assert path.read_bytes() == initial
        for operation in (prepare, recover, start):
            operation.assert_not_called()
    run(first, COMMIT, revision=1)
    entry, = json.loads(path.read_bytes())["generations"]
    assert entry == dict(prefix="prefix", identity=json.loads(initial),
                         application=old[0]["application"], profile="portable/v1")


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("damage", ["origin", "commit", "digest", "marker", "missing", "modified",
                                    "setup", "origin.pending", "prefix.partial", "partial.json", "transaction.json"])
def test_incomplete_initial_generation_is_not_accepted(installed, damage):
    root, run = installed
    first = "1" * 64
    old = run(first, COMMIT)
    origin = root / "origin.json"
    exe = root / "prefix/pfx/drive_c/Program Files/Portable/app.exe"
    if damage == "origin":
        origin.unlink()
    elif damage in ("commit", "digest"):
        data = json.loads(origin.read_bytes())
        data["appCommit" if damage == "commit" else "constructionDigest"] = "e" * 64
        desktop._write_state_record(origin, data)
    elif damage == "marker":
        (root / "prefix/.cage-state.json").write_text("{}")
    elif damage == "missing":
        exe.unlink()
    elif damage == "modified":
        exe.write_bytes(b"changed")
    elif damage == "setup":
        (root / "prefix/version").unlink()
    else:
        (root / damage).write_text("{}")
    before = desktop.inventory_tree(root, state_snapshot=True)
    with pytest.raises((desktop.DesktopError, FileNotFoundError)):
        run(first, COMMIT, check=True)
    # Runtime migration also needs the committed bytes. A signed application
    # rebuild may replace them, but still requires intact setup and history.
    with pytest.raises((desktop.DesktopError, FileNotFoundError)):
        run("2" * 64, "b" * 64, old, check=True)
    if damage in ("missing", "modified"):
        run("2" * 64, COMMIT, old, version="2", check=True)
    else:
        with pytest.raises((desktop.DesktopError, FileNotFoundError)):
            run("2" * 64, COMMIT, old, version="2", check=True)
    assert desktop.inventory_tree(root, state_snapshot=True) == before


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_replacement_checker_shares_only_the_matching_lock(installed, capsys):
    root, run = installed
    tip = "1" * 64
    run(tip, COMMIT)
    with desktop.lifecycle_lock(root) as fd:
        with ((root / "state.json").open() as other,
              pytest.raises(desktop.DesktopError, match="does not match")):
            run(tip, COMMIT, check=True, lock_fd=other.fileno())
        with ((root / "launch.lock").open() as separate, pytest.raises(BlockingIOError)):
            run(tip, COMMIT, check=True, lock_fd=separate.fileno())
        run(tip, COMMIT, check=True, lock_fd=fd)
        assert json.loads(capsys.readouterr().out)["locked"]
        with pytest.raises(desktop.DesktopError, match="already running"):
            with desktop.lifecycle_lock(root):
                pytest.fail("inspection released the installer's lock")


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("launches", [1, 2, 4])
@pytest.mark.parametrize("damage", [None, "missing", "modified", "architecture", "setup"])
def test_preview_runtime_migration_checks_the_committed_executable(installed, launches, damage, monkeypatch):
    root, run = installed
    for _ in range(launches):
        old = run("1" * 64, COMMIT)
    prefix = root / "prefix"
    exe = prefix / "pfx/drive_c/Program Files/Portable/app.exe"
    (prefix / "save").write_bytes(b"retained")
    if damage == "missing":
        exe.unlink()
    elif damage == "modified":
        exe.write_bytes(b"changed")
    elif damage == "architecture":
        monkeypatch.setattr("compat.static_analysis.pe_file_machine", lambda path: 0x14c)
    elif damage == "setup":
        (prefix / "version").unlink()
    before = desktop.inventory_tree(root, state_snapshot=True)
    with patch.object(desktop, "prepare_generation") as prepare, patch.object(desktop, "_launch_locked") as start:
        if damage:
            with pytest.raises((desktop.DesktopError, FileNotFoundError)):
                run("2" * 64, "b" * 64, old, check=True)
        else:
            run("2" * 64, "b" * 64, old, check=True)
        prepare.assert_not_called()
        start.assert_not_called()
    assert desktop.inventory_tree(root, state_snapshot=True) == before


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_preview_after_reuse_update_and_rollback(installed):
    root, run = installed
    first = run("1" * 64, COMMIT)
    second = run("2" * 64, "b" * 64, first, reuse=COMMIT)

    def preview(*history, version="1"):
        record = desktop._read_generations(root, proton=True)
        exe = root / record["active"] / "pfx/drive_c/Program Files/Portable/app.exe"
        run("4" * 64, "c" * 64, *history, version=version, check=True)
        original = exe.read_bytes()
        exe.write_bytes(b"changed")
        with pytest.raises(desktop.DesktopError, match="changed executable"):
            run("4" * 64, "c" * 64, *history, version=version, check=True)
        if version == "1":
            # An application update can replace the previous executable.
            run("3" * 64, "b" * 64, second, version="2", check=True)
        exe.write_bytes(original)

    preview(second)
    third = run("3" * 64, "b" * 64, second, version="2")
    preview(second, third, version="2")
    run("2" * 64, "b" * 64, first, reuse=COMMIT, rollback=True)
    preview(second)


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("destination", ["retry", "replace", "withdrawn"])
def test_managed_trial_recovery(failed_trial, destination, capsys):
    root, run, first, _ = failed_trial
    trial = root / storage.read_json(root / "editor-trial.json")["candidate"]
    (trial / "save").write_bytes(b"keep")
    (trial / "pfx/drive_c/Program Files/Portable/app.exe").write_bytes(b"never trust")
    args = ("2" * 64, "b" * 64, first) if destination == "retry" else ("4" * 64, "d" * 64, first)
    value = decision(2, revoked=["b" * 64], approved={COMMIT: REF, "d" * 64: REF}) if destination == "withdrawn" else None
    with desktop.lifecycle_lock(root) as fd, patch.object(desktop, "_launch_locked") as start, \
            patch.object(first_launch, "prepared_seed") as prepare:
        for _ in range(2):  # staged and deployed checks share the installer's lock
            before = {name: (root / name).read_bytes() for name in ("state.json", "transaction.json", "editor-trial.json")}
            run(*args, policy_value=value, check=True, lock_fd=fd)
            assert json.loads(capsys.readouterr().out)["action"] == "update"
            assert all((root / name).read_bytes() == content for name, content in before.items())
        prepare.assert_not_called()
        start.assert_not_called()
    run(*args, policy_value=value)
    record = desktop._read_generations(root)
    assert record["previous"] == "prefix" and root / record["active"] != trial
    assert (trial / "save").read_bytes() == b"keep"


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("launches", [1, 2])
@pytest.mark.parametrize("replacement", [None, b"new executable"])
def test_application_rebuild_uses_clean_seed(installed, launches, replacement):
    root, run = installed
    for _ in range(launches):
        first = run("1" * 64, COMMIT)
    exe = "pfx/drive_c/Program Files/Portable/app.exe"
    (root / "prefix" / exe).write_bytes(b"changed")
    with pytest.raises(desktop.DesktopError, match="changed executable"):
        run("1" * 64, COMMIT, check=True)
    with pytest.raises(desktop.DesktopError, match="changed executable"):
        run("2" * 64, "b" * 64, first, reuse=COMMIT, check=True)
    for check in (True, False):
        run("2" * 64, COMMIT, first, version="2", check=check, replacement=replacement)
    record = desktop._read_generations(root)
    assert (root / record["active"] / exe).read_bytes() == (replacement or b"application")
    assert (root / "prefix" / exe).read_bytes() == b"changed"


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("name", ["transaction.json", "editor-trial.json"])
@pytest.mark.parametrize("check", [True, False])
@pytest.mark.parametrize("contents", ["", "{", "{}", None])
def test_orphaned_history_prevents_initialization(installed, name, check, contents):
    root, run = installed
    root.mkdir()
    path = root / name
    if contents is None:
        path.symlink_to("missing")
    else:
        path.write_text(contents)
    with pytest.raises(desktop.DesktopError, match="missing state ledger"):
        run("1" * 64, COMMIT, check=check)
    assert not any((root / p).exists() for p in ("prefix", "origin.pending", "state.json"))
    assert path.is_symlink() if contents is None else path.read_text() == contents


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_recovery_preview_requires_direct_approval(failed_trial):
    root, run, first, failed = failed_trial
    before = desktop.inventory_tree(root, state_snapshot=True)
    for history, reason in [((failed,), "approved recovery"), ((first, failed), "intermediate")]:
        with pytest.raises(policy.Refusal, match=reason):
            run("4" * 64, "d" * 64, *history, check=True)
    with pytest.raises(policy.Refusal, match="interrupted"):
        run("1" * 64, COMMIT, check=True)
    assert desktop.inventory_tree(root, state_snapshot=True) == before


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_repeated_recovery_rebuilds_from_committed_parent(failed_trial):
    root, run, first, _ = failed_trial
    state = (root / "state.json").read_bytes()
    saves = []
    for status in (1, 1, 0):
        trial = root / storage.read_json(root / "editor-trial.json")["candidate"]
        saves.append(trial / "save")
        saves[-1].write_bytes(b"retained")
        for check in (True, False):
            assert (root / "state.json").read_bytes() == state
            run("4" * 64, COMMIT, first, version="2", replacement=b"replacement",
                check=check, status=0 if check else status)
    record = desktop._read_generations(root)
    assert record["previous"] == "prefix" and len(record["generations"]) == 2
    assert len(set(saves)) == 3 and all(p.read_bytes() == b"retained" for p in saves)


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_recovery_preview_rechecks_withdrawal(failed_trial):
    root, run, first, _ = failed_trial
    args = ("4" * 64, "d" * 64, first)
    denied = decision(2, revoked=["d" * 64])
    state = desktop._read_generations(root)
    trial = storage.read_json(root / "editor-trial.json")

    def withdraw(prefix):
        with pytest.raises(policy.Refusal, match="withdrawn"):
            run(*args, check=True, policy_value=denied)

    with patch.object(launch.proton, "check_setup", withdraw), pytest.raises(desktop.DesktopError, match="stale"):
        run(*args, check=True)
    with pytest.raises(policy.Refusal, match="withdrawn"):
        run(*args, check=True, policy_value=denied)
    assert desktop._read_generations(root) == state
    assert storage.read_json(root / "editor-trial.json") == trial


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
def test_check_retained_generation_limit(failed_trial, monkeypatch):
    root, run, first, _ = failed_trial
    candidate = root / storage.read_json(root / "transaction.json")["candidate"]
    usage = storage.usage

    def charged(path, **options):
        if path == candidate:
            return dict(allocatedBytes=4 * 1024**3)
        return usage(path, **options)

    monkeypatch.setattr(storage, "usage", charged)
    before = desktop.inventory_tree(root, state_snapshot=True)
    with pytest.raises(desktop.DesktopError, match="Interrupted updates need review"):
        run("4" * 64, "d" * 64, first, check=True)
    assert desktop.inventory_tree(root, state_snapshot=True) == before


@pytest.mark.parametrize("installed", ["managed"], indirect=True)
@pytest.mark.parametrize("separate", [True, False])
def test_check_construction_space(installed, monkeypatch, capsys, separate):
    from types import SimpleNamespace

    root, run = installed
    scratch = root.parent / "scratch"
    scratch.mkdir()
    monkeypatch.setattr(first_launch, "SCRATCH", scratch / "work")
    if separate:
        stat = Path.stat
        monkeypatch.setattr(Path, "stat", lambda p, **kw:
                            SimpleNamespace(st_dev=-1) if p == scratch else stat(p, **kw))
    mib = 1024**2
    free = {root: 1408 * mib, scratch: 2688 * mib} if separate else {root: 3968 * mib}
    monkeypatch.setattr(first_launch.shutil, "disk_usage", lambda p: SimpleNamespace(free=free[p]))

    def check_space(action, *args):
        with patch.object(first_launch, "prepared_seed") as prepare, patch.object(desktop, "_launch_locked") as start:
            run(*args, check=True)
            assert json.loads(capsys.readouterr().out)["action"] == action
            before = desktop.inventory_tree(root, state_snapshot=True)
            for directory in free:
                free[directory] -= 1
                with pytest.raises(desktop.DesktopError, match="Insufficient space"):
                    run(*args, check=True)
                free[directory] += 1
            assert desktop.inventory_tree(root, state_snapshot=True) == before
            prepare.assert_not_called()
            start.assert_not_called()

    check_space("initialize", "1" * 64, COMMIT)
    first = run("1" * 64, COMMIT)
    args = ("2" * 64, "b" * 64, first)
    check_space("update", *args)
    free[root] = 0
    run("1" * 64, COMMIT, check=True)
    assert json.loads(capsys.readouterr().out)["action"] == "launch"
    run(*args, reuse=COMMIT, check=True)
    assert json.loads(capsys.readouterr().out)["action"] == "reuse"
    run("1" * 64, COMMIT)
