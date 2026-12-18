"""Flatpak target adapter for the existing ordered Cage build pipeline."""
from __future__ import annotations

import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import signal
import hashlib
import shutil
import tempfile

from artifact.bundle import create_bundle, update_bundle_execution_metadata
from artifact.desktop import seal_desktop_bundle, validate_desktop_recipe
from artifact.inspection import verify_bundle
from builder.pipeline import generate_build_script
from core.sources import verify_manifest_sources, audit_manifest_sources
from runtime.desktop_launch import DesktopError
from runtime.desktop_launch import inventory_tree, verify_inventory, copy_file
from core.media import stage_media


def snapshot_sources(manifest, workspace, destination):
    """Bind copied module inputs to the recipe's pinned files/archives."""
    workspace, destination = Path(workspace).resolve(), Path(destination)
    inputs = []
    destination.mkdir(parents=True, exist_ok=True)
    for module in manifest.modules:
        if module.type == "files":
            inputs.extend((m["source"], m.get("sha256")) for m in module.mappings if "source" in m)
        elif module.type == "registry" and module.file:
            inputs.append((module.file, module.sha256))
    for name, declared_hash in inputs:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise DesktopError("desktop inputs must be relative workspace paths")
        source, copied = workspace / relative, destination / relative
        if copied.exists():
            continue
        if source.is_symlink():
            raise DesktopError("desktop source cannot be a symlink")
        copied.parent.mkdir(parents=True, exist_ok=True)
        if source.is_file():
            pins = [s.sha256 for s in manifest.sources if s.path == name and s.sha256]
            expected = declared_hash or (pins[0] if pins else None)
            if not expected:
                raise DesktopError(f"desktop file source needs a checksum: {name}")
            shutil.copyfile(source, copied)
            if hashlib.sha256(copied.read_bytes()).hexdigest() != expected:
                raise DesktopError(f"copied desktop source hash mismatch: {name}")
        elif source.is_dir():
            receipt_path = source.parent / "metadata/media-stage.json"
            if receipt_path.is_symlink() or not receipt_path.is_file():
                raise DesktopError(f"directory input needs Cage media staging from a pinned archive: {name}")
            receipt = json.loads(receipt_path.read_text())
            matches = [s for s in manifest.sources if s.sha256 == receipt.get("sourceSha256") and s.path]
            if len(matches) != 1:
                raise DesktopError(f"staged directory has no unique pinned archive: {name}")
            archive = workspace / matches[0].path
            if archive.is_symlink() or hashlib.sha256(archive.read_bytes()).hexdigest() != matches[0].sha256:
                raise DesktopError("staged archive hash mismatch")
            with tempfile.TemporaryDirectory() as td:
                expected = stage_media(archive, name="verified", workspace=Path(td))
                inventory = inventory_tree(Path(expected["stagedPath"]))
                shutil.copytree(source, copied, symlinks=True)
                verify_inventory(copied, inventory)
        else:
            raise DesktopError(f"missing desktop source: {name}")
    return destination


def run_flatpak(arguments, *, store, timeout=1200):
    print("[cage desktop] flatpak " + arguments[0], file=sys.stderr, flush=True)
    environment = {**os.environ, "FLATPAK_USER_DIR": str(Path(store).resolve())}
    try:
        process = subprocess.Popen(["flatpak", *arguments], env=environment, text=True,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            output, _ = process.communicate(timeout=15)
            raise DesktopError(f"flatpak {arguments[0]} timed out after {timeout}s:\n{output[-12000:]}")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DesktopError(f"Flatpak command failed: {exc}") from exc
    if process.returncode:
        raise DesktopError(f"flatpak {arguments[0]} failed ({process.returncode}):\n{output[-12000:]}")
    return output.strip()


def ensure_target(target, store, *, offline=False):
    if platform.system().lower() != target["os"]:
        raise DesktopError(f"desktop target requires {target['os']}; this host is {platform.system()}")
    if platform.machine() != target["architecture"]:
        raise DesktopError(f"desktop target requires {target['architecture']}; this host is {platform.machine()}; use an appropriate build runner")
    commits = ensure_flatpak_refs(target, store, offline=offline)
    if target.get("base"):
        actual_runtime = run_flatpak(["info", "--user", "--show-runtime", target["base"]], store=store)
        if actual_runtime != f"{target['platform']}/{target['architecture']}/{target['branch']}":
            raise DesktopError("Wine base uses a different Freedesktop platform")
    else:
        from runtime.arm64ec import materialize_payload
        materialize_payload(Path(store) / "arm64ec")
    return commits


def ensure_flatpak_refs(target, store, *, offline=False):
    """Acquire the pinned Flatpak refs without preparing a Wine payload."""
    if not offline:
        run_flatpak(["remote-add", "--user", "--if-not-exists", target["remote"], target["remoteUrl"]], store=store)
    commits = {}
    references = [
        ("runtime", target["platform"], target["branch"], target["platformCommit"]),
        ("runtime", target["sdk"], target["branch"], target["sdkCommit"]),
    ]
    if target.get("base"):
        references.append(("app", target["base"], target["baseBranch"], target["baseCommit"]))
    for kind, name, branch, commit in references:
        ref = f"{kind}/{name}/{target['architecture']}/{branch}"
        transport = []
        try:
            installed = run_flatpak(["info", "--user", "--show-commit", ref], store=store)
        except DesktopError:
            if offline:
                raise DesktopError(f"offline desktop runtime is missing: {ref}@{commit}") from None
            install = ["install", "--user", "--noninteractive", "--assumeyes", "--no-related", target["remote"], ref]
            try:
                run_flatpak(install, store=store)
            except DesktopError as exc:
                # Flathub can serve the ARM SDK commit and objects while its
                # static delta returns 503. Change transport once, then still
                # enforce the same remote signature and pinned commit below.
                if (target["remote"] != "flathub"
                        or ref != "runtime/org.freedesktop.Sdk/aarch64/26.08"
                        or "Server returned HTTP 503" not in str(exc)):
                    raise
                print(f"[cage desktop] {exc}\nRetrying the ARM SDK install without static deltas", file=sys.stderr)
                transport = ["--no-static-deltas"]
                run_flatpak(["install", *transport, *install[1:]], store=store)
            installed = run_flatpak(["info", "--user", "--show-commit", ref], store=store)
        if installed != commit:
            if offline:
                raise DesktopError(f"offline desktop runtime commit mismatch: {ref}@{commit}")
            run_flatpak(["update", *transport, "--user", "--noninteractive", "--assumeyes", "--no-related",
                         f"--commit={commit}", ref], store=store)
        actual = run_flatpak(["info", "--user", "--show-commit", ref], store=store)
        if actual != commit:
            raise DesktopError(f"runtime identity mismatch for {ref}")
        commits[ref] = actual
    return commits


def initialize_flatpak(build_dir, app_id, target, store):
    base = [f"--base={target['base']}", f"--base-version={target['baseBranch']}"] if target.get("base") else []
    run_flatpak(["build-init", f"--arch={target['architecture']}", *base, str(build_dir), app_id,
                 target["sdk"], target["platform"], target["branch"]], store=store)
    if target.get("payload") == "rpm":
        from runtime.arm64ec import materialize_payload
        shutil.copytree(materialize_payload(Path(store) / "arm64ec"), Path(build_dir) / "files", symlinks=True, dirs_exist_ok=True, copy_function=copy_file)
    # New application policy: never inherit the Wine base application's permissions.
    (Path(build_dir) / "metadata").write_text(
        f"[Application]\nname={app_id}\nruntime={target['platform']}/{target['architecture']}/{target['branch']}\n"
        f"sdk={target['sdk']}/{target['architecture']}/{target['branch']}\n")
    for directory in ("share/applications", "share/metainfo", "share/appdata"):
        path = Path(build_dir) / "files" / directory
        if path.exists():
            shutil.rmtree(path)


def build_flatpak_bundle(manifest, output, *, workspace, store, timeout=900, mono_inputs=None,
                         mono_feed=None, format="flatpak", foundation_cache=None, dependency_lock=None):
    options = dict(workspace=workspace, store=store, timeout=timeout, mono_inputs=mono_inputs,
                   mono_feed=mono_feed, format=format, foundation_cache=foundation_cache,
                   dependency_lock=dependency_lock)
    if mono_inputs is None:
        return _build_flatpak_bundle(manifest, output, **options)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    # Keep the readonly /app inputs outside the separately writable bundle mount.
    with tempfile.TemporaryDirectory(prefix=".cage-desktop-mono-", dir=output) as scratch:
        return _build_flatpak_bundle(manifest, output, private=Path(scratch), **options)


def _build_flatpak_bundle(manifest, output, *, workspace, store, timeout, mono_inputs, mono_feed,
                          format, foundation_cache, private=None, dependency_lock=None):
    mono = mono_inputs is not None
    target = validate_desktop_recipe(manifest, mono=mono, locked_dependencies=dependency_lock is not None)
    integrity = verify_manifest_sources(manifest, workspace=workspace)
    policy = audit_manifest_sources(manifest, workspace=workspace)
    if not integrity["valid"] or not policy["valid"]:
        raise DesktopError("source preflight failed: " + "; ".join([*integrity["errors"], *policy["errors"]]))
    if (not manifest.sources and not mono) or any(not source.sha256 for source in manifest.sources):
        raise DesktopError("desktop builds require checksum-pinned source declarations")
    commits = ensure_target(target, store, offline=True) if mono or dependency_lock else ensure_target(target, store)
    bundle = create_bundle(manifest, Path(output), dry_run=False)
    # A build marker is written before execution so container paths fail closed,
    # including after failed/partial desktop builds.
    (bundle / "metadata/execution-target.json").write_text(json.dumps(target, indent=2) + "\n")
    build_dir = private / "application" if mono else bundle / "build/flatpak"
    try:
        inputs = bundle / "build/inputs"
        if dependency_lock:
            from builder.dependency_lock import staged_inputs
            with staged_inputs(workspace, dependency_lock["inputs"]) as staged:
                shutil.copytree(staged, inputs)
            (bundle / "metadata/dependency-lock.json").write_text(json.dumps({
                "lockSha256": dependency_lock["lockSha256"], "format": format,
                "target": target, "commits": commits,
            }, indent=2) + "\n")
        else:
            snapshot_sources(manifest, workspace, inputs)
        initialize_flatpak(build_dir, manifest.desktop["id"], target, store)
        if target['graphics'] == 'wayland':
            from runtime.desktop_launch import verify_wayland_driver
            verify_wayland_driver(build_dir/'files/bin/wine', target)
    except (DesktopError, OSError, ValueError) as exc:
        update_bundle_execution_metadata(bundle, state="build-failed", runnable=False,
                                         has_default_launch=True, error=str(exc), log_excerpt=str(exc))
        raise
    for name, payload in (("source-integrity", integrity), ("source-policy", policy)):
        (bundle / f"metadata/{name}.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
    script = generate_build_script(manifest, settle_prefix=True) if not mono else None
    # Same operations, same /opt/cage and /workspace contract; only execution adapts.
    args = ["build", "--die-with-parent", "--unshare=network", "--share=ipc", "--socket=x11", "--env=WINEARCH=win64",
            "--env=WINEPREFIX=/tmp/cage-build-prefix",
            "--env=WINEDEBUG=-all", f"--bind-mount=/opt/cage={bundle}",
            f"--bind-mount=/workspace={inputs}"]
    if dependency_lock:
        # Installers may write the disposable prefix and logs, but not the
        # copy of the admitted runtime under /app.
        args.append("--readonly")
    try:
        evidence = {"commits": commits}
        if mono:
            from builder.desktop_mono import native_plan, render, stage_feed, stage_seed
            from foundations.desktop_cache import ensure
            from foundations.desktop_mono import native_construction
            material = build_dir / "files/share/cage-build-inputs"
            material.mkdir(parents=True)
            verified = stage_feed(manifest, mono_feed, material / "feed")
            seed, foundation, cache_metrics = ensure(foundation_cache or private / "foundation-cache",
                                                    target, format, store=store, inputs=mono_inputs,
                                                    commits=commits, timeout=timeout)
            files = stage_seed(seed, foundation, material / "seed")
            plan = native_plan(manifest, files=files, seed="/app/share/cage-build-inputs/seed",
                               feed="/app/share/cage-build-inputs/feed")
            script = render(plan)
            (bundle / "build/build-plan.json").write_text(json.dumps({"phases": plan}, indent=2) + "\n")
            from artifact.graph import build_execution_graph
            (bundle / "metadata/graph.json").write_text(
                json.dumps(build_execution_graph(manifest, phase_plan=plan), indent=2) + "\n"
            )
            feed_receipt = bundle / "metadata/chocolatey-verified-inputs.json"
            feed_receipt.write_text(json.dumps(verified, indent=2) + "\n")
            seed_receipt = bundle / "metadata/native-mono-seed.json"
            seed_receipt.write_text(json.dumps(foundation, sort_keys=True) + "\n")
            evidence["foundation"] = {
                "construction": {**native_construction(target, format),
                                 "constructionSha256": foundation["constructionSha256"]},
                "seedDigest": foundation["seedDigest"],
                "producerReceiptSha256": hashlib.sha256(seed_receipt.read_bytes()).hexdigest(),
                "feedSha256": hashlib.sha256(feed_receipt.read_bytes()).hexdigest(),
            }
            args.extend(["--readonly", "--env=PATH=/app/bin:/usr/bin"])
        args.append(str(build_dir))
        (bundle / "build/run.sh").write_text(script)
        version = run_flatpak([*args, "/app/bin/wine", "--version"], store=store)
        if mono:
            version = "\n".join(line for line in version.splitlines() if not line.startswith("F: "))
        if version != target["wineVersionOutput"]:
            raise DesktopError(f"Wine version mismatch: {version}")
        wrapper = "trap 'wineserver -k || true' EXIT; bash /opt/cage/build/run.sh"
        log = run_flatpak([*args, "bash", "-c", wrapper], store=store, timeout=timeout)
        if mono:
            from builder.executor import _write_host_chocolatey_package_evidence
            if not _write_host_chocolatey_package_evidence(manifest, bundle, verified):
                raise DesktopError("native Mono package evidence does not match the verified offline feed")
            evidence["foundation"]["packageEvidenceSha256"] = hashlib.sha256(
                (bundle / "metadata/chocolatey-package-evidence.json").read_bytes()).hexdigest()
        (bundle / "logs/build.log").write_text(log + "\n")
        # Confirm the base identity did not change while build-init copied its files.
        if mono or dependency_lock:
            if ensure_target(target, store, offline=True) != commits:
                raise DesktopError("pinned desktop runtime changed during application build")
        elif target.get("base") and run_flatpak(["info", "--user", "--show-commit", target["base"]], store=store) != target["baseCommit"]:
            raise DesktopError("Wine base changed during build")
        if dependency_lock:
            from builder.dependency_lock import observed_dependencies
            update_bundle_execution_metadata(bundle, state="build-passed", runnable=False, materialized_prefix=True,
                                             has_default_launch=True, exit_code=0, log_excerpt=log[-4000:])
            receipt = observed_dependencies(bundle, dependency_lock["events"], dependency_lock["lockSha256"])
            dependency_receipt = bundle / "metadata/dependency-construction.json"
            dependency_receipt.write_text(json.dumps(receipt, indent=2) + "\n")
            evidence["dependencyLock"] = {
                "format": format, "lockSha256": dependency_lock["lockSha256"],
                "constructionSha256": hashlib.sha256(dependency_receipt.read_bytes()).hexdigest(),
            }
        seal_desktop_bundle(bundle, target, {**evidence, "wineVersion": version})
        update_bundle_execution_metadata(bundle, state="runnable", runnable=True, materialized_prefix=True,
                                         has_default_launch=True, exit_code=0, log_excerpt=log[-4000:])
        provenance = json.loads((bundle / "metadata/provenance.json").read_text())
        provenance.update(builder="cage-flatpak-target", executionTarget=target,
                          recipeRuntime=provenance.get("runtime"),
                          runtime=json.loads((bundle / "runtime/runtime.json").read_text()),
                          notes=["Built by the existing ordered pipeline under the pinned desktop target; OCI binding describes recipe intent only."])
        (bundle / "metadata/provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
        verification = verify_bundle(bundle)
        if not verification["valid"] or (mono and not verification["runnable"]):
            raise DesktopError("desktop build failed existing bundle verification")
    except (DesktopError, OSError, ValueError) as exc:
        (bundle / "logs/build.log").write_text(str(exc) + "\n")
        update_bundle_execution_metadata(bundle, state="build-failed", runnable=False,
                                         has_default_launch=True, error=str(exc), log_excerpt=str(exc))
        raise
    result = {"schemaVersion": "cage.desktop-build-result/v0", "success": True, "bundle": str(bundle), "target": target}
    if mono:
        result["foundation"] = cache_metrics
    return result
