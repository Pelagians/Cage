"""Plan and execute Cage bundles with catalog runtime images.

`cage run` consumes a verified execution bundle rather than the original
manifest. The bundle's metadata/graph.json is the source of truth for the
runtime image, launch command, graphics mode contract, and exact-runtime
policy.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import shutil
import socket
import stat
import subprocess
import tempfile
import uuid
from contextlib import ExitStack
from pathlib import Path
from typing import Any

from artifact.inspection import verify_bundle_with_native_plan
from container.manager import normalize_engine
from core.compatibility import compatibility_environment
from core.windows_paths import split_path, validate_component
from runtime.task_status import STATUS_MOUNT, cancel_container, read_status, wrap_script

RUN_PLAN_SCHEMA_VERSION = "cage.run-plan/v0"
RUN_RESULT_SCHEMA_VERSION = "cage.run-result/v0"
BUNDLE_MOUNT = "/opt/cage/bundle"
PREFIX_COPY = "/tmp/cage-prefix"
FILE_INPUT_MOUNT_ROOT = "/mnt/cage-inputs"
SUPPORTED_GRAPHICS = {"headless", "selkies", "desktop"}
SUPPORTED_NETWORK_MODES = {"none", "bridge", "host"}
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class RunError(RuntimeError):
    """Raised when a bundle cannot be planned or launched."""


def build_run_plan(
    bundle_path: Path | str,
    *,
    graphics: str | None = None,
    renderer: str | None = None,
    allow_gpu: bool = False,
    engine: str | None = None,
    selkies_port: int = 3001,
    container_name: str | None = None,
    entrypoint: str | None = None,
    files: list[Path | str] | None = None,
    network: str | None = None,
    allow_non_runnable: bool = False,
    state_dir: Path | str | None = None,
    writable_files: bool = False,
    state_action: str | None = None,
    bounded: bool = False,
    receipt: str | None = None,
    receipt_sha256: str | None = None,
    receipt_output: Path | str | None = None,
) -> dict[str, Any]:
    """Return a deterministic container run plan for a verified bundle."""
    bundle = Path(bundle_path)
    if any((bundle / name).exists() or (bundle / name).is_symlink()
           for name in ("metadata/execution-target.json", "metadata/desktop-build.json")):
        raise RunError("desktop-target bundles require their exported desktop runtime; rebuild normally for container execution")
    verification, native_plan = verify_bundle_with_native_plan(bundle)
    if not verification.get("valid"):
        raise RunError("invalid Cage bundle: " + _verification_error_text(verification))
    from runtime.catalog import execution_error

    graph = _load_json(bundle / "metadata" / "graph.json")
    runtime = dict(graph.get("runnerRuntime") or {})
    if error := execution_error(runtime):
        raise RunError(error)
    if not verification.get("runnable") and not allow_non_runnable:
        status = dict(verification.get("status") or {})
        classification = verification.get("classification") or "unknown"
        state = status.get("state", "unknown")
        raise RunError(
            "Cage bundle is structurally valid but not runnable "
            f"(classification={classification}, state={state}, "
            f"runnable={status.get('runnable')})"
        )

    if _load_json(bundle/'manifest.cage.json').get('schemaVersion') == 'cage.app/v1':
        raise RunError('v1 requires a verified managed release; export and use cage release install/run')
    launch = dict(graph.get("launch") or {})
    suite_entrypoints = list(graph.get("entrypoints") or [])
    file_associations = list(graph.get("fileAssociations") or [])
    selected_entrypoint, launch = _select_launch(launch, suite_entrypoints, entrypoint)
    selected_engine = normalize_engine(engine) if engine else _find_engine()
    graphics_contract = dict(graph.get("graphics") or {})
    compatibility_policy = dict((graph.get("compatibility") or {}).get("requestedPolicy") or {})
    compatibility_env = compatibility_environment(compatibility_policy)

    mode = graphics or str(graphics_contract.get("defaultMode") or "headless")
    supported_modes = list(graphics_contract.get("supportedModes") or [])
    if mode not in SUPPORTED_GRAPHICS:
        allowed = ", ".join(sorted(SUPPORTED_GRAPHICS))
        raise RunError(f"graphics mode {mode!r} must be one of: {allowed}")
    if mode not in supported_modes:
        raise RunError(
            f"graphics mode {mode!r} is not supported by bundle graph "
            f"(supported: {', '.join(supported_modes) or 'none'})"
        )

    session_contract = str(runtime.get("sessionContract") or "")
    if session_contract not in {"cage.selkies-wayland/v1", "cage.native-wine/v1"}:
        raise RunError(
            "runtime image is not qualified as a universal Selkies Cage image "
            f"(sessionContract={session_contract or 'missing'}); publish and pin one producer-owned "
            "image with sessionContract=cage.selkies-wayland/v1"
        )
    disposable_wine = not state_dir and session_contract == "cage.selkies-wayland/v1" and runtime.get("launcher") == "wine"
    file_arguments = _file_arguments(files or [], engine=selected_engine, writable=writable_files,
                                     mapped_drive=disposable_wine)

    graph_network = runtime.get("network", "none")
    selected_network = network if network is not None else graph_network
    if isinstance(selkies_port, bool) or not isinstance(selkies_port, int) or not 1 <= selkies_port <= 65535:
        raise RunError("selkies port must be between 1 and 65535")
    _validate_network_mode(selected_network)
    _validate_graphics_network(mode, selected_network)

    if state_action and (state_action not in {"update", "rollback", "state-info", "migrate", "rollback-repair"} or not state_dir):
        raise RunError("state actions require --state-dir and update, rollback, state-info or migrate")
    base_image = _runtime_image(runtime)
    if session_contract == "cage.native-wine/v1":
        if mode == "selkies":
            raise RunError("ARM64EC Selkies is not qualified")
        default_alias = (len(suite_entrypoints) == 1 and all(
            suite_entrypoints[0].get(key, fallback) == launch.get(target, fallback)
            for key, target, fallback in (('executable', 'entrypoint', None), ('args', 'args', []),
                                           ('env', 'env', {}), ('workingDirectory', 'workingDirectory', None))))
        if entrypoint is not None or (suite_entrypoints or file_associations) and not default_alias:
            raise RunError("ARM64EC initial runtime supports the default entrypoint only")

    from artifact.linux_state import declared_outputs, linux_state_identity
    planned = not verification.get("runnable") and (verification.get("status") or {}).get("state") == "planned"
    pending_linux_outputs = declared_outputs(bundle) if planned else []
    derived_identity = None if planned else linux_state_identity(bundle, base_image)
    derived_image = (derived_identity + ("-selkies" if (graphics or str((graph.get("graphics") or {}).get("defaultMode") or "headless")) == "selkies" else "-headless")) if derived_identity else None
    image = derived_image or base_image
    launch_command = _launch_command(runtime, launch, [item["winePath"] for item in file_arguments])
    windows_working_dir = launch.get("workingDirectory") if disposable_wine else None
    if windows_working_dir:
        try:
            drive, _ = split_path(windows_working_dir)
            if drive != "C":
                raise ValueError("runtime working directory must be on the prefix's C: drive")
        except ValueError as error:
            raise RunError(str(error)) from error
    receipt_plan = None
    if any(value is not None for value in (receipt, receipt_sha256, receipt_output)):
        from runtime.receipts import validate_path, validate_destination
        if not receipt or not receipt_output or not re.fullmatch(r"[0-9a-f]{64}", receipt_sha256 or ""):
            raise RunError("receipt, receipt-sha256 and receipt-output must be specified together")
        if state_dir or mode == "desktop" or session_contract != "cage.selkies-wayland/v1":
            raise RunError("receipt capture requires a disposable universal headless or Selkies prefix")
        destination = Path(os.path.abspath(receipt_output))
        try:
            validate_path(receipt)
            validate_destination(destination, bundle)
        except ValueError as error:
            raise RunError(str(error)) from error
        receipt_plan = {"path": receipt, "sha256": receipt_sha256, "output": str(destination)}
    script = _launch_script(
        mode,
        launch,
        launch_command,
        compatibility_env,
        receipt=receipt_plan,
        input_mapping=disposable_wine and bool(file_arguments),
        managed_prefix=bool(state_dir and session_contract != "cage.native-wine/v1"),
        windows_working_dir=windows_working_dir,
    )
    if verification.get("runnable") and (session_contract == "cage.native-wine/v1") != (native_plan is not None):
        raise RunError("native runtime changed after bundle verification")
    if native_plan is not None:
        from runtime.arm64ec import native_command
        script = native_command(native_plan, [item["containerPath"] for item in file_arguments], state_action)
    lifecycle_mounts = []
    if state_dir and session_contract != "cage.native-wine/v1":
        from runtime.container_state import managed_plan
        from runtime.desktop_launch import DesktopError
        try:
            managed = managed_plan(bundle, image)
        except DesktopError as exc:
            raise RunError(str(exc)) from exc
        encoded_plan = base64.b64encode(json.dumps(managed).encode()).decode()
        encoded_script = base64.b64encode(script.encode()).decode()
        script = ('exec /usr/bin/python3 -I /opt/cage-lifecycle/container_state.py --plan-b64 '
                  + shlex.quote(encoded_plan) + ' ' + shlex.quote(encoded_script) + '\n')
        lifecycle_mounts.append(_volume_mount(Path(__file__).parent, "/opt/cage-lifecycle",
                                            engine=selected_engine, read_only=True))
    if mode == 'desktop' and session_contract != 'cage.native-wine/v1' and not lifecycle_mounts:
        lifecycle_mounts.append(_volume_mount(Path(__file__).parent, '/opt/cage-lifecycle',
                                            engine=selected_engine, read_only=True))
    wine_graphics = str(graphics_contract.get("wineGraphics") or "xwayland")
    if mode == "headless" and wine_graphics == "wayland":
        raise RunError("native Wine Wayland requires graphics selkies")
    nodes = []
    if allow_gpu or renderer is not None:
        from runtime.desktop_launch import renderer_mode
        if mode != "desktop" or state_action == "state-info" or type(allow_gpu) is not bool:
            raise RunError("renderer selection requires a local desktop launch")
        if allow_gpu and (selected_engine != "podman" or os.environ.get("CONTAINER_HOST")
                          or os.environ.get("CONTAINER_CONNECTION") or os.getuid() == 0):
            raise RunError("GPU access requires local rootless Podman")
        renderer = renderer_mode("auto" if renderer is None else renderer)
        if renderer == "hardware" and not allow_gpu:
            raise RunError("hardware rendering requires --allow-gpu")
        from core.capabilities import check_graphics_environment
        check_graphics_environment({**(runtime.get("environment") or {}), **compatibility_env, **launch.get("env", {})})
        if allow_gpu and renderer != "software":
            nodes = render_nodes()
            if not nodes and renderer == "hardware":
                raise RunError("no accessible DRM render node; check device access")
        # Older sealed ARM bundles carry their own launcher. Check GLX after
        # container_init drops privileges, without replacing that launcher.
        if session_contract == "cage.native-wine/v1":
            if native_plan is not None:
                check_graphics_environment(native_plan["environment"])
            helper = Path(__file__).with_name("desktop_launch.py").resolve()
            lifecycle_mounts.append(f"{helper}:/opt/cage-lifecycle/desktop_launch.py:ro")
        preflight = ("import os,sys; sys.path.insert(0,'/opt/cage-lifecycle'); "
                     "from desktop_launch import configure_renderer; "
                     f"configure_renderer(os.environ,{renderer!r},{bool(nodes)!r}); "
                     "os.execv('/bin/bash',['bash','-c',sys.argv[1]])")
        script = "exec " + shlex.join(["/usr/bin/python3", "-I", "-c", preflight, script])
    environment = _container_environment(mode, wine_graphics, script)
    if renderer:
        environment["CAGE_GRAPHICS_DIAGNOSTICS"] = "1"
        if "DRI_PRIME" in os.environ and nodes:
            environment["DRI_PRIME"] = os.environ["DRI_PRIME"]
    if bounded or receipt_plan:
        if mode == "desktop" or session_contract != "cage.selkies-wayland/v1":
            raise RunError("explicit bounded tasks require a universal headless or Selkies runtime")
        environment["CAGE_EXIT_WHEN_DONE"] = "true"
    if state_action:
        environment["CAGE_STATE_ACTION"] = state_action
    environment["PUID"] = str(os.getuid())
    environment["PGID"] = str(os.getgid())
    environment.update(dict(runtime.get("environment") or {}))
    environment.update(compatibility_env)
    if mode == "desktop":
        if not os.environ.get("DISPLAY"):
            raise RunError("desktop X11 mode requires DISPLAY on the host")
        environment["DISPLAY"] = os.environ["DISPLAY"]
        if os.environ.get("XAUTHORITY"):
            environment["XAUTHORITY"] = "/tmp/cage-xauthority"
    if selected_engine == "podman":
        environment["PUID"] = str(os.getuid())
        environment["PGID"] = str(os.getgid())
    mounts = lifecycle_mounts + [item["mount"] for item in file_arguments]
    if receipt_plan or windows_working_dir:
        from core import windows_paths

        mounts.append(_volume_mount(Path(windows_paths.__file__), "/opt/cage-task-helpers/windows_paths.py",
                                    engine=selected_engine, read_only=True))
    if receipt_plan:
        from runtime import receipts, task_status
        for helper in (receipts, task_status):
            path = Path(helper.__file__)
            mounts.append(_volume_mount(path, "/opt/cage-task-helpers/" + path.name,
                                        engine=selected_engine, read_only=True))
        mounts.append(_volume_mount(destination, receipts.RECEIPT_MOUNT, engine=selected_engine))
    if state_dir:
        state_path = Path(state_dir).absolute()
        if state_path.is_symlink() or (state_path.exists() and not state_path.is_dir()):
            raise RunError("state directory must be a real directory")
        # Planning is read-only; actual execution creates the selected directory.
        mounts.append(_volume_mount(state_path, "/var/lib/cage/state", engine=selected_engine))
    argv = _container_argv(
        selected_engine,
        bundle,
        image,
        environment,
        script,
        graphics=mode,
        selkies_port=selkies_port,
        container_name=container_name,
        network=selected_network,
        file_mounts=mounts,
        nodes=nodes,
        desktop_init=mode == 'desktop' and session_contract != 'cage.native-wine/v1',
    )

    return {
        "schemaVersion": RUN_PLAN_SCHEMA_VERSION,
        **({"stateDirectory": str(Path(state_dir).absolute())} if state_dir else {}),
        "bundle": str(bundle),
        "verification": {
            "schemaVersion": verification.get("schemaVersion"),
            "valid": True,
            "runnable": bool(verification.get("runnable")),
            "warnings": verification.get("warnings", []),
        },
        "application": graph.get("application", {}),
        "runtime": {
            "provider": runtime.get("provider"),
            "version": runtime.get("version"),
            "requestedVersion": runtime.get("requestedVersion"),
            "resolvedVersion": runtime.get("resolvedVersion"),
            "family": runtime.get("family"),
            "runner": runtime.get("runner"),
            "runnerVersion": runtime.get("runnerVersion"),
            "packageVersion": runtime.get("packageVersion"),
            "launcher": runtime.get("launcher"),
            "launcherVersion": runtime.get("launcherVersion"),
            "network": selected_network,
            "image": image,
            "baseImage": base_image,
            **({"executionTarget": runtime['executionTarget']} if runtime.get('executionTarget') else {}),
            "derivedRuntimeImage": derived_image,
            "linuxStateIdentity": derived_identity,
            **({"pendingLinuxOutputs": pending_linux_outputs} if pending_linux_outputs else {}),
            "requiresExactRuntime": bool(
                (graph.get("compatibility") or {}).get("requiresExactRuntime")
            ),
        },
        "graphics": {
            "mode": mode,
            **({"renderer": renderer, "gpuAllowed": allow_gpu, "renderNodes": nodes} if renderer else {}),
            "supportedModes": supported_modes,
            "httpsPort": selkies_port if mode == "selkies" else None,
            "sessionBackend": graphics_contract.get("sessionBackend", "wayland"),
            "compositor": graphics_contract.get("compositor", "labwc"),
            "wineGraphics": wine_graphics,
            "resolution": graphics_contract.get("resolution", {"width": 1280, "height": 800}),
            "dpi": graphics_contract.get("dpi", 96),
        },
        "launch": launch,
        "entrypoints": suite_entrypoints,
        "fileAssociations": file_associations,
        "selectedEntrypoint": selected_entrypoint,
        "fileArguments": file_arguments,
        "launchCommand": launch_command,
        **({"receipt": receipt_plan} if receipt_plan else {}),
        "container": {
            "engine": selected_engine,
            "image": image,
            "bundleMount": _volume_mount(bundle, BUNDLE_MOUNT, engine=selected_engine, read_only=True),
            "fileMounts": [item["mount"] for item in file_arguments],
            "environment": environment,
            "network": selected_network,
            "script": script,
            "argv": argv,
        },
    }


def execute_run_plan(plan: dict[str, Any], *, timeout: int | None = None) -> dict[str, Any]:
    """Execute a run plan and return a machine-readable process result."""
    from runtime.catalog import execution_error

    if error := execution_error(plan.get("runtime", {})):
        raise RunError(error)
    if plan.get("verification", {}).get("runnable") is False:
        raise RunError("a plan for a non-runnable bundle cannot be executed")
    argv = plan.get("container", {}).get("argv")
    if not isinstance(argv, list) or not all(isinstance(item, str) for item in argv):
        raise RunError("run plan container.argv must be a list of strings")
    planned = plan.get("graphics", {}).get("renderNodes")
    if planned:
        available = render_nodes()
        if not set(planned).issubset(available):
            raise RunError("DRM render node changed before launch; replan or select software")
    if plan.get("runtime", {}).get("provider") == "wine-arm64ec":
        from runtime.arm64ec import verify_container_runtime
        verify_container_runtime(plan["container"]["engine"], plan["runtime"]["baseImage"],
                                 execution_target=plan['runtime'].get('executionTarget'))
    if plan.get("stateDirectory"):
        Path(plan["stateDirectory"]).mkdir(parents=True, exist_ok=True, mode=0o700)

    derived = plan.get("runtime", {}).get("derivedRuntimeImage")
    if derived:
        from artifact.oci import export_oci_image
        engine = plan["container"]["engine"]
        try:
            inspect = subprocess.run([engine, "image", "inspect", "--format",
                                      '{{index .Config.Labels "io.cage.linux-state"}}', derived],
                                     capture_output=True, text=True, check=False, timeout=30)
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise RunError(f"cannot inspect the derived application runtime image: {exc}") from exc
        if inspect.returncode != 0 or inspect.stdout.strip() != plan["runtime"]["linuxStateIdentity"]:
            result = export_oci_image(plan["bundle"], tag=derived, engine=engine,
                                      graphics=plan["graphics"]["mode"])
            if not result["success"]:
                detail = (str(result.get("stderr") or "") + "\n" + str(result.get("stdout") or "")).strip()
                raise RunError("could not construct the declared Linux application runtime: "
                               + str(result.get("error") or "OCI image build failed")
                               + ("\n" + detail[-6000:] if detail else ""))

    container = plan["container"]
    environment = container.get("environment", {})
    encoded = environment.get("CAGE_LAUNCH_SCRIPT_B64")
    bounded = (environment.get("CAGE_EXIT_WHEN_DONE") == "true" and bool(encoded)
               and plan.get("runtime", {}).get("provider") != "wine-arm64ec")
    execution_id = uuid.uuid4().hex if bounded else None
    if execution_id and timeout is None:
        timeout = 600
    receipt = plan.get("receipt")
    if receipt:
        from runtime.receipts import application_streams, validate_destination, verify
        if not execution_id:
            raise RunError("receipt capture requires a bounded task")
        output = Path(receipt["output"])
        try:
            validate_destination(output, Path(plan["bundle"]))
            output.mkdir(mode=0o700)
        except (OSError, ValueError) as error:
            raise RunError(f"could not create receipt output: {error}") from error
    task_code = None
    cancellation = None
    try:
        with ExitStack() as stack:
            actual_argv = argv
            if execution_id:
                directory = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="cage-task-")))
                script_arg = f"CAGE_LAUNCH_SCRIPT_B64={encoded}"
                actual_argv = list(argv)
                actual_argv[actual_argv.index(script_arg)] = (
                    f"CAGE_LAUNCH_SCRIPT_B64={wrap_script(encoded, execution_id)}"
                )
                cidfile = directory / "container-id"
                status_directory = directory / "task"
                status_directory.mkdir(mode=0o700)
                actual_argv[2:2] = [
                    "--cidfile", str(cidfile),
                    "-v", _volume_mount(status_directory, STATUS_MOUNT, engine=container["engine"]),
                ]
            try:
                proc = subprocess.run(actual_argv, capture_output=True, text=True, errors="replace",
                                      timeout=timeout, check=False)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                if execution_id:
                    try:
                        task_code = read_status(status_directory, execution_id)
                    except (OSError, ValueError):
                        task_code = None
                    cancellation = cancel_container(container["engine"], cidfile)
                raise
            if execution_id:
                try:
                    task_code = read_status(status_directory, execution_id)
                except (OSError, ValueError):
                    task_code = None
        result = {
            "schemaVersion": RUN_RESULT_SCHEMA_VERSION,
            "success": proc.returncode == 0,
            "exitCode": proc.returncode,
            "bundle": plan.get("bundle"),
            "graphics": plan.get("graphics", {}).get("mode"),
            "runtimeImage": plan.get("runtime", {}).get("image"),
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        if plan.get("graphics", {}).get("renderer"):
            for line in proc.stderr.splitlines():
                if line.startswith("Cage graphics "):
                    try:
                        observation = json.loads(line.removeprefix("Cage graphics "))
                    except ValueError:
                        continue
                    if isinstance(observation, dict):
                        result["renderer"] = observation
                        break
        if execution_id:
            result.update(executionId=execution_id, containerExitCode=proc.returncode,
                          taskExitCode=task_code, success=(proc.returncode == task_code == 0),
                          exitCode=proc.returncode or (1 if task_code is None else task_code))
            if task_code is None:
                result["error"] = "container ended without a fresh valid Cage task status"
        if receipt:
            evidence = verify(output, receipt["path"], receipt["sha256"], execution_id, task_code)
            result["receipt"] = evidence
            result.update(application_streams(output))
            if not evidence["independentlyVerified"]:
                if result["success"]:
                    result.update(success=False, exitCode=1)
                result.setdefault("error", "receipt bytes or execution identity failed verification")
        return result
    except FileNotFoundError as exc:
        raise RunError(
            f"container engine not found: {argv[0]}. Install Podman or Docker, "
            "or use --dry-run to inspect the planned command."
        ) from exc
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode("utf-8", errors="replace") if isinstance(exc.stdout, bytes) else exc.stdout or ""
        stderr = exc.stderr.decode("utf-8", errors="replace") if isinstance(exc.stderr, bytes) else exc.stderr
        return {
            "schemaVersion": RUN_RESULT_SCHEMA_VERSION,
            "success": False,
            "exitCode": None,
            "bundle": plan.get("bundle"),
            "graphics": plan.get("graphics", {}).get("mode"),
            "runtimeImage": plan.get("runtime", {}).get("image"),
            "stdout": stdout,
            "stderr": stderr or f"cage run timed out after {timeout}s",
            "error": f"timed out after {timeout}s",
            **({"executionId": execution_id, "containerExitCode": None, "taskExitCode": task_code}
               if execution_id else {}),
            **(application_streams(output) if receipt else {}),
            **({"cancellation": cancellation} if cancellation else {}),
        }



def _find_engine() -> str:
    """Prefer Podman for Cage run, then fall back to Docker."""
    for candidate in ("podman", "docker"):
        if shutil.which(candidate):
            return normalize_engine(candidate)
    raise RunError("No container engine found. Install Podman or Docker, or use --dry-run.")


def _volume_mount(source: Path | str, target: str, *, engine: str, read_only: bool = False) -> str:
    """Return a Docker/Podman bind mount string.

    Rootless Podman on SELinux hosts needs a shared label option for bind
    mounts; Docker keeps the traditional mount syntax.
    """
    options: list[str] = []
    if read_only:
        options.append("ro")
    if engine == "podman":
        options.append("z")
    suffix = f":{','.join(options)}" if options else ""
    return f"{Path(source).resolve()}:{target}{suffix}"


def is_render_node_path(path: str) -> bool:
    return re.fullmatch(r"/dev/dri/renderD[0-9]+", path) is not None


def render_nodes():
    """Discover usable DRM render minors, never accepting a user path."""
    directory = Path("/dev/dri")
    if directory.is_symlink():
        return []
    nodes = []
    for path in sorted(directory.glob("renderD*")):
        if not is_render_node_path(str(path)):
            continue
        try:
            info = path.lstat()
            if not stat.S_ISCHR(info.st_mode) or not os.access(path, os.R_OK | os.W_OK):
                continue
            device = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
            if (Path("/sys/class/drm") / path.name / "dev").read_text().strip() == device:
                nodes.append(str(path))
        except OSError:
            continue
    return nodes


def device_args(nodes):
    if not all(is_render_node_path(node) for node in nodes):
        raise RunError("invalid render node")
    return [f"--device={node}:{node}:rw" for node in nodes]


def _container_argv(
    engine: str,
    bundle: Path,
    image: str,
    environment: dict[str, str],
    script: str,
    *,
    graphics: str,
    selkies_port: int,
    container_name: str | None,
    network: str,
    file_mounts: list[str] | None = None,
    desktop_init: bool = False,
    nodes=(),
) -> list[str]:
    argv = [engine, "run", "--rm"]
    if engine == "podman":
        argv.extend(["--userns=keep-id", "--user", "0:0"])
    argv.extend(["--net", network])
    if nodes:
        argv.insert(1, "--remote=false")
        argv.extend(device_args(nodes))
    if container_name:
        argv.extend(["--name", container_name])
    argv.extend(["-v", _volume_mount(bundle, BUNDLE_MOUNT, engine=engine, read_only=True)])
    for mount in file_mounts or []:
        argv.extend(["-v", mount])
    for key, value in environment.items():
        argv.extend(["-e", f"{key}={value}"])
    if graphics == "selkies":
        argv.extend(["-p", f"127.0.0.1:{selkies_port}:3001"])
    elif graphics == "desktop":
        # X11 is an explicit trust boundary. Never relabel the host X socket.
        # FamilyLocal Xauthority cookies match the client's hostname.
        argv.extend(["--hostname", socket.gethostname()])
        argv.extend(["-v", "/tmp/.X11-unix:/tmp/.X11-unix:ro"])
        authority = os.environ.get("XAUTHORITY")
        if authority:
            if not Path(authority).is_file():
                raise RunError("host XAUTHORITY file is missing")
            argv.extend(["-v", f"{Path(authority).resolve()}:/tmp/cage-xauthority:ro"])
        if engine == "podman":
            argv.extend(["--security-opt", "label=disable"])
    if desktop_init:
        argv.extend(['--entrypoint', '/usr/bin/python3'])
    # Hosted and headless universal sessions keep their inherited /init.
    # Explicit X11 tasks reuse the same native startup as the ARM carrier.
    argv.append(image)
    if desktop_init:
        argv.extend(['-I', '/opt/cage-lifecycle/container_init.py'])
    return argv


def _validate_network_mode(network: str) -> None:
    if network not in SUPPORTED_NETWORK_MODES:
        allowed = ", ".join(sorted(SUPPORTED_NETWORK_MODES))
        raise RunError(f"network mode {network!r} must be one of: {allowed}")


def _validate_graphics_network(graphics: str, network: str) -> None:
    if graphics == "selkies" and network != "bridge":
        raise RunError(
            "graphics selkies requires network bridge for loopback-only HTTPS "
            "port publishing; use --network bridge"
        )


def _container_environment(graphics: str, wine_graphics: str, script: str) -> dict[str, str]:
    encoded_script = base64.b64encode(script.encode("utf-8")).decode("ascii")
    environment = {
        "CAGE_BUNDLE": BUNDLE_MOUNT,
        "CAGE_GRAPH": f"{BUNDLE_MOUNT}/metadata/graph.json",
        "CAGE_PREFIX_SOURCE": f"{BUNDLE_MOUNT}/prefix",
        "WINEPREFIX": PREFIX_COPY,
        "WINEFS": "launcher",
        "CAGE_GRAPHICS": graphics,
        "CAGE_SESSION_MODE": graphics,
        "CAGE_WINE_GRAPHICS": wine_graphics,
        "CAGE_LAUNCH_SCRIPT_B64": encoded_script,
    }
    if graphics == "headless":
        environment["CAGE_EXIT_WHEN_DONE"] = "true"
    return environment


def _launch_script(
    mode: str,
    launch: dict[str, Any],
    command: list[str],
    compatibility_env: dict[str, str] | None = None,
    *,
    receipt: dict[str, str] | None = None,
    input_mapping: bool = False,
    managed_prefix: bool = False,
    windows_working_dir: str | None = None,
) -> str:
    lines = [
        "set -euo pipefail",
        f"export CAGE_BUNDLE={shlex.quote(BUNDLE_MOUNT)}",
        f"export CAGE_GRAPH={shlex.quote(BUNDLE_MOUNT + '/metadata/graph.json')}",
        f"export CAGE_PREFIX_SOURCE={shlex.quote(BUNDLE_MOUNT + '/prefix')}",
        'export WINEPREFIX="$CAGE_MANAGED_PREFIX"' if managed_prefix else f"export WINEPREFIX={shlex.quote(PREFIX_COPY)}",
        "export WINEFS=launcher",
        f"export CAGE_GRAPHICS={shlex.quote(mode)}",
        *([': # generation manager prepared WINEPREFIX'] if managed_prefix else [
            'rm -rf "$WINEPREFIX"',
            'cp -a "$CAGE_PREFIX_SOURCE" "$WINEPREFIX"',
        ]),
        "/usr/local/libexec/cage-select-wine-graphics",
    ]
    if input_mapping:
        lines.extend([
            'test -d "$WINEPREFIX/dosdevices" && test ! -L "$WINEPREFIX/dosdevices"',
            'for drive in i: I: i:: I::; do',
            '  if [[ -e "$WINEPREFIX/dosdevices/$drive" || -L "$WINEPREFIX/dosdevices/$drive" ]]; then',
            '    echo "[cage] input drive I: is already occupied" >&2; exit 78',
            "  fi",
            "done",
            'ln -s -- /mnt/cage-inputs "$WINEPREFIX/dosdevices/i:"',
        ])

    working_dir = launch.get("workingDirectory")
    if working_dir:
        lines.append(f"export CAGE_WORKING_DIRECTORY={shlex.quote(str(working_dir))}")
    if windows_working_dir:
        lines.extend([
            'cage_working_directory="$(python3 /opt/cage-task-helpers/windows_paths.py resolve '
            + shlex.quote(windows_working_dir) + ')"',
            'cd -- "$cage_working_directory"',
        ])

    for key, value in sorted((compatibility_env or {}).items()):
        if not _ENV_NAME.fullmatch(key):
            raise RunError(f"compatibility env key {key!r} is not a valid POSIX environment name")
        lines.append(f"export {key}={shlex.quote(str(value))}")

    for key, value in sorted((launch.get("env") or {}).items()):
        if not _ENV_NAME.fullmatch(key):
            raise RunError(f"launch.env key {key!r} is not a valid POSIX environment name")
        lines.append(f"export {key}={shlex.quote(str(value))}")

    command_line = shlex.join(command)
    if receipt:
        from runtime.receipts import RECEIPT_MOUNT

        lines.insert(1, "readonly CAGE_EXECUTION_ID")
        helper = "python3 /opt/cage-task-helpers/receipts.py"
        path = shlex.quote(receipt["path"])
        digest = shlex.quote(receipt["sha256"])
        lines.extend([
            f"{helper} prepare {path}",
            f"rc=0; {command_line} > {RECEIPT_MOUNT}/application.stdout "
            f"2> {RECEIPT_MOUNT}/application.stderr || rc=$?",
            f'{helper} capture {path} --sha256 {digest} --exit-code "$rc"',
            'exit "$rc"',
        ])
    else:
        lines.append("exec " + command_line)
    return "\n".join(lines) + "\n"


def _select_launch(
    default_launch: dict[str, Any],
    suite_entrypoints: list[Any],
    requested: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if requested is None:
        entrypoint = default_launch.get("entrypoint")
        if not isinstance(entrypoint, str) or not entrypoint:
            raise RunError(
                "bundle has no default launch; pass --entrypoint with a Windows executable path "
                "or add launch.entrypoint to the recipe"
            )
        selected = {
            "id": "default",
            "name": "Default launch entrypoint",
            "source": "launch",
            "executable": entrypoint,
        }
        return selected, dict(default_launch)

    for item in suite_entrypoints:
        if not isinstance(item, dict):
            continue
        if item.get("id") != requested:
            continue
        launch = {
            "entrypoint": item.get("executable"),
            "args": list(item.get("args") or []),
            "env": dict(item.get("env") or {}),
        }
        if item.get("workingDirectory"):
            launch["workingDirectory"] = item.get("workingDirectory")
        selected = {
            "id": item.get("id"),
            "name": item.get("name"),
            "source": "entrypoints",
            "executable": item.get("executable"),
        }
        return selected, launch

    if requested and (":" in requested or requested.lower().endswith((".exe", ".bat", ".cmd"))):
        launch = {"entrypoint": requested, "args": [], "env": {}}
        selected = {
            "id": "cli",
            "name": "CLI launch override",
            "source": "cli",
            "executable": requested,
        }
        return selected, launch

    available = [str(item.get("id")) for item in suite_entrypoints if isinstance(item, dict) and item.get("id")]
    suffix = f" (available: {', '.join(available)})" if available else " (no suite entrypoints declared)"
    raise RunError(f"unknown suite entrypoint: {requested}{suffix}")


def _file_arguments(
    files: list[Path | str], *, engine: str, writable: bool = False, mapped_drive: bool = False,
) -> list[dict[str, str]]:
    arguments: list[dict[str, str]] = []
    for index, raw in enumerate(files):
        host = Path(raw).expanduser().resolve()
        if not host.exists():
            raise RunError(f"input file does not exist: {host}")
        if not host.is_file():
            raise RunError(f"input path must be a file: {host}")
        try:
            validate_component(host.name)
        except ValueError as error:
            raise RunError(str(error)) from error
        if ":" in str(host):
            raise RunError("container input paths cannot contain ':'")
        container_dir = f"{FILE_INPUT_MOUNT_ROOT}/{index}"
        container_path = f"{container_dir}/{host.name}"
        wine_path = (f"I:\\{index}\\{host.name}" if mapped_drive
                     else "Z:" + container_path.replace("/", "\\"))
        arguments.append({
            "hostPath": str(host),
            "containerPath": container_path,
            "winePath": wine_path,
            "mount": (_volume_mount(host.parent, container_dir, engine=engine) if writable else
                      _volume_mount(host, container_path, engine=engine, read_only=True)),
        })
    return arguments


def _launch_command(runtime: dict[str, Any], launch: dict[str, Any], file_args: list[str] | None = None) -> list[str]:
    entrypoint = launch.get("entrypoint")
    if not isinstance(entrypoint, str) or not entrypoint:
        raise RunError("bundle graph launch.entrypoint must be a non-empty string")
    args = launch.get("args") or []
    if not isinstance(args, list) or not all(isinstance(arg, str) for arg in args):
        raise RunError("bundle graph launch.args must be a list of strings")

    extra_args = list(file_args or [])
    if entrypoint.replace("\\", "/").lower().endswith("/wineconsole.exe"):
        # wineconsole is a Unix-side Wine helper. Running it as
        # `wine C:/windows/system32/wineconsole.exe ...` exits with usage-like
        # code 2 and no useful stderr in containerized VNC launches. Invoke the
        # native helper so it can create a visible console window. Modern Wine
        # documents `wineconsole [command]`; older --backend=... forms exit 2,
        # so drop that legacy option for both old bundles and new recipes.
        console_args = [arg for arg in args if not arg.startswith("--backend=")]
        return ["wineconsole", *console_args, *extra_args]
    return ["wine", entrypoint, *args, *extra_args]


def _runtime_image(runtime: dict[str, Any]) -> str:
    image = runtime.get("image") or runtime.get("ociImage") or runtime.get("localImage")
    if not isinstance(image, str) or not image:
        raise RunError("bundle graph runnerRuntime must include an image")
    return image


def _verification_error_text(verification: dict[str, Any]) -> str:
    errors = verification.get("errors") or []
    if errors:
        return "; ".join(str(error) for error in errors)
    return "bundle verification failed"


def _load_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


__all__ = ["RunError", "build_run_plan", "execute_run_plan"]
