"""Renderer policy and sandbox regressions. Physical graphics needs a separate run."""
import json
import os
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from artifact import capability_runtime as host, managed_launch, releases
from core.capabilities import CapabilityError, compile_capabilities, flatpak_permissions
from core.manifest import Manifest, ManifestError
from runtime import desktop_launch as desktop, launcher
from runtime.shared_flatpak import first_launch
from tests.test_capability_contract import recipe
from tests.test_first_launch import _shared, recipe as portable, REF, COMMIT, mounted

GPU = dict(id="render", kind="device-class", reason="OpenGL", **{"class": "gpu"})
NODES = ["/dev/dri/renderD129", "/dev/dri/renderD136"]
HARD = dict(renderer="test GPU", accelerated=True, version="4.6")
SOFT = dict(renderer="llvmpipe (test)", accelerated=False, version="4.6")


def graphical(mode="auto"):
    raw = recipe()
    raw["permissions"]["requests"] = [r for r in raw["permissions"]["requests"] if r["kind"] == "display"]
    raw["permissions"]["requests"].append(GPU.copy())
    raw["execution"]["renderer"] = mode
    return raw


def test_host_and_flatpak_agree_on_all_devices():
    broad = {"kind": "device-class", "class": "all"}
    for grant, allowed in (
        (broad, True), ({"kind": "usb", "enforcementGrant": broad}, True),
        ({"kind": "usb", "class": "all"}, False),
        ({"kind": "usb", "enforcementGrant": {"class": "all"}}, False),
        (GPU, False), (None, False),
    ):
        plan = {"requests": [{"grant": grant, "required": False}]}
        assert host.all_devices(plan) is allowed
        assert ("--device=all" in flatpak_permissions(plan)) is allowed


def test_gpu_grant_and_legacy_consent():
    raw = graphical()
    assert Manifest.from_dict(raw).to_dict()["execution"]["renderer"] == "auto"
    plan = compile_capabilities(raw, "flatpak")
    flags = flatpak_permissions(plan)
    assert "--device=dri" in flags and "--device=all" not in flags
    denied = compile_capabilities(raw, "flatpak", decisions={"render": "deny"})
    assert not any(f.startswith("--device") for f in flatpak_permissions(denied))
    del raw["execution"]["renderer"]
    old = compile_capabilities(raw, "flatpak")
    assert old["contractDigest"] != plan["contractDigest"]
    assert next(x for x in old["requests"] if x["id"] == "render")["enforcement"] == "unsupported"
    assert not any(f.startswith("--device") for f in flatpak_permissions(old))
    assert not host.all_devices(plan)
    gpu = host.gpu_grant(plan)
    gpu["grant"]["class"] = "input"
    with pytest.raises(CapabilityError):
        flatpak_permissions(plan)


@pytest.mark.parametrize("mode", ["", "Hardware", None, 0, "auto;id", "/dev/dri/renderD129"])
def test_renderer_validation(mode):
    with pytest.raises(ManifestError):
        Manifest.from_dict(graphical(mode))


def test_conflicting_grants():
    raw = graphical("hardware")
    gpu = raw["permissions"]["requests"].pop()
    with pytest.raises(ManifestError, match="GPU"):
        Manifest.from_dict(raw)
    for device in ("all", "gpu"):
        raw = graphical()
        raw["permissions"]["requests"].append(dict(gpu, id="other", **{"class":device}))
        with pytest.raises(ManifestError):
            Manifest.from_dict(raw)
    raw = graphical()
    raw["permissions"]["requests"][-1].update(required=True, hotplug="required")
    assert not compile_capabilities(raw, "oci")["launchAllowed"]


@pytest.mark.parametrize("key", ["CAGE_RENDERER", "BASH_ENV", "LD_PRELOAD", "LIBGL_DRIVERS_PATH",
                                 "__EGL_VENDOR_LIBRARY_FILENAMES", "GALLIUM_DRIVER", "MESA_LOADER_DRIVER_OVERRIDE"])
def test_recipe_cannot_override_loader(key):
    raw = graphical()
    raw["launch"]["env"] = {key: "/tmp/lib"}
    with pytest.raises(CapabilityError):
        compile_capabilities(raw, "oci")


def test_device_discovery():
    directory = Path("/dev/dri")
    candidates = [directory / n for n in ("renderD129", "renderD136", "renderD000", "card0",
                                          "renderD130", "renderD131", "renderD132", "renderD135", "renderD129:rw")]
    candidates.append(Path("/tmp/renderD128"))
    def metadata(p):
        if p.name == "renderD130":
            raise FileNotFoundError()
        mode = {"renderD131":stat.S_IFLNK, "renderD132":stat.S_IFREG}.get(p.name,stat.S_IFCHR)
        return SimpleNamespace(st_mode=mode, st_rdev=os.makedev(226, 129))
    with (patch.object(Path, "is_symlink", return_value=False), patch.object(Path, "glob", return_value=candidates),
          patch.object(Path, "lstat", metadata), patch.object(os, "access", lambda p, _: p.name != "renderD135"),
          patch.object(Path, "read_text", lambda p: "226:0" if p.parent.name == "renderD000" else "226:129")):
        assert launcher.render_nodes() == NODES
    with patch.object(Path, "is_symlink", return_value=True):
        assert not launcher.render_nodes()
    for path in ("/dev/dri/card0", "/dev/kvm", "/tmp/renderD128", "/dev/dri/renderD129:rw"):
        with pytest.raises(launcher.RunError):
            launcher.device_args([path])


def test_managed_permissions_and_software_override(monkeypatch, tmp_path):
    for kind in ("oci", "appimage"):
        raw = graphical()
        plan = compile_capabilities(raw, kind)
        record = {"stateDirectory":str(tmp_path)}
        release = {"entry":{"plan":{"desktop":raw["desktop"]}, "imageId":"sha256:"+"a"*64},
                   "manifest":{"application":{"id":raw["id"]}}}
        def command(effective):
            if kind == "oci":
                return managed_launch.container_args(record, release, effective, seccomp_profile=tmp_path/"filter")
            return managed_launch.bubblewrap_args(release,tmp_path,tmp_path,tmp_path,effective,8)
        monkeypatch.setattr(managed_launch, "_tool", lambda n:n)
        podman = dict(host=dict(security=dict(rootless=True), ociRuntime=dict(name="crun")))
        monkeypatch.setattr(releases, "command", Mock(return_value=SimpleNamespace(stdout=json.dumps(podman))))
        monkeypatch.setattr(launcher, "render_nodes", lambda:NODES)
        for mode in ("auto", "hardware", "software"):
            effective = dict(capabilities=plan, digest="a"*64, paths=[], display=None)
            monkeypatch.setenv("CAGE_RENDERER", mode)
            managed_launch.prepare_graphics(effective, kind)
            args = command(effective)
            assert not any("source=/dev," in x or "--privileged" in x for x in args)
            for node in NODES:
                assert ((f"--device={node}:{node}:rw" if kind == "oci" else node) in args) == (mode != "software")
        assert effective["graphics"]["CAGE_GPU_ALLOWED"] == "0"
        with pytest.raises(launcher.RunError if kind == "oci" else releases.ReleaseError, match="invalid render node"):
            command(dict(effective, renderNodes=["/tmp/renderD128"]))
        required = graphical("software")
        required["permissions"]["requests"][-1]["required"] = True
        effective = dict(capabilities=compile_capabilities(required, kind))
        managed_launch.prepare_graphics(effective, kind)
        assert effective["renderNodes"] == NODES
        monkeypatch.setattr(launcher, "render_nodes", lambda: [])
        with pytest.raises(releases.ReleaseError, match="required"):
            managed_launch.prepare_graphics(effective, kind)
        monkeypatch.setenv("CAGE_RENDERER", "hardware")
        denied = compile_capabilities(raw,kind,decisions={"render":"deny"})
        with pytest.raises(releases.ReleaseError):
            managed_launch.prepare_graphics(dict(capabilities=denied), kind)


def test_native_override(monkeypatch):
    caps = compile_capabilities(graphical(),"flatpak")
    context = {"sockets":"x11;", "devices":"dri;"}
    snapshot = {"policy":{"Context":context}}
    monkeypatch.setattr(host,"native_snapshot",lambda release:snapshot)
    host.native_policy({},caps,[])
    for devices in ("all;", "dri;shm;"):
        context["devices"] = devices
        with pytest.raises(releases.ReleaseError, match="device/shared-memory"):
            host.native_policy({},caps,[])
    context["devices"] = ""
    host.native_policy({},caps,[])
    effective = dict(capabilities=caps,native=snapshot)
    managed_launch.prepare_graphics(effective,"flatpak")
    assert effective["graphics"]["CAGE_GPU_ALLOWED"] == "0"
    snapshot["policy"]["Environment"] = {"LIBGL_DRIVERS_PATH":"/var/data"}
    with pytest.raises(releases.ReleaseError):
        host.native_policy({},caps,[])


def test_failure_before_wine_and_verified_retry(monkeypatch):
    probe = Mock(side_effect=[None, SOFT])
    monkeypatch.setattr(desktop, "_probe_glx", probe)
    env = {"DISPLAY":":1", "DRI_PRIME":"1", "LIBGL_DRIVERS_PATH":"/tmp", "WINEDLLOVERRIDES":"d3d11=n"}
    observed, reason = desktop.select_renderer(env,"auto",True)
    assert observed == SOFT and "failed" in reason and probe.call_count == 2
    assert env == {"DISPLAY":":1","DRI_PRIME":"1","WINEDLLOVERRIDES":"d3d11=n",
                   "LIBGL_ALWAYS_SOFTWARE":"true","GALLIUM_DRIVER":"llvmpipe",
                   "VK_LOADER_DRIVERS_SELECT":"lvp_icd*"}
    probe.reset_mock()
    for environment, allowed in [({},True), (env,False)]:
        with pytest.raises(desktop.GraphicsError):
            desktop.select_renderer(environment,"hardware",allowed)
    probe.assert_not_called()
    for result in [SOFT, None, dict(HARD, accelerated=False)]:
        probe.side_effect = [result]
        with pytest.raises(desktop.GraphicsError):
            desktop.select_renderer(env,"hardware",True)
    for result in [HARD, None, dict(SOFT, renderer="other")]:
        probe.side_effect = [result]
        with pytest.raises(desktop.GraphicsError, match="LLVMpipe"):
            desktop.select_renderer(env,"software",True)


def test_vulkan_driver_filters_preserve_translation_and_native_auto(monkeypatch):
    monkeypatch.setattr(desktop, "_probe_glx", Mock(side_effect=[HARD, HARD, SOFT, SOFT]))
    original = {"DISPLAY": ":1", "WINEDLLOVERRIDES": "dxgi=n;d3d11=n;d3d12=n;d3d12core=n",
                "VK_LOADER_DRIVERS_DISABLE": "other_icd*"}
    env = original.copy()
    desktop.select_renderer(env, "auto", True)
    assert env == original
    desktop.select_renderer(env, "hardware", True)
    assert env == {**original, "VK_LOADER_DRIVERS_DISABLE": "other_icd*,lvp_icd*"}
    for mode, allowed in (("software", True), ("auto", False)):
        env = {**original, "VK_LOADER_DRIVERS_SELECT": "asahi_icd*"}
        desktop.select_renderer(env, mode, allowed)
        assert env["VK_LOADER_DRIVERS_SELECT"] == "lvp_icd*"
        assert all(env[key] == value for key, value in original.items())


def test_missing_loader_and_timeout(monkeypatch):
    for error in (OSError(), subprocess.TimeoutExpired("probe", 10)):
        run = Mock(side_effect=error)
        monkeypatch.setattr(subprocess, "run",run)
        with pytest.raises(desktop.GraphicsError, match="LLVMpipe"):
            desktop.select_renderer({"DISPLAY":":2"},"auto",False)
        assert run.call_count == 1 and run.call_args.kwargs["timeout"] == 10
        run.reset_mock()
        run.side_effect = [error, subprocess.CompletedProcess([], 0, json.dumps(SOFT).encode())]
        observed, reason = desktop.select_renderer({"DISPLAY":":2"}, "auto", True)
        assert observed == SOFT and "failed" in reason and run.call_count == 2


def test_standalone_appimage_and_legacy_launch(monkeypatch):
    monkeypatch.delenv("CAGE_RENDERER",raising=False)
    plan = dict(format="appimage",permissions=dict(explicitHostAccessAccepted=True))
    probe = Mock(return_value=SOFT)
    monkeypatch.setattr(desktop, "_probe_glx", probe)
    env = {"DISPLAY":":1", "CAGE_RENDERER":"hardware"}
    desktop.desktop_renderer(plan,env)
    probe.assert_not_called()
    monkeypatch.setenv("CAGE_RENDERER","software")
    desktop.desktop_renderer(plan,env)
    assert env["GALLIUM_DRIVER"] == "llvmpipe"


def test_shared_gpu_requires_renderer_and_startup_only():
    raw = _shared(portable()[0])
    raw["permissions"]["requests"].append(GPU.copy())
    with pytest.raises(desktop.DesktopError):
        first_launch.compile_plan(raw, REF, COMMIT)
    raw["execution"]["renderer"] = "auto"
    raw["permissions"]["requests"][-1]["hotplug"] = "required"
    with pytest.raises(desktop.DesktopError):
        first_launch.compile_plan(raw, REF, COMMIT)


def test_shared_gpu_delivery():
    raw = _shared(portable()[0],True)
    raw["execution"]["renderer"] = "auto"
    raw["permissions"]["requests"].append(GPU.copy())
    envelope, _, plan, _ = first_launch.compile_plan(raw, REF, COMMIT, multiarch_for=raw["id"])
    assert plan["gpu"] == dict(GPU, required=False, hotplug="startup-only")
    payload = first_launch.canonical(envelope)
    info = mounted() + "[Context]\nfeatures=multiarch;\n"
    first_launch.verify_delivery(payload,info)
    first_launch.verify_delivery(payload,info.replace("[Context]","[Context]\ndevices=dri;"))
    with pytest.raises(desktop.DesktopError):
        first_launch.verify_delivery(payload,info.replace("[Context]","[Context]\ndevices=all;"))


def test_desktop_rpm_builtins(tmp_path):
    from builder.flatpak import _wine_graphics_names
    for arch in ("aarch64", "i386"):
        directory = tmp_path / (arch + "-windows")
        directory.mkdir()
        for name in ("dxgi", "d3d11", "other"):
            (directory / f"wine-{name}.dll").write_bytes(arch.encode())
    _wine_graphics_names(tmp_path)
    for directory in tmp_path.iterdir():
        for name in ("dxgi", "d3d11"):
            assert (directory / f"{name}.dll").read_bytes() == directory.name.split("-")[0].encode()
        assert not (directory / "other.dll").exists()
    with pytest.raises(FileExistsError):
        _wine_graphics_names(tmp_path)


def test_managed_receipt_cannot_confer_an_undeclared_device(monkeypatch):
    raw = graphical()
    raw["permissions"]["requests"].pop()
    caps = compile_capabilities(raw, "flatpak")
    plan = dict(state=dict(managerVersion=2), capabilities=caps)
    env = dict(CAGE_GPU_ALLOWED="1", CAGE_RENDERER="hardware", DISPLAY=":1")
    with pytest.raises(desktop.GraphicsError, match="permission"):
        desktop.desktop_renderer(plan, env)
    del raw["execution"]["renderer"]
    monkeypatch.setenv("CAGE_RENDERER", "hardware")
    with pytest.raises(releases.ReleaseError, match="opted-in"):
        managed_launch.prepare_graphics(dict(capabilities=compile_capabilities(raw, "oci")), "oci")
