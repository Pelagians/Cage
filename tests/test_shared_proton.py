"""An unpublished provider fixture exercises the signed Flatpak path only."""
from contextlib import nullcontext
import hashlib
import subprocess
import sys

import pytest

from runtime import catalog, desktop_launch as desktop
from runtime.shared_flatpak import first_launch, proton
from tests.test_first_launch import APP, COMMIT, REF, allow, mounted, recipe


NATIVE = [name + "=" + c * 64 for name, c in zip(proton.PAYLOADS.values(), "de")] + ["org.freedesktop.Platform.GL.default=" + x * 64 for x in "12"]
APP_EXTENSIONS = ["org.freedesktop.Platform.Compat.i386=" + "5" * 64,
                  *["org.freedesktop.Platform.GL32.default=" + x * 64 for x in "34"]]


def proton_recipe(monkeypatch):
    raw, payload = recipe()
    data = catalog.load_catalog()
    rows = []
    for arch in ("x86_64", "aarch64"):
        row = dict(architecture=arch, provider="test-" + arch, version="1",
                   windowsArchitecture="x86_64", prefixArchitecture="win64")
        rows.append(row)
        target = dict(row, launcher="umu", graphics="x11", pins={}, branch="25.08")
        data["providers"][row["provider"]] = dict(
            architecture=arch, launcher="umu", versions={"1": {"ciBuild": False}}, localImage="",
            publishedImageName="", dockerfile="", buildArg="", sharedFlatpak=target)
    monkeypatch.setattr(catalog, "load_catalog", lambda: data)
    rows[0]["flatpakMultiarchFor"] = APP
    raw.update(schemaVersion="cage.app/v1", id=APP, runtime=dict(provider=rows[0]["provider"], version="1"),
               execution=dict(environment="local-desktop", targets=["flatpak"], runtimeTargets=rows),
               permissions=dict(requests=[dict(id="display", kind="display", backend="x11",
                                              required=True, reason="View windows")]))
    return raw, payload


@pytest.mark.parametrize("primary", ["x86_64", "aarch64"])
def test_one_proton_recipe_for_both_signed_targets(monkeypatch, primary):
    from artifact.revisions import identity

    raw, _ = proton_recipe(monkeypatch)
    raw["runtime"]["provider"] = "test-" + primary
    fingerprints = set()
    for arch in (primary, "aarch64" if primary == "x86_64" else "x86_64"):
        approval = APP if arch == "x86_64" else None
        envelope, manifest, plan, script = first_launch.compile_plan(
            raw, REF.replace("x86_64", arch), COMMIT, multiarch_for=approval)
        assert plan["target"]["launcher"] == "umu" and not script
        assert plan["target"]["architecture"] == arch and plan.get("multiarchFor") == approval
        fingerprints.add(identity(manifest)[1])
        signed = first_launch.canonical(envelope)
        info = mounted().replace("x86_64", arch)
        info += f"runtime-extensions={';'.join(reversed(NATIVE))}\n"
        if approval:
            info += f"app-extensions={';'.join(reversed(APP_EXTENSIONS))}\n[Context]\nfeatures=multiarch;\n"
        assert first_launch.verify_delivery(signed, info)[1] == plan
        # Graphics maintenance changes only the signed Policy, never this construction.
        updated = info.replace(NATIVE[0], NATIVE[0][:-1] + "0")
        assert first_launch.verify_delivery(signed, updated)[1] == plan
        raw["execution"]["runtimeTargets"].reverse()
    assert len(fingerprints) == 1


@pytest.mark.parametrize("fault", ["no-grant", "wrong-grant", "absent", "other-app", "arm-grant",
                                    "arm-request", "wrong-arch", "wine", "unknown", "other-format"])
def test_proton_multiarch_is_target_specific(monkeypatch, fault):
    raw, _ = proton_recipe(monkeypatch)
    amd, arm = raw["execution"]["runtimeTargets"]
    if fault == "absent":
        del amd["flatpakMultiarchFor"]
    elif fault == "other-app":
        amd["flatpakMultiarchFor"] += "Other"
    elif fault == "arm-request":
        arm["flatpakMultiarchFor"] = APP
    elif fault == "wrong-arch":
        arm["provider"] = amd["provider"]
    elif fault in ("wine", "unknown"):
        amd.update(provider=fault, version="11.0")
        raw["runtime"].update(provider=fault, version="11.0")
    elif fault == "other-format":
        raw["execution"]["targets"].append("oci")
    ref = REF.replace("x86_64", "aarch64") if fault.startswith("arm") else REF
    grant = {"no-grant": None, "wrong-grant": APP + "Other", "arm-request": None}.get(fault, APP)
    with pytest.raises(desktop.DesktopError):
        first_launch.compile_plan(raw, ref, COMMIT, multiarch_for=grant)


def test_proton_requires_shared_flatpak_without_shared_documents(monkeypatch):
    from artifact.desktop import validate_desktop_recipe
    from core.capabilities import CapabilityError, require_standard_execution
    from runtime.shared_flatpak import authorization

    raw, _ = proton_recipe(monkeypatch)
    for arch in ("x86_64", "aarch64"):
        _, manifest, plan, _ = first_launch.compile_plan(
            raw, REF.replace("x86_64", arch), COMMIT, multiarch_for=APP if arch == "x86_64" else None)
        with pytest.raises(desktop.DesktopError):
            validate_desktop_recipe(manifest)
        with pytest.raises(CapabilityError):
            require_standard_execution(manifest.permissions, manifest)
        with pytest.raises(ValueError):
            manifest.require_container_build()
        updates = dict(profile="portable/v1", settings=[], documents=["drive_c/users/*/Documents"])
        contract = first_launch.launch_plan(manifest.to_dict(), plan, updates)
        with pytest.raises(desktop.DesktopError, match="Documents"):
            authorization.compile_routes(contract, [([], [])])


def test_global_request_stays_global(monkeypatch):
    raw, _ = proton_recipe(monkeypatch)
    del raw["execution"]["runtimeTargets"][0]["flatpakMultiarchFor"]
    raw["permissions"]["requests"].append(dict(id="compat", kind="multiarch", required=True,
                                               reason="Run compatibility tools"))
    first_launch.compile_plan(raw, REF, COMMIT, multiarch_for=APP)
    for grant in (None, APP):
        with pytest.raises(desktop.DesktopError, match="multiarch"):
            first_launch.compile_plan(raw, REF.replace("x86_64", "aarch64"), COMMIT, multiarch_for=grant)


@pytest.mark.parametrize("proton", [False, True])
def test_only_the_selected_drive_layout_is_valid(tmp_path, proton):
    drive, other = ("pfx/drive_c", "drive_c") if proton else ("drive_c", "pfx/drive_c")
    root, seed = tmp_path / "state", tmp_path / "seed"
    (seed / drive).mkdir(parents=True)
    identity = {"seedDigest": "a" * 64}
    inventory = desktop.inventory_tree(seed)
    plan = {"target": {"launcher": "umu" if proton else "wine"}}
    prefix = desktop.initialize_state(seed, inventory, root, identity, proton=proton)
    if proton:
        with pytest.raises(desktop.DesktopError):
            desktop.initialize_state(seed, inventory, root, identity, proton=True)
        assert not (root / "state.json").exists()
        desktop._write_state_record(root / "state.json", identity)
    record = desktop._read_generations(root)
    (prefix / other).parent.mkdir(exist_ok=True)
    (prefix / drive).rename(prefix / other)
    with pytest.raises(desktop.DesktopError, match="incomplete"):
        desktop.initialize_state(seed, inventory, root, identity, proton=proton)
    with pytest.raises(desktop.DesktopError, match="incomplete"):
        desktop.prepare_generation(seed, inventory, root, identity, plan, "launch")
    with pytest.raises(desktop.DesktopError, match="changed during launch"):
        desktop.commit_generation(root, record, proton=proton)


def test_proton_generation_and_live_view(tmp_path):
    root = tmp_path / "app"
    generation = root / "prefix"
    pfx = generation / "pfx"
    generation.mkdir(parents=True)
    pfx.symlink_to(".")
    env = dict(WINEDLLOVERRIDES="old", UMU_NO_RUNTIME="1", PROTONPATH="/other")
    with pytest.raises(desktop.DesktopError):
        proton.command(root, generation, env)
    pfx.unlink()
    (pfx / "drive_c").mkdir(parents=True)
    assert proton.command(root, generation, env)[-1] == "/usr/cage/tools/pv/bin/umu-run"
    assert env["WINEPREFIX"] == str(generation) and env["PROTONPATH"] == "/usr/cage/ge"
    assert env["PRESSURE_VESSEL_PREFIX"] == "/usr/cage/tools/pv"
    assert "WINEDLLOVERRIDES" not in env and "UMU_NO_RUNTIME" not in env
    with pytest.raises(desktop.DesktopError, match="setup"):
        proton.check_setup(generation)
    view = root / "pv/tmp-private/usr/.ref"
    view.parent.mkdir(parents=True)
    view.touch()
    with view.open() as stream:
        import fcntl
        fcntl.lockf(stream, fcntl.LOCK_SH)
        check = subprocess.run([sys.executable, "-c",
            "from runtime.shared_flatpak.proton import quiescent; import pathlib,sys; quiescent(pathlib.Path(sys.argv[1]))",
            str(root)], capture_output=True, text=True)
        assert check.returncode and "still using" in check.stderr
    proton.quiescent(root)


def test_proton_refuses_missing_or_changed_tool(tmp_path):
    manifest = tmp_path / "toolmanifest.vdf"
    target = dict(pins={manifest.name: hashlib.sha256(b"approved").hexdigest()})
    with pytest.raises(desktop.DesktopError):
        proton.verify(tmp_path, target)
    manifest.write_bytes(b"wrong")
    with pytest.raises(desktop.DesktopError):
        proton.verify(tmp_path, target)
    manifest.write_bytes(b"approved")
    proton.verify(tmp_path, target)


def test_unfinished_proton_setup_cannot_promote_a_seed(tmp_path, monkeypatch):
    seed = tmp_path / "seed"
    (seed / "pfx/drive_c").mkdir(parents=True)
    root = tmp_path / "state"
    root.mkdir()
    launch = dict(target=dict(launcher="umu", version="1"), state=dict(managerVersion=1),
                  constructionDigest="a" * 64)
    monkeypatch.setattr(first_launch, "prepared_seed",
                        lambda *a, **kw: nullcontext((seed, desktop.inventory_tree(seed))))
    receipt = first_launch.construct(None, None, None, None, root, launch, 1,
                                    check=allow, app_commit=COMMIT)
    # Proton already wrote to the prefix when its launcher was interrupted.
    (root / "prefix/tracked_files").touch()
    assert first_launch.recover_construction(root, launch, None, app_commit=COMMIT) == receipt
    assert not (root / "state.json").exists() and not (root / "origin.json").exists()
    (root / "prefix").rename(root / "original")
    (root / "prefix").mkdir()
    with pytest.raises(desktop.DesktopError, match="partial"):
        first_launch.recover_construction(root, launch, None, app_commit=COMMIT)


@pytest.mark.parametrize("registry", [False, True])
def test_proton_inventory_precedes_application_dispatch(tmp_path, monkeypatch, registry):
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch

    raw, _ = proton_recipe(monkeypatch)
    if registry:
        raw["modules"].insert(1, dict(type="registry", changes=[
            dict(key=r"HKCU\Software\Demo", action="set", name="Mode", value="Portable")]))
    _, manifest, plan, script = first_launch.compile_plan(raw, REF, COMMIT, multiarch_for=APP)
    assert bool(script) == registry
    media = tmp_path / "inputs/sources/local/media"
    media.mkdir(parents=True)
    (media / "app.exe").write_bytes(b"application")
    monkeypatch.setattr(first_launch, "stage", lambda *args: tmp_path / "inputs")
    monkeypatch.setattr(first_launch, "SCRATCH", tmp_path / "work")
    monkeypatch.setattr(first_launch, "admit_construction", lambda *a, **kw: None)
    monkeypatch.setattr("compat.static_analysis.pe_file_machine", lambda path: 0x8664)

    def initialize(argv, *, env, **kwargs):
        seed = Path(env["WINEPREFIX"])
        assert not (seed / "pfx/drive_c/Program Files").exists()
        windows = seed / "pfx/drive_c/windows"
        if argv[-2:] != ["getcompatpath", "/"]:
            assert registry and argv[-3:] == [str(windows / "regedit.exe"), "/S", r"C:\cage-setup.reg"]
            assert (windows.parent / "cage-setup.reg").read_text("utf-16") == script
            assert '"Mode"="Portable"' in script
            return nullcontext(SimpleNamespace(wait=lambda: import_status))
        windows.mkdir()
        (windows / "regedit.exe").write_bytes(b"tool")
        (windows / "runner.dll").write_bytes(b"runtime")
        (windows / "link.dll").symlink_to("/run/parent/usr/cage/ge/link.dll")
        for name in ("version", "pfx/system.reg", "pfx/user.reg", "pfx/userdef.reg", "tracked_files"):
            (seed / name).write_bytes(b"WINE REGISTRY Version 2\n#arch=win64\n")
        return nullcontext(SimpleNamespace(wait=lambda: 0))

    root = tmp_path / "state"
    with desktop.lifecycle_lock(root) as fd, patch("subprocess.Popen") as start:
        start.return_value.__enter__.return_value.wait.return_value = 1
        with pytest.raises(desktop.DesktopError, match="setup"), first_launch.prepared_seed(
                None, manifest, plan, "", fd, owner=root, check=allow):
            pytest.fail("failed prefix accepted")
        assert not (root / "state.json").exists()
        start.side_effect = initialize
        if registry:
            import_status = 1
            with pytest.raises(desktop.DesktopError, match="regedit"), first_launch.prepared_seed(
                    None, manifest, plan, script, fd, owner=root, check=allow):
                pytest.fail("failed registry import accepted")
        import_status = 0
        with first_launch.prepared_seed(None, manifest, plan, script, fd, owner=root, check=allow) as (seed, inventory):
            assert not (seed / "pfx/drive_c/cage-setup.reg").exists()
            assert (seed / "pfx/drive_c/Program Files/Portable/app.exe").read_bytes() == b"application"
            assert any(item["path"] == "pfx/drive_c/windows/runner.dll" for item in inventory)
            desktop.verify_inventory(seed, inventory, state_snapshot=True)
            (seed / "pfx/drive_c/windows/runner.dll").write_bytes(b"modified")
            with pytest.raises(desktop.DesktopError, match="inventory"):
                desktop.verify_inventory(seed, inventory, state_snapshot=True)


def test_portable_extent_sharing_uses_only_the_fresh_payload(tmp_path):
    import errno
    from unittest.mock import patch

    old, new = tmp_path / "active", tmp_path / "seed"
    target = "C:/Program Files/Example"
    folder = "pfx/drive_c/Program Files/Example"
    for root in old, new:
        app = root / folder
        (app / "assets").mkdir(parents=True)
        (app / "assets/data.bin").write_bytes(b"data")
        (app / "app.exe").write_bytes(b"game")
        (app.parent / "other").write_bytes(b"other")
        (root / "pfx/user.reg").write_bytes(b"unique")
    (old / folder / "app.exe").write_bytes(b"edit")
    inventory = desktop.inventory_tree(new)

    def share():
        first_launch.share_portable_files(old, new, target, inventory)

    with patch("fcntl.ioctl", side_effect=OSError(errno.EOPNOTSUPP, "unsupported")) as ioctl:
        share()
        ioctl.assert_called_once()
    with patch("fcntl.ioctl") as ioctl:
        share()
        assert ioctl.call_count == 2  # Only the kernel may decide whether the bytes match.
    share()
    assert desktop.inventory_tree(new) == inventory
    (new / folder / "assets/data.bin").write_bytes(b"test")
    assert (old / folder / "assets/data.bin").read_bytes() == b"data"
    assert (old / folder / "app.exe").read_bytes() == b"edit"
    (old / folder / "assets").rename(old / "outside")
    (old / folder / "assets").symlink_to(old / "outside")
    (new / "alias").hardlink_to(new / folder / "app.exe")
    with patch("fcntl.ioctl") as ioctl:
        share()
        ioctl.assert_not_called()


def test_pe32_proton_checks_real_extracted_modules(tmp_path, monkeypatch):
    from tests.test_static_analysis import pe

    raw, _ = proton_recipe(monkeypatch)
    raw["execution"]["runtimeTargets"][0]["windowsArchitecture"] = "i386"
    envelope = first_launch.compile_plan(raw, REF, COMMIT, multiarch_for=APP)[0]
    info = mounted() + f"runtime-extensions={';'.join(NATIVE)}\n"
    info += f"app-extensions={';'.join(APP_EXTENSIONS)}\n[Context]\nfeatures=multiarch;\n"
    cage = tmp_path / "cage"
    cage.mkdir()
    (cage / "ge").symlink_to("../share/cage/ge/extra/ge")
    monkeypatch.setattr(first_launch, "RUNTIME", cage)
    monkeypatch.setattr(first_launch, "_signed_bytes", lambda _: first_launch.canonical(envelope))
    dll = tmp_path / "share/cage/ge/extra/ge/files/lib/wine/i386-windows/ntdll.dll"
    dll.parent.mkdir(parents=True)
    dll.write_bytes(pe(dll=True))
    with pytest.raises(desktop.DesktopError, match="i386"):
        first_launch.authenticate(info)
    dll.write_bytes(pe(0x14C, dll=True))
    assert first_launch.authenticate(info)[1]["target"]["windowsArchitecture"] == "i386"
    dll.rename(dll.with_name("elsewhere"))
    dll.symlink_to("elsewhere")
    with pytest.raises(desktop.DesktopError, match="linked"):
        first_launch.authenticate(info)
