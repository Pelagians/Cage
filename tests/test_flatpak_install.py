"""Managed operations are explicit. Discovery must never execute the sandbox."""
from hashlib import sha256
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from artifact import flatpak_install as install, shared_runtime
from runtime import desktop_launch as desktop
from runtime.capability_guard import parse_policy
from runtime.shared_flatpak import first_launch, launch, policy, proton
from tests.test_first_launch import APP, COMMIT, REF, recipe
from tests.test_shared_policy import decision, instance


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_required_refs_come_from_the_selected_app_and_runtime(tmp_path, arch):
    from tests.test_shared_proton import APP_EXTENSIONS, NATIVE

    runtime = REF.replace("x86_64", arch)
    app = parse_policy(f"[Application]\nruntime={runtime}\n[X-Cage]\nruntime-commit={COMMIT}\n")
    target = dict(architecture=arch, branch="25.08", runtimeExtensions=NATIVE[-1:])
    compat = "Extension " + policy.I386[0][:-1]
    if arch == "x86_64":
        app["Context"] = dict(features="multiarch;")
        target["extensions"] = APP_EXTENSIONS[:2]
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib/i386-linux-gnu").symlink_to("../../app/lib/i386-linux-gnu")
    parent = parse_policy(f"[Runtime]\nruntime={runtime}\n" + shared_runtime._graphics(tmp_path, target, True))
    for name in proton.PAYLOADS.values():
        parent["Extension " + name] = dict(version=COMMIT)
    for name in (policy.TOOLS, policy.EXTENSION):
        parent["Extension " + name] = dict(version="1")
    gl = parent["Extension org.freedesktop.Platform.GL"]
    assert install._runtime(app, arch) == ("runtime/" + runtime, COMMIT)
    refs = install._extensions(app, parent, arch)
    assert len(set(refs)) == len(refs) == (7 if arch == "x86_64" else 5)
    for entry in target["runtimeExtensions"] + target.get("extensions", []):
        name, branch = entry.split("=")
        assert f"runtime/{name}/{arch}/{branch}" in refs
    app[compat] = dict(version="25.08")
    with pytest.raises(install.InstallError, match="runtime-owned"):
        install._runtime(app, arch)
    del app[compat]
    gl["versions"] = "25.08;1.4"
    with pytest.raises(install.InstallError):
        install._extensions(app, parent, arch)
    del parent["Extension " + policy.TOOLS]
    with pytest.raises(install.InstallError, match="declaration"):
        install._extensions(app, parent, arch)
    app["Context"] = dict(features="" if arch == "x86_64" else "multiarch;")
    with pytest.raises(install.InstallError, match="multiarch"):
        install._runtime(app, arch)
    with pytest.raises(install.InstallError, match="architecture"):
        install._runtime(app, "other")
    del app["X-Cage"]
    with pytest.raises(install.InstallError, match="update"):
        install._runtime(app, arch)


def test_check_only_authenticates_without_setup_or_dispatch(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(first_launch, "DELIVERY", tmp_path / "plan.json")
    (tmp_path / "reviewer.gpg").write_bytes(b"fixture")
    monkeypatch.setattr(first_launch, "EXTRA", tmp_path / "extra")
    first_launch.EXTRA.mkdir()
    payload = first_launch.EXTRA / "input.zip"
    payload.write_bytes(b"disk")
    manifest = first_launch.compile_plan(recipe()[0], REF, COMMIT)[1]
    plan = dict(target=dict(launcher="umu", commit=COMMIT),
                downloads=[dict(name=payload.name, sha256=sha256(b"disk").hexdigest(), size=4)])

    def delivery(info, *, approved):
        assert approved == decision()["approved"]
        return manifest, plan, "", None, {}, [{"ancestors": []}]

    monkeypatch.setattr(launch, "_delivery", delivery)
    monkeypatch.setattr(policy, "require_tools", lambda *a: "tools")
    monkeypatch.setattr(proton, "verify_installed", lambda *a: None)
    monkeypatch.setattr(first_launch, "RUNTIME", tmp_path / "cage")
    for name in (proton.PV + "/bin", "share/cage/ge", "share/cage/depot"):
        folder = tmp_path / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / ".ref").touch()
    original = Path.read_text
    with (patch.object(Path, "read_text", lambda p, **kw: instance() if str(p) == "/.flatpak-info" else original(p, **kw)),
          patch.object(first_launch, "_signed_bytes", return_value=first_launch.canonical(decision())),
          patch.object(launch.activation, "forward") as forward,
          patch.object(first_launch, "recover_construction") as recover,
          patch.object(first_launch, "construct") as build, patch("subprocess.Popen") as windows):
        assert launch.inside([], check_only=True) == 0
        assert json.loads(capsys.readouterr().out)["action"] == "initialize"
        root = tmp_path / APP
        assert {p.name for p in root.iterdir()} == {"runtime-policy.json", "launch.lock"}
        with desktop.lifecycle_lock(root), pytest.raises(desktop.DesktopError, match="already running"):
            launch.inside([], check_only=True)
        payload.write_bytes(b"junk")
        with pytest.raises(desktop.DesktopError, match="incorrect installer"):
            launch.inside([], check_only=True)
        (root / "work.json").touch()
        with pytest.raises(policy.Refusal, match="interrupted"):
            launch.inside([], check_only=True)
        for operation in (recover, forward, build, windows):
            operation.assert_not_called()


@pytest.mark.parametrize("pattern,masked", [
    ("org.example.Part", True), ("runtime/org.example.P*//one", True),
    ("org.example.Part/*/other", False), ("app/org.example.Part", False),
    ("runtime/org.example.Part/aarch64/", False), ("org.example.Part/x86_64", True),
])
def test_masks_before_explicit_install(pattern, masked):
    assert install._masked("runtime/org.example.Part/x86_64/one", [pattern]) is masked


def test_check_matches_each_mounted_commit_to_user_deployments(monkeypatch):
    from types import SimpleNamespace

    def deployed(name, pin):
        return SimpleNamespace(get_name=lambda: name, get_origin=lambda: "approved", get_commit=lambda: pin)

    current = {"app": deployed(APP, "a"), "runtime": deployed("Runtime", "r"),
               "one": deployed("Graphics", "1"), "two": deployed("Graphics", "2")}
    commits = {"app-commit": "a", "runtime-commit": "r", "runtime-extensions": "Graphics=2;Graphics=1;",
               "app-extensions": ""}
    calls = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        receipt = dict(application=APP, construction="original", commits=commits, action="launch", policy=1, locked=False)
        return SimpleNamespace(returncode=0, stdout=json.dumps(receipt))

    monkeypatch.setattr(install.subprocess, "run", run)
    assert install._inspect("app", "runtime", "original", ["one", "two"], current)["commits"] == commits
    assert calls == [["flatpak", "run", "--user", "--command=/app/bin/cage-check", "app"]]
    with pytest.raises(install.InstallError, match="changed"):
        install._inspect("app", "runtime", "r", ["one", "two"], current)
    commits["app-extensions"] = "Extra=1;"
    with pytest.raises(install.InstallError, match="Mounted"):
        install._inspect("app", "runtime", "original", ["one", "two"], current)
    commits["app-extensions"] = ""
    commits["runtime-extensions"] = "Graphics=2;Graphics=2;"
    with pytest.raises(install.InstallError, match="Mounted"):
        install._inspect("app", "runtime", "original", ["one", "two"], current)
    commits["app-commit"] = "new"
    with pytest.raises(install.InstallError, match="changed"):
        install._inspect("app", "runtime", "original", ["one", "two"], current)


@pytest.mark.parametrize("fault", ["absent", "skipped", "partial", "wrong-commit", "wrong-origin", "unsupported", "inactive"])
def test_ready_plan_and_active_deployment_are_independent(monkeypatch, fault):
    from unittest.mock import Mock

    ref = "runtime/org.example.Part/x86_64/one"
    monkeypatch.setattr(install.subprocess, "check_output", lambda *a, **kw: "")
    store = Mock()
    store.list_installed_refs.return_value = []
    store.get_remote_by_name.return_value.get_disabled.return_value = False
    F = Mock()
    tx = F.Transaction.new_for_installation.return_value
    op = Mock()
    op.get_ref.return_value = ref
    op.get_metadata.return_value.to_data.return_value = ("[Runtime]\nruntime=Example/x86_64/one\n", 0)
    op.get_is_skipped.return_value = fault == "skipped"
    op.get_subpaths.return_value = ["/bin"] if fault == "partial" else []
    op.get_commit.return_value = "b" if fault == "wrong-commit" else "a"
    op.get_remote.return_value = "other" if fault == "wrong-origin" else "origin"
    tx.get_operations.return_value = [] if fault == "absent" else [op]
    signals = {}
    tx.connect.side_effect = signals.__setitem__

    def run(cancellable):
        accepted = signals["ready"](tx)
        assert accepted == (fault == "inactive")
        if not accepted:
            raise RuntimeError("aborted")

    tx.run.side_effect = run
    with pytest.raises(install.InstallError) as exc:
        parent = parse_policy("[Application]\nruntime=Example/x86_64/one\n") if fault == "unsupported" else None
        install._deploy(F, store, {ref: ("origin", "a")}, parent_for=parent)
    if fault == "unsupported":
        assert "extension declaration" in str(exc.value)
    assert str(exc.value).startswith("Missing") == (fault == "inactive")


def test_check_diagnostic_never_opens_dialog_or_falls_back(monkeypatch):
    monkeypatch.setattr(launch.sys, "argv", ["cage-check", "--cage-rollback", "ignored"])
    with (patch.object(launch, "inside", side_effect=desktop.DesktopError("retained")) as inside,
          patch.object(launch.activation, "diagnostic") as report,
          patch.object(launch.activation, "dialog") as dialog):
        assert launch.main(check_only=True) == 1
        inside.assert_called_once_with([], check_only=True, lock_fd=None)
        report.assert_called_once_with("retained")
        dialog.assert_not_called()
        assert launch.main() == 1
        dialog.assert_called_once()


def test_activation_guard_tracks_absent_app_and_actual_deployment():
    from unittest.mock import Mock

    store, installed = Mock(), Mock()
    store.list_installed_refs.return_value = [installed]
    store.get_remote_by_name.return_value.get_disabled.return_value = False
    installed.format_ref.return_value = "runtime"
    installed.get_subpaths.return_value = []
    installed.get_origin.return_value = "signed"
    installed.get_commit.return_value = "replacement"
    snapshot = {"runtime": ("signed", "replacement"), "app": ("apps", None)}
    assert install._unchanged(store, snapshot)["runtime"] == installed
    installed.get_commit.return_value = "another"
    with pytest.raises(install.InstallError, match="Different"):
        install._unchanged(store, snapshot)
    installed.get_commit.return_value = "replacement"
    app = Mock()
    app.format_ref.return_value = "app"
    store.list_installed_refs.return_value.append(app)
    with pytest.raises(install.InstallError, match="competing"):
        install._unchanged(store, snapshot)


def test_preview_pins_the_candidate_and_keeps_the_live_user_store(monkeypatch):
    from unittest.mock import Mock

    ref = "app/Example/x86_64/stable"
    candidate, parent = Mock(), Mock()
    candidate.get_name.return_value = APP
    candidate.get_commit.return_value = "new"
    parent.get_commit.return_value = "live"
    commits = {"app-commit": "new", "runtime-commit": "live", "runtime-extensions": "", "app-extensions": ""}
    run = Mock()
    run.return_value.returncode = 0
    monkeypatch.setenv("FLATPAK_USER_DIR", "/user")
    monkeypatch.setenv("FLATPAK_SYSTEM_DIR", "/ordinary")
    monkeypatch.setattr(install.subprocess, "run", run)
    current = {ref: candidate, "runtime": parent}
    receipt = dict(application=APP, commits=commits, action="launch", policy=1, locked=False)
    run.return_value.stdout = json.dumps(receipt)
    with pytest.raises(install.InstallError, match="changed"):
        install._inspect(ref, "runtime", "live", [], current)
    run.return_value.stdout = json.dumps(dict(receipt, construction="old"))
    install._inspect(ref, "runtime", "old", [], current, preview="/private")
    assert run.call_args.args[0] == [
        "flatpak", "run", "--system", "--commit=new", "--command=/app/bin/cage-check", ref]
    env = run.call_args.kwargs["env"]
    assert env["FLATPAK_USER_DIR"] == "/user"
    assert env["FLATPAK_SYSTEM_DIR"] == "/private"
    assert install.os.environ["FLATPAK_SYSTEM_DIR"] == "/ordinary"
    with pytest.raises(install.InstallError, match="lock"):
        install._inspect(ref, "runtime", "old", [], current, preview="/private", lock=7)
    assert run.call_args.kwargs["stdin"] == 7
    assert run.call_args.args[0][-1] == "--locked"
    run.return_value.stdout = json.dumps(dict(receipt, construction="old", locked=True))
    install._inspect(ref, "runtime", "old", [], current, lock=7)
    commits["app-commit"] = "previous"
    run.return_value.stdout = json.dumps(dict(receipt, construction="old"))
    with pytest.raises(install.InstallError, match="changed"):
        install._inspect(ref, "runtime", "old", [], current, preview="/private")


def test_pulled_replacement_still_needs_the_original_selector(monkeypatch):
    from unittest.mock import Mock

    ref = "app/Example/x86_64/stable"
    F, store, previous = Mock(), Mock(), Mock()
    tx = F.Transaction.new_for_installation.return_value
    store.list_installed_refs.return_value = [previous]
    store.get_remote_by_name.return_value.get_disabled.return_value = False
    previous.format_ref.return_value = ref
    previous.get_subpaths.return_value = []
    previous.get_origin.return_value = "apps"
    previous.get_commit.return_value = "old"
    previous.get_latest_commit.return_value = "new"
    guard = {ref: ("apps", "old")}
    request = {ref: ("apps", "new")}
    mask = Mock(return_value="")
    monkeypatch.setattr(install.subprocess, "check_output", mask)
    assert install._deploy(F, store, request, guard=guard, pull_only=True)[ref] is previous
    tx.set_no_deploy.assert_called_once_with(True)
    tx.run.assert_not_called()
    mask.return_value = "Example"
    with pytest.raises(install.InstallError, match="Masked"):
        install._deploy(F, store, request, guard=guard, pull_only=True)
    mask.return_value = ""
    previous.get_commit.return_value = "new"
    with pytest.raises(install.InstallError, match="Different deployment"):
        install._deploy(F, store, request, guard=guard, local_only=True)
    tx.set_no_pull.assert_called_with(True)
    tx.run.assert_not_called()

@pytest.mark.parametrize("fault", ["key-rotation", "late-rotation", "timeout", "wrong-tip", "disabled", "ok"])
def test_preview_keeps_the_lock_and_rechecks_trust(tmp_path, monkeypatch, fault):
    from contextlib import ExitStack
    from unittest.mock import Mock

    monkeypatch.setenv("HOME", str(tmp_path))
    store, item, previous, candidate = (Mock() for _ in range(4))
    repo = tmp_path / "user/repo"
    repo.mkdir(parents=True)
    store.get_path.return_value.get_path.return_value = str(repo.parent)
    store.get_remote_by_name.return_value.get_disabled.return_value = fault == "disabled"
    keyring = repo / "apps.trustedkeys.gpg"
    keyring.write_bytes(b"keys")
    ref = f"app/{APP}/x86_64/stable"
    item.format_ref.return_value = ref
    item.get_name.return_value = APP
    item.get_commit.return_value = "next"
    previous.get_origin.return_value = "apps"
    previous.get_latest_commit.return_value = "other" if fault == "wrong-tip" else "next"
    root = tmp_path / ".var/app" / APP / "data" / APP
    staged = []

    def stage(F, directory, source, origin, keys, requested, commit):
        assert (source, origin, keys, requested, commit) == (repo, "apps", b"keys", ref, "next")
        assert directory.parent.parent == tmp_path
        with desktop.lifecycle_lock(root):
            staged.append(directory)
        return candidate

    def inspect(*args, preview, lock):
        assert args[-1][ref] is candidate and Path(preview) == staged[0]
        assert install.os.path.samefile(lock, root / "launch.lock")
        with pytest.raises(desktop.DesktopError), desktop.lifecycle_lock(root):
            pytest.fail("checker ran without the lock")
        if fault == "key-rotation":
            keyring.write_bytes(b"other")
        if fault == "timeout":
            raise install.subprocess.TimeoutExpired("flatpak", 300)

    monkeypatch.setattr(install, "_import_preview", stage)
    monkeypatch.setattr(install, "_inspect", inspect)
    with ExitStack() as checks:
        if fault != "ok":
            expected = install.subprocess.TimeoutExpired if fault == "timeout" else install.InstallError
            checks.enter_context(pytest.raises(expected))
        with ExitStack() as stack:
            install._preview(None, store, item, "runtime", "pin", [], {ref: previous}, stack)
            assert fault != "key-rotation", "rotation should prevent deployment"
            with pytest.raises(desktop.DesktopError), desktop.lifecycle_lock(root):
                pytest.fail("lock released before the switch")
            if fault == "late-rotation":
                keyring.write_bytes(b"other")
    assert len(staged) == int(fault not in ("wrong-tip", "disabled"))
    assert not list(tmp_path.glob("cage-preview-*"))
    with desktop.lifecycle_lock(root):
        pass


def test_signed_local_preview_import(tmp_path, monkeypatch):
    """Use the stock importer with two real signed commits and a private keyring."""
    import os
    import subprocess
    import tempfile

    if os.environ.get("CAGE_NATIVE_COMPONENT_TESTS") != "1":
        pytest.skip("opt-in native Flatpak test")
    gi = pytest.importorskip("gi")
    gi.require_version("Flatpak", "1.0")
    from gi.repository import Flatpak, GLib

    for var in ("HOME", "FLATPAK_USER_DIR", "FLATPAK_SYSTEM_DIR", "FLATPAK_CONFIG_DIR"):
        path = tmp_path / var
        path.mkdir(mode=0o700)
        monkeypatch.setenv(var, str(path))

    def run(*args):
        return subprocess.check_output(args, timeout=60)

    key = "preview@example.invalid"
    other = "other@example.invalid"
    gpg = ("gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "")
    repo, build = tmp_path / "repo", tmp_path / "app"
    arch = Flatpak.get_default_arch()
    ref = f"app/{APP}/{arch}/stable"
    (build / "files/bin").mkdir(parents=True)
    (build / "metadata").write_text(
        f"[Application]\nname={APP}\nruntime=org.example.Platform/{arch}/1\ncommand=example\n")
    run("flatpak", "build-finish", build)
    commits = []
    with tempfile.TemporaryDirectory() as home:
        monkeypatch.setenv("GNUPGHOME", home)
        for name in (key, other):
            run(*gpg, "--quick-gen-key", name, "rsa2048", "sign", "1d")
        keys, wrong = (run(*gpg, "--export", name) for name in (key, other))
        for content in ("first", "second"):
            (build / "files/bin/example").write_text(content)
            run("flatpak", "build-export", "--no-update-summary", "--gpg-sign=" + key, repo, build, "stable")
            commits.append((repo / "refs/heads" / ref).read_text().strip())
        run("gpgconf", "--kill", "gpg-agent")
    assert commits[0] != commits[1]
    chosen = install._import_preview(Flatpak, tmp_path / "preview", repo, "apps", keys, ref, commits[0])
    assert chosen.get_commit() == commits[0]
    assert (Path(chosen.get_deploy_dir()) / "files/bin/example").read_text() == "first"

    with pytest.raises(GLib.Error):
        install._import_preview(Flatpak, tmp_path / "denied", repo, "apps", wrong, ref, commits[0])


def test_preview_requires_ostree_only_for_replacement(monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "gi", None)
    with pytest.raises(install.InstallError, match="OSTree"):
        install._import_preview(None, None, None, "apps", b"keys", "app", "commit")


def test_installed_dependencies_require_a_signed_origin_without_a_transaction():
    from unittest.mock import Mock

    store, item, F = Mock(), Mock(), Mock()
    item.format_ref.return_value = "runtime/Example/x86_64/stable"
    item.get_subpaths.return_value = []
    item.get_origin.return_value = "runtime"
    item.get_commit.return_value = COMMIT
    store.list_installed_refs.return_value = [item]
    store.get_remote_by_name.return_value.get_gpg_verify.return_value = False
    with pytest.raises(install.InstallError, match="signature"):
        install._deploy(F, store, {item.format_ref(): ("runtime", None)})
    F.Transaction.new_for_installation.return_value.run.assert_not_called()


@pytest.mark.parametrize("operation", ["check", "repair", "install"])
@pytest.mark.parametrize("fault", ["unsigned", "disabled", "missing", "conflict", "partial", "changed", "ok"])
def test_managed_origin_checks_also_cover_existing_refs(monkeypatch, operation, fault):
    import sys
    from unittest.mock import Mock

    F, store, origin = Mock(), Mock(), Mock()
    F.get_default_arch.return_value = "x86_64"
    F.Installation.new_user.return_value = store
    gi = Mock()
    gi.repository.Flatpak = F
    gi.repository.GLib.Error = RuntimeError
    monkeypatch.setitem(sys.modules, "gi", gi)
    monkeypatch.setitem(sys.modules, "gi.repository", gi.repository)
    ref = f"app/{APP}/x86_64/stable"
    parent = "runtime/" + REF
    current = {}
    for key in (ref, parent, "graphics"):
        item = current[key] = Mock()
        item.get_origin.return_value = "apps" if key == ref else "runtimes"
        item.format_ref.return_value = key
        item.get_commit.return_value = COMMIT
        item.get_subpaths.return_value = []
        item.load_metadata.return_value.get_data.return_value = b""
    if fault == "conflict":
        item.get_origin.return_value = "elsewhere"
    if fault == "partial":
        item.get_subpaths.return_value = ["bin"]
    store.list_installed_refs.return_value = list(current.values())
    store.fetch_remote_ref_sync.return_value = current[ref]
    store.fetch_remote_metadata_sync.return_value.get_data.return_value = b""
    origin.get_gpg_verify.return_value = fault != "unsigned"
    origin.get_disabled.return_value = fault == "disabled"
    apps = Mock()
    apps.get_disabled.return_value = False
    store.get_remote_by_name.side_effect = lambda name, _: apps if name == "apps" else None if fault == "missing" else origin
    monkeypatch.setattr(install, "_runtime", lambda *a: (parent, COMMIT))
    monkeypatch.setattr(install, "_extensions", lambda *a: ["graphics"])

    def inspect(*args, **kwargs):
        if fault == "changed":
            origin.get_gpg_verify.return_value = False
        return dict(selected={r: (i.get_origin(), COMMIT) for r, i in current.items()})

    monkeypatch.setattr(install, "_inspect", inspect)
    args = operation, APP, "apps" if operation == "install" else None, None if operation == "check" else "runtimes"
    if fault == "ok":
        assert install.manage(*args)["selected"][parent] == ("runtimes", COMMIT)
    else:
        with pytest.raises(install.InstallError):
            install.manage(*args)
    F.Transaction.new_for_installation.return_value.run.assert_not_called()
    if operation != "install":
        store.fetch_remote_ref_sync.assert_not_called()
        store.fetch_remote_metadata_sync.assert_not_called()


@pytest.mark.parametrize("receipt", ["{", "null", "[]", "{}", '{"commits":null}', '{"commits":[]}',
                                     '{"commits":{"app-commit":false}}'])
def test_invalid_checker_receipt(monkeypatch, receipt, capsys):
    from types import SimpleNamespace
    from cage.cli import cmd_installation
    from unittest.mock import Mock

    run = Mock()
    run.return_value.returncode = 0
    run.return_value.stdout = receipt
    monkeypatch.setattr(install.subprocess, "run", run)
    monkeypatch.setattr(install, "manage", lambda *a: install._inspect("app", "runtime", COMMIT, [], {"app": Mock()}))
    assert cmd_installation(SimpleNamespace(operation="check", app_id=APP)) == 15
    assert "cage-check" in json.loads(capsys.readouterr().err)["error"]
