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


@pytest.mark.parametrize("access", [None, "playback", "capture", "playback-and-capture"])
def test_shared_arm_payload_follows_grant(tmp_path, monkeypatch, access):
    raw = _shared(recipe()[0])
    if access:
        raw["permissions"]["requests"].append(dict(AUDIO, access=access, required=False))
    ref = REF.replace("x86_64", "aarch64")
    envelope, _, plan, _ = pilot.compile_plan(raw, ref, COMMIT)
    audio = access == "playback-and-capture"
    assert ("audio" in plan) == audio
    assert plan["target"]["payloadDigest"] == arm64ec.shared_target(audio=audio)["payloadDigest"]
    monkeypatch.setattr(pilot, "RUNTIME", tmp_path / "cage")
    monkeypatch.setattr(pilot, "_signed_bytes", lambda _: pilot.canonical(envelope))
    path = tmp_path / "share/cage/component-sources.json"
    path.parent.mkdir(parents=True)
    info = mounted().replace(REF, ref)
    for grant in (False, True):
        digest = arm64ec.shared_target(audio=grant)["payloadDigest"]
        path.write_text(json.dumps(dict(wine=dict(inventorySha256=digest))))
        if grant == audio:
            assert pilot.authenticate(info)[1] == plan
        else:
            with pytest.raises(DesktopError, match="mounted ARM Wine"):
                pilot.authenticate(info)


@pytest.mark.parametrize("arch", ["aarch64", "x86_64"])
def test_editor_transitions_keep_original_payload_and_recipe(arch):
    from pathlib import Path
    from artifact.revisions import identity
    from core.manifest import load_manifest
    from runtime.shared_flatpak.authorization import validate_transition

    contracts = []
    for path, size in (("recipes/notepadplusplus-portable.cage.yaml", 8215670),
                       ("tests/fixtures/notepadplusplus-update.cage.yaml", 8081988)):
        manifest = load_manifest(Path(__file__).resolve().parents[1] / path)
        ref = REF.replace("x86_64", arch)
        for commit in (COMMIT, "c" * 64):
            _, bound, plan, _ = pilot.compile_plan(manifest.to_dict(), ref, commit, portable_size=size)
            assert identity(bound) == identity(manifest)
            contract = pilot.launch_plan(bound.to_dict(), plan, manifest.desktop["updates"])
            if arch == "aarch64":
                assert contract["target"]["payloadDigest"] == "8e9b8cde2aeb430177b40062e0a5704a35d5a4fe7aff8b4ac8ef4ad19208b652"
            else:
                assert "payloadDigest" not in contract["target"]
            contracts.append(contract)
    a, b, _, c = contracts
    validate_transition(b, a)
    validate_transition(c, b)
    for digest in (arm64ec.shared_target(audio=True)["payloadDigest"], "f" * 64):
        with pytest.raises(DesktopError, match="runtime-only"):
            validate_transition(dict(b, target=dict(b["target"], payloadDigest=digest)), a)
