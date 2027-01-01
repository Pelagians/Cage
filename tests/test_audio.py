"""No microphone, sound server or Windows payload needed."""
import json
from unittest.mock import patch

import pytest

from artifact import capability_runtime as host, releases
from artifact.flatpak import create_flatpak_export_plan
from core.capabilities import compile_capabilities, flatpak_permissions, replay_capabilities
from runtime import arm64ec
from runtime.desktop_launch import DesktopError
from runtime.shared_flatpak import first_launch as pilot
from tests.test_first_launch import _shared, recipe, mounted, REF, COMMIT
from tests.test_graphics import graphical

AUDIO = dict(id="sound", kind="audio", access="playback-and-capture", reason="Voice chat")
FLAG = "--socket=pulseaudio"


def test_combined_only_and_legacy_consent(monkeypatch):
    raw = graphical()
    raw["permissions"]["requests"].append(dict(AUDIO, required=True))
    for kind in ("oci", "appimage"):
        assert not compile_capabilities(raw, kind)["launchAllowed"]
    for access in ("playback", "capture"):
        raw["permissions"]["requests"][-1]["access"] = access
        assert not compile_capabilities(raw, "flatpak")["launchAllowed"]
    raw["permissions"]["requests"][-1] = AUDIO.copy()
    old = replay_capabilities(dict(recipe=raw, permissions=[]), "flatpak")
    new = compile_capabilities(raw, "flatpak")
    assert FLAG not in flatpak_permissions(old) and FLAG in flatpak_permissions(new)
    assert old["contractDigest"] != new["contractDigest"]
    context = {"sockets": "x11;pulseaudio;"}
    monkeypatch.setattr(host, "native_snapshot", lambda _: {"policy": {"Context": context}})
    host.native_policy({}, new, [])
    denied = compile_capabilities(raw, "flatpak", decisions={"sound": "deny"})
    for caps in (old, denied):
        with pytest.raises(releases.ReleaseError, match="PulseAudio"):
            host.native_policy({}, caps, [])
    context["sockets"] = "x11;!pulseaudio;"
    host.native_policy({}, new, [])
    raw["permissions"]["requests"][-1]["required"] = True
    with pytest.raises(releases.ReleaseError, match="PulseAudio"):
        host.native_policy({}, compile_capabilities(raw, "flatpak"), [])


def test_audio_arm_seal_and_opt_in():
    target = arm64ec.runtime_target()
    packages = {p["name"]:p["version"] for p in target["packages"]}
    assert packages["wine-pulseaudio"] == packages["wine-alsa"] == packages["wine-core"]
    source = dict(target=target, state={}, desktop=dict(documentsDirectory="Cage"))
    with patch("artifact.flatpak.create_desktop_export_plan", return_value=source):
        assert FLAG not in create_flatpak_export_plan(None)["permissions"]
        assert FLAG in create_flatpak_export_plan(None, allow_audio=True)["permissions"]
        previous = arm64ec.LOCK.parent / "legacy" / "wine-arm64ec-11.20-fex-2610-preaudio.json"
        source["target"] = arm64ec.existing_runtime_target(json.loads(previous.read_text()))
        assert source["target"]["payloadDigest"] != target["payloadDigest"]
        with pytest.raises(DesktopError, match="rebuild"):
            create_flatpak_export_plan(None, allow_audio=True)


@pytest.mark.parametrize("required", [True, False])
def test_shared_audio_and_sandbox(required):
    raw = _shared(recipe()[0])
    raw["permissions"]["requests"].append(dict(AUDIO, required=required))
    envelope, _, plan, _ = pilot.compile_plan(raw, REF, COMMIT)
    assert FLAG in pilot.device_flags(plan)
    payload = pilot.canonical(envelope)
    grant = "[Context]\nsockets=x11;pulseaudio;\n"
    pilot.verify_delivery(payload, mounted() + grant)
    restricted = mounted() + "sandbox=true\n"
    pilot.verify_delivery(payload, restricted)
    with pytest.raises(DesktopError, match="PulseAudio"):
        pilot.verify_delivery(payload, restricted + grant)
    if required:
        with pytest.raises(DesktopError, match="PulseAudio"):
            pilot.verify_delivery(payload, mounted())
    else:
        pilot.verify_delivery(payload, mounted())


@pytest.mark.parametrize("arch", ["x86_64", "aarch64"])
def test_proton_setup_cannot_receive_audio(monkeypatch, arch):
    from tests.test_shared_proton import APP, proton_recipe

    raw, _ = proton_recipe(monkeypatch)
    raw["permissions"]["requests"].append(dict(AUDIO, required=True))
    ref = REF.replace("x86_64", arch)
    approval = APP if arch == "x86_64" else None
    with pytest.raises(DesktopError, match="required audio"):
        pilot.compile_plan(raw, ref, COMMIT, multiarch_for=approval)
    raw["permissions"]["requests"][-1]["required"] = False
    _, _, plan, _ = pilot.compile_plan(raw, ref, COMMIT, multiarch_for=approval)
    assert "audio" not in plan and FLAG not in pilot.device_flags(plan)
