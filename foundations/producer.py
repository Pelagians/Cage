"""Verified input acquisition and isolated foundation build processes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import uuid

from artifact.storage import real_path
from core.chocolatey import load_asset
from foundations import identity
from foundations.identity import digest


RUNNER_OPTIONS = (
    "--rm", "--pull=never", "--read-only", "--network=none", "--userns=keep-id",
    "--cap-drop=ALL", "--security-opt=no-new-privileges", "--http-proxy=false", "--image-volume=ignore",
    "--tmpfs", "/tmp:rw,exec,mode=1777", "--env", "HOME=/work/home", "--workdir", "/work",
)


def runner_preflight(stage, plan, metrics=None):
    shutil.copyfile(identity.ASSETS / "identity.py", stage / "identity.py")
    (stage / "home").mkdir(mode=0o700)
    common = (*RUNNER_OPTIONS, "--volume", f"{stage}:/work:Z")
    # Verify runner identity and private display access before acquiring Windows inputs.
    observed = json.loads(_run_owned(stage, common, plan["target"]["image"], "/usr/bin/python3",
                                     "/work/identity.py", metrics=metrics))
    identity.verify_observation(plan, observed)
    return common, observed


def acquire(stage: Path, plan: dict, inputs: Path | None, *, offline: bool) -> dict:
    """Reuse Cage's verified fetcher for vendor URLs; Framework is local-only."""
    verified = stage / "dependencies"
    verified.mkdir()
    supplied = real_path(inputs) if inputs is not None else None
    download_cache = stage.parent / "vendor-inputs"
    volume = 0
    transferred = 0
    acquire_started = time.monotonic()
    for name, dependency in plan["dependencies"].items():
        file = dependency["filename"]
        destination = verified / file
        source = real_path(supplied / file) if supplied is not None else None
        expected = dependency["sha256"]
        blob = download_cache / "blobs/sha256" / expected
        if source is not None and source.is_file():
            shutil.copyfile(source, destination)
        elif dependency.get("acquisition") in {"authorized-local", "supplied"}:
            raise ValueError(f"provide the pinned original {file} in --foundation-inputs")
        elif offline:
            if not real_path(blob).is_file():
                raise ValueError(f"provide the pinned original {file} in --foundation-inputs or the verified vendor cache")
            shutil.copyfile(blob, destination)
        else:
            present = blob.is_file() and digest(blob) == expected
            result = subprocess.run(
                ["bash", "-c", load_asset("fetch-verified.sh") + '\ncage_fetch_verified "$@"',
                 "cage-foundation-fetch", dependency["origin"], expected, str(destination), "cage-foundation-build"],
                env={**os.environ, "CAGE_MODULE_CACHE_DIR": str(download_cache)},
                timeout=900, capture_output=True, text=True,
            )
            if result.returncode:
                raise ValueError(f"could not acquire verified {name}: {result.stderr.strip()[-500:]}")
            if not present:
                transferred += destination.stat().st_size
        if digest(destination) != expected:
            raise ValueError(f"dependency hash mismatch: {file}")
        volume += destination.stat().st_size
    return {"inputBytes": volume, "downloadedBytes": transferred, "inputSeconds": round(time.monotonic() - acquire_started, 3)}


def _podman(*args: str, timeout: int = 45) -> str:
    result = subprocess.run(["podman", *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise ValueError(f"Podman {args[0]} failed: {result.stderr.strip()[-1000:]}")
    return result.stdout


def ensure_runner_image(target: dict, *, offline: bool) -> dict:
    started = time.monotonic()
    if _podman("info", "--format", "{{.Host.Security.Rootless}}").strip() != "true":
        raise ValueError("local foundation construction requires an isolated rootless Podman store")
    image = target["image"]
    pulled = False
    if not offline:
        try:
            _podman("image", "inspect", image)
        except ValueError:
            _podman("pull", "--platform=linux/amd64", image, timeout=1200)
            pulled = True
    inspected, = json.loads(_podman("image", "inspect", image))
    config = inspected["Config"]["Labels"]
    if (inspected["Digest"] != image.split("@")[1] or inspected["Id"].removeprefix("sha256:") != target["configId"][7:]
            or f"{inspected['Os']}/{inspected['Architecture']}" != target["platform"]
            or config.get("org.pelagian.cage.session-contract") != target["sessionContract"]
            or (target["candidateId"] is not None and (
                config.get("io.cage.runtime.candidate") != target["candidateId"]
                or config.get("org.opencontainers.image.revision") != target["sourceRevision"]))):
        raise ValueError("loaded image differs from the exact foundation manifest, config or runtime labels")
    return {"seconds": round(time.monotonic() - started, 3), "pulled": pulled,
            "imageBytes": inspected.get("Size")}


def recover(stage: Path) -> None:
    marker = real_path(stage / "producer-container")
    if not marker.exists():
        return
    if not marker.is_file():
        raise ValueError("interrupted foundation container marker is not a regular file")
    container = marker.read_text().strip()
    if not re.fullmatch("cage-foundation-build-[0-9a-f]{32}", container):
        raise ValueError("interrupted foundation has an invalid container identity")
    outcome = subprocess.run(["podman", "container", "exists", container], timeout=45, check=False)
    if outcome.returncode == 1:
        return
    outcome.check_returncode()
    inspected, = json.loads(_podman("container", "inspect", container))
    owner = hashlib.sha256(os.fsencode(stage)).hexdigest()
    if (inspected["Config"].get("Labels") or {}).get("io.cage.foundation.workdir") != owner:
        raise ValueError("interrupted container does not belong to the foundation cache; retained")
    _podman("rm", "--force", "--ignore", inspected["Id"])


def _run_owned(stage: Path, options: tuple[str, ...], image: str, *command: str,
               timeout: int = 180, private_display: bool = True, metrics: dict | None = None) -> str:
    container = "cage-foundation-build-" + uuid.uuid4().hex
    owner = hashlib.sha256(os.fsencode(stage)).hexdigest()
    marker = stage / "producer-container"
    marker.write_text(container + "\n")
    # Keep bash as PID 1 so xvfb-run receives Xvfb's readiness signal.
    x11 = """
for tool in Xvfb xauth xvfb-run xset; do
    command -v "$tool" >/dev/null || { echo "Runner lacks private X11 tool: $tool" >&2; exit 69; }
done
xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' /bin/bash -ec 'xset q >/dev/null; exec "$@"' cage-probe "$@"
exit "$?"
"""
    lifecycle = ("run", "--name", container, "--label", f"io.cage.foundation.workdir={owner}", *options)
    if metrics is not None:
        probe = r'''
printf 'CAGE-PRODUCER-ENTRY %s\n' "$(date +%s%N)"
if [[ "$1" == x11 ]]; then
    shift
    for tool in Xvfb xauth xvfb-run xset; do command -v "$tool" >/dev/null || exit 69; done
    xvfb-run -a -s '-screen 0 1024x768x24 -nolisten tcp' /bin/bash -ec '
        xset q >/dev/null
        printf "CAGE-PRODUCER-DISPLAY %s\n" "$(date +%s%N)"
        exec "$@"
    ' cage-probe "$@"
    exit "$?"
fi
shift
exec "$@"
'''
    try:
        entrypoint, arguments = ("/bin/bash", ("-ec", x11, "cage-foundation", *command)) if private_display else (
            command[0], command[1:])
        if metrics is None:
            return _podman(*lifecycle, "--entrypoint", entrypoint, image, *arguments, timeout=timeout)
        create_start = time.monotonic()
        try:
            container_id = _podman("create", *lifecycle[1:], "--entrypoint", "/bin/bash", image,
                                   "-ec", probe, "cage-foundation", "x11" if private_display else "direct",
                                   *command, timeout=min(timeout, 120)).strip()
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"timed out creating the producer container for {command[0]}") from error
        if not re.fullmatch(r"[0-9a-f]{64}", container_id):
            raise ValueError("Podman did not return a producer container ID")
        metrics["containerCreateSeconds"] = round(time.monotonic() - create_start, 3)
        start = time.time_ns()
        execution = time.monotonic()
        try:
            output = _podman("start", "--attach", container_id, timeout=timeout)
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"producer stage timed out after {timeout}s: {' '.join(command)}") from error
        metrics["containerExecutionSeconds"] = round(time.monotonic() - execution, 3)
        entry, _, output = output.partition("\n")
        if not entry.startswith("CAGE-PRODUCER-ENTRY "):
            raise ValueError("producer container did not record entrypoint readiness")
        entry_time = int(entry.split()[1])
        metrics["containerStartSeconds"] = round((entry_time - start) / 1e9, 3)
        if private_display:
            display, _, output = output.partition("\n")
            if not display.startswith("CAGE-PRODUCER-DISPLAY "):
                raise ValueError("producer container did not record private display readiness")
            metrics["displayReadySeconds"] = round((int(display.split()[1]) - entry_time) / 1e9, 3)
        return output
    finally:
        recover(stage)
        marker.unlink()
