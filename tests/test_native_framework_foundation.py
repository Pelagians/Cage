import hashlib
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from artifact.storage import StorageError, build_lock
from core.chocolatey.assets.runtime_artifact import extract_prepared_prefix, validate_manifest
from core.manifest import Manifest
from foundations import cache, identity, producer
from foundations.framework import identity as framework_identity, producer as framework_producer
from foundations.service import select


def test_foundation_provenance_inventory_has_no_unreviewed_files():
    inventory = framework_identity.record("provenance.json")["classification"]
    files = {path.name for path in framework_identity.ASSETS.iterdir() if path.name != "__pycache__"}
    assert files == set(inventory)
    assert all(path.suffix in {".json", ".py", ".cs"} for path in framework_identity.ASSETS.iterdir() if path.is_file())
    for path in framework_identity.ASSETS.iterdir():
        if path.is_file():
            text = path.read_text()
            assert "Chocolatey-for-wine.7z" not in text
            assert "github.com/PietJankbal/" not in text


def recipe(target, *, image=None):
    channel = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}
    family = target["family"]
    return Manifest.from_dict({
        "schemaVersion": "cage.app/v0", "name": "local-foundation-test", "version": "1",
        "runtime": {"provider": "staging" if family == "wine-staging" else "wine",
                    "version": target["version"], "image": image or target["image"],
                    **({"channel": channel[family]} if family in channel else {})},
        "modules": [{"type": "chocolatey", "install": {"packages": ["7zip.install"]}}],
    })


@pytest.mark.parametrize("definition", identity.definitions(), ids=lambda row: row["target"]["family"])
def test_exact_definitions_are_plannable_offline(definition):
    target = definition["target"]
    parsed = recipe(target)
    with pytest.raises(ValueError, match="Chocolatey requires"):
        select(parsed)
    assert select(parsed, force=True) == framework_identity.plan(definition)
    with pytest.raises(ValueError, match="No local foundation construction"):
        select(recipe(target, image=target["image"][:-1] + "0" if not target["image"].endswith("0") else target["image"][:-1] + "1"),
               force=True)


def synthetic_plan():
    definition = identity.definitions()[0]
    files = {"programs": {"wine": {"path": "/opt/wine/bin/wine", "sha256": "a" * 64}},
             "loaderModules": {"test": "b" * 64}}
    definition["runnerFilesSha256"] = hashlib.sha256(json.dumps(files, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return framework_identity.plan(definition), {
        **files, "wineVersion": "wine-11.0", "wineserverVersion": "Wine 11.0",
        "loaderMode": "split-unix", "platform": "linux/amd64",
    }


def synthetic_prefix(stage):
    prefix = stage / "prefix"
    path = prefix / "drive_c/ProgramData/chocolatey/choco.exe"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"synthetic payload")
    for name in ("system.reg", "user.reg", "userdef.reg"):
        (prefix / name).write_text("WINE REGISTRY Version 2\n#arch=win64\n")
    drives = prefix / "dosdevices"
    drives.mkdir()
    (drives / "c:").symlink_to("../drive_c")
    (drives / "z:").symlink_to("/")


def test_cache_recovery_validation_and_independent_writable_adoption(tmp_path):
    plan, observed = synthetic_plan()
    key = plan["constructionSha256"]
    pending = tmp_path / f".pending-{key}"
    pending.mkdir()
    (pending / "interrupted").touch()

    def build(stage):
        assert not (stage / "interrupted").exists()
        synthetic_prefix(stage)
        return observed, dict.fromkeys(plan["requiredProofs"], True), {"downloadedBytes": 0}

    with build_lock(tmp_path / key):
        with pytest.raises(StorageError, match="busy"):
            cache.ensure(plan, tmp_path, build=build)
    profile, metrics = cache.ensure(plan, tmp_path, build=build)
    assert metrics["status"] == "constructed"
    assert not pending.exists()
    assert cache.ensure(plan, tmp_path, build=lambda *_: pytest.fail("warm cache rebuilt"))[1]["status"] == "cache-hit"
    entry = cache.bound_directory(profile, tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"
    for prefix in (first, second):
        extract_prepared_prefix(entry / cache.ARCHIVE, prefix)
        assert (prefix / "dosdevices/c:").resolve() == prefix / "drive_c"
        assert not (prefix / "dosdevices/z:").is_symlink()
    (first / "drive_c/state").write_text("app-owned")
    assert not (second / "drive_c/state").exists()
    manifest = json.loads((entry / cache.MANIFEST).read_bytes())
    manifest["construction"]["target"]["loaderMode"] = "new-wow64"
    with pytest.raises(ValueError, match="construction"):
        validate_manifest(profile, manifest)
    with (entry / cache.ARCHIVE).open("ab") as archive:
        archive.write(b"tamper")
    with pytest.raises(ValueError, match="checksum"):
        cache.ensure(plan, tmp_path, build=lambda *_: pytest.fail("corrupt cache was silently rebuilt"))


def test_failed_proofs_do_not_commit_a_cache_entry(tmp_path):
    plan, observed = synthetic_plan()

    def unqualified(stage):
        synthetic_prefix(stage)
        checks = dict.fromkeys(plan["requiredProofs"], True)
        checks["nativeFramework"] = False
        return observed, checks, {}

    with pytest.raises(ValueError, match="required producer proofs"):
        cache.ensure(plan, tmp_path, build=unqualified)
    assert not (tmp_path / plan["constructionSha256"]).exists()
    assert not list(tmp_path.glob(".pending-*"))


def test_waiting_foundation_writer_reuses_result_and_warm_readers_do_not_contend(tmp_path):
    plan, observed = synthetic_plan()
    key = plan["constructionSha256"]
    started, release = Event(), Event()

    def build(stage):
        started.set()
        assert release.wait(5)
        synthetic_prefix(stage)
        return observed, dict.fromkeys(plan["requiredProofs"], True), {}

    def no_build(_stage):
        pytest.fail("a second writer attempted to build the same foundation")

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(cache.ensure, plan, tmp_path, build=build)
        assert started.wait(5)
        second = pool.submit(cache.ensure, plan, tmp_path, build=no_build, lock_timeout=5)
        assert not (tmp_path / key).exists()
        release.set()
        profile, metrics = first.result(timeout=5)
        assert metrics["status"] == "constructed"
        assert second.result(timeout=5)[0] == profile
        with build_lock(tmp_path / key):
            futures = [pool.submit(cache.ensure, plan, tmp_path, build=no_build) for _ in range(2)]
            assert all(future.result(timeout=5)[1]["status"] == "cache-hit" for future in futures)


def test_a_killed_writer_releases_the_stable_lock_and_owned_stage_is_recovered(tmp_path):
    plan, observed = synthetic_plan()
    key = plan["constructionSha256"]
    pending = tmp_path / f".pending-{key}"
    process = subprocess.Popen(
        [os.sys.executable, "-c", """
from artifact.storage import build_lock
from pathlib import Path
import sys
with build_lock(Path(sys.argv[1])):
    Path(sys.argv[2]).mkdir()
    print("ready", flush=True)
    sys.stdin.read()
""", str(tmp_path / key), str(pending)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
    finally:
        process.kill()
        process.communicate(timeout=5)
    recovered = []

    def build(stage):
        synthetic_prefix(stage)
        return observed, dict.fromkeys(plan["requiredProofs"], True), {}

    cache.ensure(plan, tmp_path, build=build, recover=recovered.append)
    assert recovered == [pending]
    assert not pending.exists()


def test_incomplete_published_entry_is_retained_and_not_rebuilt(tmp_path):
    plan, _ = synthetic_plan()
    published = tmp_path / plan["constructionSha256"]
    published.mkdir()
    (published / "recovery-marker").touch()
    with pytest.raises(FileNotFoundError):
        cache.ensure(plan, tmp_path, build=lambda _: pytest.fail("incomplete cache was rewritten"))
    assert (published / "recovery-marker").is_file()


def test_missing_or_mismatched_authorization_fails_before_acquisition(tmp_path, monkeypatch):
    monkeypatch.setattr(producer, "ensure_runner_image", lambda *_args, **_kwargs: pytest.fail("accessed container engine"))
    plan = framework_identity.plan(identity.definitions()[0])
    path = tmp_path / "wrong-authorization.json"
    path.write_text(json.dumps({"schemaVersion": "cage.framework-authorization/v1", "constructionSha256": "0" * 64,
                                "operation": "install-and-run-on-linux-wine", "reviewReference": "test only"}))
    for authorization in (None, path):
        with pytest.raises(ValueError, match="authorization"):
            framework_producer.build(tmp_path, plan, authorization=authorization, inputs=None, offline=True, timeout=1)


def test_interrupted_producer_removal_requires_its_owned_container_label(tmp_path, monkeypatch):
    name = "cage-foundation-build-" + "1" * 32
    container_id = "c" * 64
    (tmp_path / "producer-container").write_text(name)
    monkeypatch.setattr(producer.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, check_returncode=lambda: None,
    ))
    labels = {}
    removed = []

    def podman(*args, **kwargs):
        if args[:2] == ("container", "inspect"):
            return json.dumps([{"Id": container_id, "Config": {"Labels": labels}}])
        removed.append(args)

    monkeypatch.setattr(producer, "_podman", podman)
    with pytest.raises(ValueError, match="does not belong"):
        producer.recover(tmp_path)
    assert not removed
    labels["io.cage.foundation.workdir"] = hashlib.sha256(os.fsencode(tmp_path)).hexdigest()
    producer.recover(tmp_path)
    assert removed == [("rm", "--force", "--ignore", container_id)]


def test_producer_checks_private_x11_before_running_its_command(tmp_path, monkeypatch):
    for name, script in {
        "Xvfb": "exit 0",
        "xauth": "exit 0",
        "xset": 'exit "${CAGE_TEST_XSET_STATUS:-0}"',
        "xvfb-run": 'shift 3; exec "$@"',
    }.items():
        tool = tmp_path / name
        tool.write_text(f"#!/bin/sh\n{script}\n")
        tool.chmod(0o700)
    monkeypatch.setenv("PATH", os.pathsep.join((str(tmp_path), os.environ["PATH"])))
    monkeypatch.setattr(producer, "recover", lambda stage: None)

    def podman(*args, timeout):
        shell, _, *command = args[args.index("--entrypoint") + 1:]
        return subprocess.run([shell, *command], timeout=timeout, check=True, text=True, capture_output=True).stdout

    monkeypatch.setattr(producer, "_podman", podman)
    output = tmp_path / "entered"
    command = ("/bin/sh", "-c", 'printf "%s" "$1" > "$2"', "probe", "exact argument", str(output))
    monkeypatch.setenv("CAGE_TEST_XSET_STATUS", "1")
    with pytest.raises(subprocess.CalledProcessError):
        producer._run_owned(tmp_path, (), "image", *command)
    assert not output.exists()
    monkeypatch.delenv("CAGE_TEST_XSET_STATUS")
    producer._run_owned(tmp_path, (), "image", *command)
    assert output.read_text() == "exact argument"
    assert not (tmp_path / "producer-container").exists()


def test_synchro_inputs_and_wow64_placement(tmp_path):
    from foundations import synchro
    from foundations.mono import producer as mono

    definition = identity.definitions()[0]
    for plan in (framework_identity.plan(definition), mono.plan(definition)):
        assert {key: plan["dependencies"][key] for key in synchro.WRAPPERS} == synchro.dependencies()
    binaries = tmp_path / "dependencies"
    binaries.mkdir()
    drive = tmp_path / "prefix/drive_c"
    for bits, system, machine in [(32, "syswow64", b"\x4c\x01"), (64, "system32", b"\x64\x86")]:
        cmd = drive / "windows" / system / "cmd.exe"
        cmd.parent.mkdir(parents=True)
        header = b"MZ".ljust(60, b"\0") + b"@\0\0\0PE\0\0" + machine
        cmd.write_bytes(header)
        (binaries / f"powershell{bits}.exe").write_bytes(header + b"wrapper")
    alias = drive / "windows/system32/WindowsPowerShell/v1.0/powershell.exe"
    alias.parent.mkdir(parents=True)
    sentinel = tmp_path / "sentinel"
    sentinel.write_bytes(b"keep")
    alias.symlink_to(sentinel)
    synchro.install(tmp_path)
    assert sentinel.read_bytes() == b"keep" and not alias.is_symlink()
    for system in ("syswow64", "system32"):
        root = drive / "windows" / system
        assert (root / "WindowsPowerShell/v1.0/powershell.exe").read_bytes() == (root / "cmd.exe").read_bytes() + b"wrapper"
    (binaries / "powershell32.exe").write_bytes((binaries / "powershell64.exe").read_bytes())
    with pytest.raises(ValueError, match="wrong PE machine"):
        synchro.install(tmp_path)
