"""Flatpak target adapter for the existing ordered Cage build pipeline."""
from __future__ import annotations

from contextlib import ExitStack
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

from artifact.bundle import begin_bundle, record_bundle_plan, update_bundle_execution_metadata
from artifact.desktop import seal_desktop_bundle, validate_desktop_recipe
from artifact.inspection import verify_bundle
from builder.pipeline import compile_build_script
from builder.desktop_construction import preflight_sources, snapshot_sources
from runtime.desktop_launch import DesktopError, copy_file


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
    from runtime.catalog import host_architecture
    if host_architecture(platform.machine()) != target["architecture"]:
        raise DesktopError(f"desktop target requires {target['architecture']}; this host is {platform.machine()}; use an appropriate build runner")
    commits = ensure_flatpak_refs(target, store, offline=offline)
    if target.get("base"):
        base = f"app/{target['base']}/{target['architecture']}/{target['baseBranch']}"
        actual_runtime = run_flatpak(["info", "--user", "--show-runtime", base], store=store)
        if actual_runtime != f"{target['platform']}/{target['architecture']}/{target['branch']}":
            raise DesktopError("Wine base uses a different Freedesktop platform")
    else:
        from runtime.arm64ec import materialize_payload
        materialize_payload(Path(store) / "arm64ec")
    return commits


def _ensure_ref(remote, ref, commit, store, offline):
    def info(field):
        return run_flatpak(["info", "--user", "--show-" + field, ref], store=store)

    transport = []
    try:
        installed = info("commit")
    except DesktopError:
        if offline:
            raise DesktopError("offline desktop runtime is missing") from None
        install = ["install", "--user", "--noninteractive", "--assumeyes", "--no-related", remote, ref]
        try:
            run_flatpak(install, store=store)
        except DesktopError as exc:
            # The ARM SDK static delta can return 503 while signed objects
            # remain available. Retry only the transport, never the pin.
            if (remote != "flathub" or ref != "runtime/org.freedesktop.Sdk/aarch64/26.08"
                    or "Server returned HTTP 503" not in str(exc)):
                raise
            print(f"[cage desktop] {exc}\nRetrying the ARM SDK install without static deltas", file=sys.stderr)
            transport = ["--no-static-deltas"]
            run_flatpak(["install", *transport, *install[1:]], store=store)
        installed = info("commit")
    # A native update uses the installed origin, even when a different remote
    # supplied the same ref. Verify it before updating and after deployment.
    if installed != commit:
        if offline:
            raise DesktopError(f"offline desktop runtime commit mismatch: found {installed}")
        if info("origin") != remote:
            raise DesktopError("refused to update a different Flatpak origin")
        run_flatpak(["update", *transport, "--user", "--noninteractive", "--assumeyes", "--no-related",
                     f"--commit={commit}", ref], store=store)
    origin, installed = info("origin"), info("commit")
    if origin != remote or installed != commit:
        raise DesktopError(f"runtime identity mismatch: found origin {origin} at {installed}")
    return installed


def ensure_flatpak_refs(target, store, *, offline=False):
    """Acquire the pinned Flatpak refs without preparing a Wine payload."""
    remote = target["remote"]
    if not offline:
        run_flatpak(["remote-add", "--user", "--if-not-exists", remote, target["remoteUrl"]], store=store)
    # --if-not-exists does not validate a preconfigured remote. Leave it
    # untouched and require both Flatpak signature checks and exact pins.
    remotes = run_flatpak(["remotes", "--user", "--show-disabled", "--columns=name,url,options"], store=store)
    rows = (line.split(None, 2) for line in remotes.splitlines())
    matches = [row for row in rows if row and row[0] == remote]
    if len(matches) != 1 or len(matches[0]) < 2 or "no-gpg-verify" in matches[0][-1]:
        raise DesktopError(f"required signed Flatpak remote is missing or unverified: {remote}")
    url = matches[0][1].rstrip("/")
    if remote == "flathub" and url not in ("https://dl.flathub.org/repo", "https://flathub.org/repo"):
        raise DesktopError("unexpected Flathub URL in build store; local remote configuration retained")
    commits = {}
    references = [
        ("runtime", target["platform"], target["branch"], target["platformCommit"]),
        ("runtime", target["sdk"], target["branch"], target["sdkCommit"]),
    ]
    if target.get("base"):
        references.append(("app", target["base"], target["baseBranch"], target["baseCommit"]))
    for kind, name, branch, commit in references:
        ref = f"{kind}/{name}/{target['architecture']}/{branch}"
        try:
            commits[ref] = _ensure_ref(remote, ref, commit, store, offline)
        except DesktopError as exc:
            raise DesktopError(f"required Flatpak deployment {remote}:{ref}@{commit}: {exc}") from exc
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


def _wine_graphics_names(wine):
    for dll in wine.glob("*-windows/wine-*.dll"):
        name = dll.name.removeprefix("wine-")
        if name.startswith("d3d") or name == "dxgi.dll":
            copy_file(dll, dll.with_name(name))


def eager_target(manifest, format, *, mono=False, locked_dependencies=False):
    """Check managed intent before touching inputs. Shared builds have a separate compiler."""
    manifest = manifest.for_target()
    manifest.require_standard_installers()
    if manifest.schema_version == "cage.app/v1":
        from core.capabilities import compile_capabilities, require_supported
        require_supported(compile_capabilities(manifest, format))
    return validate_desktop_recipe(manifest, mono=mono, locked_dependencies=locked_dependencies)


def build_flatpak_bundle(manifest, output, *, workspace, store, timeout=900, mono_inputs=None,
                         mono_feed=None, format="flatpak", foundation_cache=None, dependency_lock=None, module_cache_dir=None):
    manifest = manifest.for_target()
    target = eager_target(manifest, format, mono=mono_inputs is not None, locked_dependencies=dependency_lock is not None)
    options = dict(target=target, workspace=workspace, store=store, timeout=timeout, mono_inputs=mono_inputs,
                   mono_feed=mono_feed, format=format, foundation_cache=foundation_cache,
                   dependency_lock=dependency_lock, module_cache_dir=module_cache_dir)
    if mono_inputs is None:
        return _build_flatpak_bundle(manifest, output, **options)
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    # Keep the readonly /app inputs outside the separately writable bundle mount.
    with tempfile.TemporaryDirectory(prefix=".cage-desktop-mono-", dir=output) as scratch:
        return _build_flatpak_bundle(manifest, output, private=Path(scratch), **options)


def _build_flatpak_bundle(manifest, output, *, workspace, store, timeout, mono_inputs, mono_feed,
                          format, foundation_cache, target, private=None, dependency_lock=None, module_cache_dir=None):
    from artifact.icons import publisher_source
    from dataclasses import replace

    mono = mono_inputs is not None
    artwork = publisher_source(manifest, workspace)
    if artwork is not None:
        spec = dict(manifest.desktop["icon"], sha256=hashlib.sha256(artwork).hexdigest())
        manifest = replace(manifest, desktop=dict(manifest.desktop, icon=spec))
    integrity, policy = preflight_sources(manifest, workspace, mono=mono)
    commits = ensure_target(target, store, offline=mono or bool(dependency_lock))
    bundle, runtime = begin_bundle(manifest, Path(output), dry_run=False)
    # A build marker is written before execution so container paths fail closed,
    # including after failed/partial desktop builds.
    (bundle / "metadata/execution-target.json").write_text(json.dumps(target, indent=2) + "\n")
    build_dir = private / "application" if private is not None else bundle / "build/flatpak"
    provenance = None
    try:
        if not mono:
            plan, script = compile_build_script(manifest, settle_prefix=True)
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
        if target.get("payload") == "rpm":
            # The extracted RPM lacks the alternatives links set up by RPM
            # installation. Let wineboot seed Wine's own DLLs under both names.
            from runtime.arm64ec import WINE_DLL_DIRECTORY
            _wine_graphics_names(build_dir / "files" / WINE_DLL_DIRECTORY)
        if target['graphics'] == 'wayland':
            from runtime.desktop_launch import verify_wayland_driver
            verify_wayland_driver(build_dir/'files/bin/wine', target)
        for name, payload in (("source-integrity", integrity), ("source-policy", policy)):
            (bundle / f"metadata/{name}.json").write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        # Same operations, same /opt/cage and /workspace contract; only execution adapts.
        args = ["build", "--die-with-parent", "--unshare=network", "--share=ipc", "--socket=x11", "--env=WINEARCH=win64",
                "--env=WINEPREFIX=/tmp/cage-build-prefix",
                "--env=WINEDEBUG=-all", f"--bind-mount=/opt/cage={bundle}",
                f"--bind-mount=/workspace={inputs}"]
        if dependency_lock:
            # Installers may write the disposable prefix and logs, but not the
            # copy of the admitted runtime under /app.
            args.append("--readonly")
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
        provenance = record_bundle_plan(bundle, manifest, runtime, plan, dry_run=False)
        args.append(str(build_dir))
        (bundle / "build/run.sh").write_text(script)
        version = run_flatpak([*args, "/app/bin/wine", "--version"], store=store)
        if mono:
            version = "\n".join(line for line in version.splitlines() if not line.startswith("F: "))
        if version != target["wineVersionOutput"]:
            raise DesktopError(f"Wine version mismatch: {version}")
        wrapper = "trap 'wineserver -k || true' EXIT; bash /opt/cage/build/run.sh"
        from core.modules import direct3d
        translators = direct3d.requested(manifest)
        with ExitStack() as stack:
            if translators:
                from builder.direct3d import stage, verify_install
                stage_dir = stack.enter_context(tempfile.TemporaryDirectory(prefix="cage-direct3d-"))
                stage(manifest, Path(stage_dir), module_cache_dir)
                args.insert(-1, f"--bind-mount={direct3d.MOUNT}={stage_dir}")
            log = run_flatpak([*args, "bash", "-c", wrapper], store=store, timeout=timeout)
        if translators:
            verify_install(manifest, bundle / "prefix")
        if mono:
            from builder.executor import _write_host_chocolatey_package_evidence
            if not _write_host_chocolatey_package_evidence(manifest, bundle, verified):
                raise DesktopError("native Mono package evidence does not match the verified offline feed")
            evidence["foundation"]["packageEvidenceSha256"] = hashlib.sha256(
                (bundle / "metadata/chocolatey-package-evidence.json").read_bytes()).hexdigest()
        (bundle / "logs/build.log").write_text(log + "\n")
        # The same platform, SDK and base must still be deployed at sealing.
        if ensure_target(target, store, offline=True) != commits:
            raise DesktopError("pinned desktop runtime changed during application build")
        if dependency_lock:
            from builder.dependency_lock import observed_dependencies
            update_bundle_execution_metadata(bundle, state="build-passed", runnable=False, materialized_prefix=True,
                                             has_default_launch=True, exit_code=0, log_excerpt=log[-4000:])
            receipt = observed_dependencies(bundle, dependency_lock["events"], dependency_lock["lockSha256"], manifest)
            dependency_receipt = bundle / "metadata/dependency-construction.json"
            dependency_receipt.write_text(json.dumps(receipt, indent=2) + "\n")
            evidence["dependencyLock"] = {
                "format": format, "lockSha256": dependency_lock["lockSha256"],
                "constructionSha256": hashlib.sha256(dependency_receipt.read_bytes()).hexdigest(),
            }
        if artwork is not None:
            with (bundle / "metadata/icon-source").open("xb") as output_icon:
                output_icon.write(artwork)
        seal_desktop_bundle(bundle, target, {**evidence, "wineVersion": version})
        update_bundle_execution_metadata(bundle, state="runnable", runnable=True, materialized_prefix=True,
                                         has_default_launch=True, exit_code=0, log_excerpt=log[-4000:])
        provenance.update(builder="cage-flatpak-target", executionTarget=target,
                          recipeRuntime=runtime,
                          runtime=json.loads((bundle / "runtime/runtime.json").read_text()),
                          notes=["Built by the existing ordered pipeline under the pinned desktop target; OCI binding describes recipe intent only."])
        (bundle / "metadata/provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
        verification = verify_bundle(bundle)
        if not verification["valid"] or ((mono or manifest.runtime_target) and not verification["runnable"]):
            raise DesktopError("desktop build failed existing bundle verification")
        from artifact.revisions import record_build
        revision = record_build(bundle, manifest)
    except (DesktopError, OSError, ValueError) as exc:
        if provenance is None:
            # Preparation failed before any executable plan was recorded.
            record_bundle_plan(bundle, manifest, runtime, [], dry_run=False)
        (bundle / "logs/build.log").write_text(str(exc) + "\n")
        update_bundle_execution_metadata(bundle, state="build-failed", runnable=False,
                                         has_default_launch=True, error=str(exc), log_excerpt=str(exc))
        raise
    result = {**revision, "schemaVersion": "cage.desktop-build-result/v0", "success": True, "bundle": str(bundle), "target": target}
    if mono:
        result["foundation"] = cache_metrics
    return result
