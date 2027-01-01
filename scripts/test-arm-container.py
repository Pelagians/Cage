#!/usr/bin/env python3
"""Real Cage ARM container: writable document and persistent-state GUI proof."""
import json
import os
from pathlib import Path
import sys
import uuid

import proof_diagnostics as gui
from proof_diagnostics import ROOT, gui_session, screenshot
from qualification import qualification, save_copy

EVIDENCE = Path(os.environ.get("CAGE_TEST_EVIDENCE", ROOT / "dist/arm64-evidence/container")).absolute()


def exercise(bundle, state):
    documents = EVIDENCE / "documents"
    documents.mkdir()
    document = documents / "Container proof café.txt"
    document.write_text("Original container document\n")
    graph = json.loads((bundle / "metadata/graph.json").read_text())
    plan = json.loads((bundle / "metadata/native-launch.json").read_text())
    assert graph["runnerRuntime"]["architecture"] == "aarch64"
    assert plan["target"]["windowsArchitecture"] == "x86_64"
    name = "cage-arm-functional-" + uuid.uuid4().hex

    def launch(number):
        process = spawn(f"launch-{number}.log", [sys.executable, "-m", "cage", "run", str(bundle), str(document),
            "--engine", "podman", "--graphics", "desktop", "--state-dir", str(state),
            "--writable-files", "--name", name, "--timeout", "120"], cwd=ROOT)
        gui.focus_document(document, seconds=60, load_seconds=30)
        return process
    def close(process):
        gui.command("xdotool", "key", "--clearmodifiers", "alt+F4")
        assert process.wait(timeout=45) == 0, "Cage container task did not exit successfully"
    with gui_session(EVIDENCE, state / gui.APP, container_name=name) as spawn:
        process = launch(1)
        expected = gui.save(document, "Cage ARM container saved through the real application", seconds=30)
        gui.zoom_in()
        screenshot(EVIDENCE / "first-save.png")
        close(process)
        with gui.relaunch(state / gui.APP) as (config, zoom, identity):
            process = launch(2)
            gui.save(document, "Container relaunch verified", expected, seconds=30)
            screenshot(EVIDENCE / "relaunch-save.png")
            close(process)
        from runtime.arm64ec import verified_native_plan
        verified_native_plan(bundle)  # Verify the immutable source prefix again.
        save_copy(config, EVIDENCE / "persisted-config.xml")
        result = {"generations": identity,
                  "schemaVersion": "cage.arm64-container-functional-test/v0", "status": "passed",
                  "architecture": "aarch64", "windowsArchitecture": "x86_64", "kernelPageSize": os.sysconf("SC_PAGE_SIZE"),
                  "runtimeImage": graph["runnerRuntime"]["image"], "seedDigest": plan["seedDigest"],
                  "save": True, "relaunch": True, "sameStateGeneration": True, "settingsZoom": zoom,
                  "immutableSeedVerified": True, "savedContents": document.read_text(),
                  "host": gui.command("uname", "-srmo")}
        gui.save_result(EVIDENCE, result)


if __name__ == "__main__":
    with qualification(EVIDENCE, "functional-test.json", "first-save.png", "relaunch-save.png",
                       "persisted-config.xml", workspace=os.environ.get("CAGE_TEST_CONTAINER_STATE")) as work:
        exercise(Path(sys.argv[1]).resolve(), work / "state")
