"""One tools grant binds the complete installed combination before dispatch."""
from pathlib import Path
from unittest.mock import patch

import pytest

from artifact.shared_flatpak import stage_tools
from runtime import desktop_launch as desktop
from runtime.shared_flatpak import first_launch, launch, policy
from tests.test_first_launch import APP, COMMIT, REF
from tests.test_shared_policy import decision, instance
from tests.test_shared_proton import APP_EXTENSIONS, NATIVE

TOOL = "9" * 64
TARGET = dict(runtime=REF, provider="test-x86_64", launcher="umu")


@pytest.fixture
def prefix(tmp_path, monkeypatch):
    runtime = tmp_path / "cage"
    (runtime / "tools").mkdir(parents=True)
    (runtime / "tools/pv").symlink_to("../../share/cage/depot/extra/pv")
    monkeypatch.setattr(first_launch, "RUNTIME", runtime)
    pv = tmp_path / "share/cage/depot/extra/pv"
    (pv / "bin").mkdir(parents=True)
    (pv / "stock-bin").mkdir()
    (pv / "stock-bin/client").write_bytes(b"client")
    (pv / "bin/client").symlink_to("../stock-bin/client")
    for name in policy.TOOL_PROGRAMS:
        p = pv / "bin" / name
        p.write_bytes(b"\x7fELF\x02\x01" + b"\0" * 12 + b"\x3e\x00")
        p.chmod(0o755)
    return pv


def test_data_only_policy_and_native_tools_have_distinct_contexts(prefix, tmp_path):
    source = prefix / "bin"
    (source / "client").unlink()
    stock = prefix / "stock-bin"
    (stock / "pv-verify").write_bytes(b"verified")
    digest = desktop.digest_json(desktop.inventory_tree(source))
    stock_digest = desktop.digest_json(desktop.inventory_tree(stock))

    def stage(name, ref=REF):
        return stage_tools(tmp_path / name, ref, source, inventory_digest=digest,
                           stock_bin=stock, stock_digest=stock_digest)

    output = stage("good")
    assert (output / "files/client").readlink() == Path("../stock-bin/client")
    assert (output / "files/pv-verify").readlink() == Path("../stock-bin/pv-verify")
    assert (output / "metadata").read_text() == (
        f"[Runtime]\nname={policy.TOOLS}\nruntime={REF}\n[ExtensionOf]\nref=runtime/{REF}\n")
    with pytest.raises(desktop.DesktopError, match="ELF"):
        stage("wrong", REF.replace("x86_64", "aarch64"))
    (stock / "client").write_bytes(b"changed")
    with pytest.raises(desktop.DesktopError, match="companion"):
        stage("stock")
    (source / "umu-run").write_bytes(b"changed")
    with pytest.raises(desktop.DesktopError, match="inventory"):
        stage("changed")


@pytest.mark.parametrize("damage", ["missing", "additional", "renamed", "wrong", "copy"])
def test_publisher_refuses_an_incomplete_assembly(prefix, damage):
    link = prefix / "bin/client"
    if damage == "additional":
        (prefix / "bin/other").symlink_to("../stock-bin/client")
    elif damage == "renamed":
        link.rename(prefix / "bin/other")
    else:
        link.unlink()
        if damage == "wrong":
            link.symlink_to("umu-run")
        elif damage == "copy":
            link.write_bytes(b"client")
    with pytest.raises(policy.Refusal):
        policy.tools_approval(TARGET["provider"], REF, COMMIT, TOOL, prefix, native=NATIVE, app=APP_EXTENSIONS)


@pytest.mark.parametrize("fault", ["missing", "duplicate", "local", "unknown", "wine", "soda", "provider",
                                    "architecture", "parent", "unapproved", "retired", "revoked", "variant",
                                    "alias", "wrapper", "mode", "link", "companion", "extra", "lock",
                                    "legacy", "driver"])
def test_unapproved_combinations_stop_before_forwarding(prefix, tmp_path, monkeypatch, fault):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(first_launch, "DELIVERY", tmp_path / "plan.json")
    (tmp_path / "reviewer.gpg").write_bytes(b"fixture")
    tag = policy.TOOLS + "=" + TOOL
    key, ref = policy.tools_approval(TARGET["provider"], REF, COMMIT, TOOL, prefix,
                                     native=NATIVE, app=APP_EXTENSIONS)
    allow = {COMMIT: REF, key: ref}
    denied, retired = [], {}
    target = TARGET.copy()
    if fault == "missing":
        tag = ""
    elif fault == "duplicate":
        tag += ";" + tag
    elif fault == "local":
        tag = policy.TOOLS + "=local"
    elif fault == "unknown":
        tag = "org.other.Tools=" + TOOL
    elif fault in ("wine", "soda"):
        target = dict(provider=fault)
    elif fault == "provider":
        target["provider"] += "-other"
    elif fault == "architecture":
        allow[key] = ref.replace("x86_64", "aarch64")
    elif fault == "parent":
        del allow[key]
        other, _ = policy.tools_approval(target["provider"], REF, "4" * 64, TOOL, prefix,
                                         native=NATIVE, app=APP_EXTENSIONS)
        allow[other] = ref
    elif fault == "unapproved":
        del allow[key]
        allow[TOOL] = ref
    elif fault == "retired":
        retired[key] = allow.pop(key)
    elif fault == "revoked":
        denied = [TOOL]
    elif fault == "variant":
        tag = tag.replace(TOOL, "7" * 64)
    elif fault == "legacy":
        del allow[key]
        legacy = ["cage.proton-tools/v1", target["provider"], REF, COMMIT, ref, TOOL,
                  desktop.digest_json(desktop.inventory_tree(prefix))]
        allow[desktop.digest_json(legacy)] = ref
    elif fault == "driver":
        tag += ";org.freedesktop.Platform.GL.other=" + "7" * 64
    elif fault == "alias":
        (first_launch.RUNTIME / "tools/pv").unlink()
    elif fault == "wrapper":
        (prefix / "bin/pressure-vessel-wrap").write_bytes(b"changed")
    elif fault == "mode":
        (prefix / "bin/umu-run").chmod(0o644)
    elif fault == "link":
        (prefix / "bin/client").unlink()
        (prefix / "bin/client").symlink_to("umu-run")
    elif fault == "companion":
        (prefix / "stock-bin/client").write_bytes(b"changed")
    elif fault == "extra":
        (prefix / "bin/unknown").touch()
    elif fault == "lock":
        (prefix / "bin/.ref").write_bytes(b"unexpected")
    mounted = instance().rstrip() + ";".join([*NATIVE, tag]) + "\n"
    mounted += f"app-extensions={';'.join(APP_EXTENSIONS)}\n"
    value = decision(approved=allow, retired=retired, revoked=denied)
    with (patch.object(Path, "read_text", return_value=mounted),
          patch.object(first_launch, "_signed_bytes", return_value=first_launch.canonical(value)),
          patch.object(launch, "_delivery", return_value=(None, dict(target=target), "", None, {}, [])),
          patch.object(desktop, "lifecycle_lock") as lock, patch.object(launch.activation, "forward") as forward,
          patch.object(launch.subprocess, "Popen") as start, pytest.raises(policy.Refusal)):
        launch.inside([])
    lock.assert_not_called()
    forward.assert_not_called()
    start.assert_not_called()
    assert not (tmp_path / APP / "prefix").exists()


def test_switch_within_one_policy_changes_session_identity(prefix):
    keys = dict(policy.tools_approval(TARGET["provider"], REF, COMMIT, tool, prefix, native=NATIVE, app=APP_EXTENSIONS)
                for tool in (TOOL, "6" * 64))
    older, ref = "b" * 64, REF + "-old"
    value = decision(approved={COMMIT: REF, older: ref, **keys})
    (prefix / "bin/.ref").touch()
    def selected(tool, commit=COMMIT, runtime=REF):
        mounted = {"runtime-commit": commit, "app-extensions": ";".join(APP_EXTENSIONS),
                   "runtime-extensions": ";".join([*NATIVE, policy.TOOLS + "=" + tool])}
        return policy.require_tools(value, mounted, dict(TARGET, runtime=runtime))

    assert selected(TOOL) != selected("6" * 64)
    # The same replacement needs an explicit grant for a retained parent.
    with pytest.raises(policy.Refusal):
        selected("6" * 64, older, ref)
    key, scope = policy.tools_approval(TARGET["provider"], ref, older, "6" * 64, prefix,
                                       native=NATIVE, app=APP_EXTENSIONS)
    value["approved"][key] = scope
    assert selected("6" * 64, older, ref) == key != selected("6" * 64)
    with pytest.raises(policy.Refusal):
        selected(TOOL, older, ref)
    withdrawn = decision(2, approved=value["approved"], revoked=[TOOL])
    policy.accept_runtime_policy(withdrawn, value)
    with pytest.raises(desktop.DesktopError, match="revocation"):
        policy.accept_runtime_policy(dict(value, sequence=3), withdrawn)


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_graphics_policy_only_approves_complete_combinations(prefix, arch):
    ref = REF.replace("x86_64", arch)
    target = dict(TARGET, runtime=ref, provider="test-" + arch)
    apps = APP_EXTENSIONS if arch == "x86_64" else []
    newer = [entry[:-1] + "0" for entry in NATIVE]
    changed = [entry[:-1] + "0" for entry in apps]

    def grant(native, app, tool=TOOL):
        return policy.tools_approval(target["provider"], ref, COMMIT, tool, prefix, native=native, app=app)

    old, scope = grant(NATIVE, apps)
    new, _ = grant(newer, changed)
    other = "6" * 64
    other_key, _ = grant(newer, changed, other)
    value = decision(approved={COMMIT: ref, old: scope, new: scope, other_key: scope})

    def select(native, app, tool=TOOL):
        mounted = {"runtime-commit": COMMIT, "app-extensions": ";".join(app),
                   "runtime-extensions": ";".join([policy.TOOLS + "=" + tool, *native])}
        return policy.require_tools(value, mounted, target)

    assert select(NATIVE, apps) == old
    # Two branches can supply the same extension ID at the same mount point.
    with pytest.raises(policy.Refusal):
        select([*NATIVE[:-2], NATIVE[-1], NATIVE[-2]], apps)
    if apps:
        with pytest.raises(policy.Refusal):
            select(NATIVE, [apps[0], apps[2], apps[1]])
    assert select(newer, changed) == new != old
    assert select(newer, changed, other) != new
    with pytest.raises(policy.Refusal):
        select(NATIVE, apps, other)
    for row in NATIVE + apps:
        for replacement in ("", row[:-1] + "0", row + ";" + row):
            with pytest.raises(policy.Refusal):
                select([m.replace(row, replacement) for m in NATIVE], [m.replace(row, replacement) for m in apps])
    for native, app in [([], apps), (NATIVE + newer, apps), (NATIVE, apps + APP_EXTENSIONS)]:
        with pytest.raises(policy.Refusal):
            select(native, app)
    if apps:
        for native, app in [(NATIVE, changed), (newer, apps), (newer, changed[1:]), (NATIVE, apps[:1])]:
            with pytest.raises(policy.Refusal):
                select(native, app)

    value["retired"][old] = value["approved"].pop(old)
    with pytest.raises(policy.Refusal):
        select(NATIVE, apps)
    assert select(newer, changed) == new
    value["approved"][old] = value["retired"].pop(old)
    assert select(NATIVE, apps) == old
    for entry in NATIVE + apps:
        value["revoked"] = [entry.split("=")[1]]
        with pytest.raises(policy.Refusal):
            select(NATIVE, apps)
        assert select(newer, changed) == new


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_single_release_owned_by_runtime(tmp_path, prefix, arch):
    from configparser import ConfigParser
    from artifact.shared_runtime import GL_MERGE_DIRS, _graphics

    target = dict(architecture=arch, runtimeExtensions=NATIVE[-1:])
    components = NATIVE[-1:]
    lib = tmp_path / "lib"
    lib.mkdir()
    if arch == "x86_64":
        target["extensions"] = APP_EXTENSIONS[:2]
        components += target["extensions"]
        (lib / "i386-linux-gnu").symlink_to("../../app/lib/i386-linux-gnu")
    metadata = ConfigParser()
    metadata.read_string(_graphics(tmp_path, target, True))
    assert len(metadata.sections()) == len(components)
    for component in components:
        name, version = component.split("=")
        section = metadata["Extension " + name.removesuffix(".default")]
        assert section["version"] == version and "versions" not in section
        if name.endswith(".default"):
            for field in ("enable-if", "download-if", "autoprune-unless"):
                assert section[field] == "active-gl-driver"
            assert section.getboolean("no-autodownload")
            assert section["merge-dirs"] == GL_MERGE_DIRS
        else:
            assert not section.getboolean("no-autodownload", fallback=False)
    if arch == "x86_64":
        assert (lib / "i386-linux-gnu").is_dir() and not (lib / "i386-linux-gnu").is_symlink()
    ref = REF.replace("x86_64", arch)
    native = components + NATIVE[:2]
    target = dict(TARGET, runtime=ref)
    key, scope = policy.tools_approval(target["provider"], ref, COMMIT, TOOL, prefix, native=native, app=[])
    value = decision(approved={COMMIT: ref, key: scope})

    def select(rows):
        return policy.require_tools(value, {"runtime-commit": COMMIT,
                                    "runtime-extensions": ";".join([*rows, policy.TOOLS + "=" + TOOL])}, target)

    assert select(native) == key
    for bad in (native[::-1], native[1:], native + APP_EXTENSIONS, [*native, native[0]]):
        with pytest.raises(policy.Refusal):
            select(bad)


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_graphics_update_is_an_exact_metadata_change(tmp_path, arch):
    from artifact.shared_runtime import _graphics, _runtime_header, verify_graphics_update

    ref = REF.replace("x86_64", arch)
    target = dict(architecture=arch, runtimeExtensions=NATIVE[-1:])
    gl = ("2" * 64, "6" * 64)
    gl32 = None
    if arch == "x86_64":
        target["extensions"] = APP_EXTENSIONS[:2]
        (tmp_path / "lib").mkdir()
        (tmp_path / "lib/i386-linux-gnu").symlink_to("/app/lib/i386-linux-gnu")
        gl32 = ("3" * 64, "7" * 64)
    before = (_runtime_header(ref) + _graphics(tmp_path, target, True)
              + "[Extension io.github.Pelagians.Cage.Proton]\nversion=" + "a" * 64 + "\n").encode()
    after = before.replace(gl[0].encode(), gl[1].encode())
    if gl32:
        after = after.replace(gl32[0].encode(), gl32[1].encode())

    def check(new, *, old=before, tree=b"d tree", abi=gl32, runtime=ref):
        with patch("artifact.shared_runtime.subprocess.check_output", side_effect=[b"d tree", old, tree, new]):
            verify_graphics_update("repo", runtime, COMMIT, TOOL, gl=gl, gl32=abi)

    check(after)
    for bad in (before, after + b"\n", after.replace(b"directory=", b"Directory="),
                after.replace(b"version=", b"versions=other\nversion=", 1),
                after.replace(b"version=", b"version=other\nversion=", 1),
                after.replace(b"a" * 64, b"b" * 64), after.replace(b"6" * 64, b"8" * 64)):
        with pytest.raises(desktop.DesktopError):
            check(bad)
    for args in (dict(tree=b"d changed"), dict(runtime=ref + "-other"), dict(abi=None if gl32 else gl)):
        with pytest.raises(desktop.DesktopError):
            check(after, **args)
    for extra in (b"versions=other\n", b"version=duplicate\n", b"[Runtime]\n"):
        with pytest.raises(desktop.DesktopError):
            check(after + extra, old=before + extra)
    if gl32:
        with pytest.raises(desktop.DesktopError):
            check(after.replace(b"5" * 64, b"8" * 64))
