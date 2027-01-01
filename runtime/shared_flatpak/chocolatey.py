"""Local-only shared runtime consumer of the existing native Mono plan."""
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from artifact.desktop import validate_desktop_recipe
from builder import desktop_mono
from core.manifest import Manifest
from core.sources import sha256_file
from runtime.shared_flatpak import flatpak_instance
from runtime.container_init import _read_display
from runtime.desktop_launch import DesktopError, _real_path, digest_json, inventory_tree
from runtime.shared_flatpak.extra_data import EXTRA, check_mount, https, verify_file

MONO = Path("/usr/share/cage/mono")
OVERRIDES = ("ChocolateyUrlOverride", "ChocolateyUrl64bitOverride")


def _installers(module, packages):
    """Resolve only package-local overrides, in signed request order."""
    install = module.install or {}
    overrides = install.get("installerOverrides", {})
    if (set(install) - {"packages", "installerOverrides"} or not isinstance(overrides, dict)
            or overrides.keys() - packages.keys()):
        raise DesktopError("unknown installer option or package")
    names = set()
    for package in packages:
        if package not in overrides:
            continue
        slots = overrides[package]
        if not isinstance(slots, dict) or not slots or slots.keys() - set(OVERRIDES):
            raise DesktopError("unsupported Chocolatey override")
        for variable in OVERRIDES:
            if variable not in slots:
                continue
            item = slots[variable]
            if (not isinstance(item, dict) or set(item) != {"name", "url", "sha256"}
                    or not all(isinstance(v, str) for v in item.values())
                    or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,126}\.(?:exe|msi|zip)", item["name"], re.I | re.ASCII)
                    or item["name"].casefold() in names or not re.fullmatch("[0-9a-f]{64}", item["sha256"])):
                raise DesktopError("invalid or duplicate installer input")
            https(item["url"])
            names.add(item["name"].casefold())
            yield package, variable, item


def _module(manifest):
    if manifest.sources or [m.type for m in manifest.modules] != ["chocolatey", "check"]:
        raise DesktopError("expected one package set and a checked executable")
    return manifest.modules[0]


def _inputs(manifest, supplied, feed):
    module = _module(manifest)
    verified = desktop_mono.stage_feed(manifest, supplied, feed)
    source = verified["source"].rstrip("/")
    https(source)
    downloads = []
    installed = {}
    packages = verified["packages"]
    for name, item in packages.items():
        version = item["receipt"]["version"]
        for dependency in item["dependencies"]:
            pin = installed.get(dependency["id"].casefold())
            if (not pin or dependency["targetFramework"] is not None
                    or dependency["versionRange"] not in (pin, f"[{pin}]")):
                raise DesktopError("expected a dependency pinned earlier in the offline feed")
        installed[name.casefold()] = version
        path = (feed or supplied) / item["filename"]
        downloads.append(dict(name=path.name, size=path.stat().st_size, sha256=sha256_file(path),
                              url=f"{source}/package/{name}/{version}"))
    for package, _, item in _installers(module, packages):
        # Never expose an override to an implicit dependency install.
        if packages[package]["dependencies"]:
            raise DesktopError("installer overrides require a dependency-free package")
        path = _real_path(supplied, item["name"])
        verify_file(path, item["sha256"])
        downloads.append(dict(item, size=path.stat().st_size))
    return downloads, verified


def acquisition(recipe, supplied, foundation):
    """Publisher only. Do not stage any upstream bytes inside the app ref."""
    with tempfile.TemporaryDirectory() as work:
        downloads, _ = _inputs(Manifest.from_dict(recipe), Path(supplied), Path(work) / "feed")
    return dict(downloads=downloads, foundation=foundation)


def compile_mono(manifest, delivery):
    target = validate_desktop_recipe(manifest, mono=True)
    foundation = delivery["foundation"]
    module = _module(manifest)
    if (set(delivery) != {"downloads", "foundation"}
            or foundation["publication"] != "local-only"
            or not {"choco.exe", "chocolatey.dll", "tools/shimgen.exe"} <= foundation["chocolateyFiles"].keys()
            or not re.fullmatch("[a-f0-9]{64}", foundation["seedDigest"])
            or not re.fullmatch("[a-f0-9]{64}", foundation["contractSha256"])):
        raise DesktopError("expected a local Mono foundation")
    requests = module.package_requests()
    versions = {name: version for name, version, _ in requests}
    installers = []
    bindings = {}
    for name, variable, item in _installers(module, versions):
        installers.append((name, variable, item["name"], item["sha256"]))
        bindings.setdefault(name, {})[variable] = fr"Z:\app\extra\{item['name']}"
    # Only the shared compiler consumes overrides. Keep the signed recipe intact.
    native = manifest
    if "installerOverrides" in (module.install or {}):
        install = dict(module.install)
        del install["installerOverrides"]
        bound = replace(module, install=install, _installer_urls=bindings)
        native = replace(manifest, modules=[bound, manifest.modules[1]])
    ops = desktop_mono.native_plan(native, files=foundation["chocolateyFiles"], seed=MONO / "seed", feed=EXTRA)
    script = desktop_mono.render(ops)
    return dict(target=target, mono=delivery,
                payloadSha256=digest_json([requests, installers]), operationsDigest=digest_json(ops)), script


def check_foundation(plan):
    components = json.loads((MONO.parent / "component-sources.json").read_bytes())
    if components["mono"] != plan["mono"]["foundation"] or components["runtime"] != plan["target"]["runtime"]:
        raise DesktopError("incorrect mounted Mono foundation")


def _mounted(parser):
    instance = parser["Instance"]
    return [parser["Application"]["name"], parser["Application"]["runtime"],
            instance["app-commit"], instance["runtime-commit"], instance["runtime-extensions"]]


def _isolated(info, expected, run):
    parser = flatpak_instance(info)
    instance = parser["Instance"]
    if (not instance.getboolean("sandbox", False) or _mounted(parser) != expected or instance.get("app-extensions")
            or "instance-path" in instance or (run / "doc").exists() or (run / "bus").exists()
            or (run / "pulse/native").exists() or any(Path("/tmp/.X11-unix").glob("*"))):
        raise DesktopError("installer isolation or deployment changed")


def child(directory, *expected):
    """Verify the restricted portal mount before running either build script."""
    from runtime.shared_flatpak.first_launch import authenticate

    info = Path("/.flatpak-info").read_text()
    _isolated(info, list(expected), Path("/run/user") / str(os.getuid()))
    _, plan, script, _ = authenticate(info)
    output = Path(directory).resolve(strict=True)
    if (not re.fullmatch(
            r"/(?:var/)?home/[A-Za-z0-9_.-]+/\.var/app/" + re.escape(expected[0])
            + r"/cache/tmp/cage-first-launch" + ("/out" if "mono" in plan else ""), str(output))):
        raise DesktopError("unexpected installer sandbox or directory")
    if "mono" not in plan:
        from runtime.shared_flatpak.first_launch import SCRATCH, portable_environment
        if "audio" not in plan:
            raise DesktopError("unexpected portable construction sandbox")
        subprocess.run(["/usr/bin/bash", "-ec", script.replace(str(SCRATCH), str(output))],
                       cwd=output, env=portable_environment(output, plan), check=True, stdin=subprocess.DEVNULL)
        return
    downloads = plan["mono"]["downloads"]
    check_mount(EXTRA, downloads)
    for item in downloads:
        verify_file(EXTRA / item["name"], item["sha256"])
    if not output.is_dir() or any(output.iterdir()):
        raise DesktopError("expected an empty installer output directory")
    script = script.replace("/opt/cage", str(output)).replace("/workspace", "/tmp/inputs")
    for name in ("build", "metadata", "logs", "home"):
        (output / name).mkdir()
    for name in ("wine_prefix.py", "windows_paths.py", "media.py"):
        (output / "build" / name).symlink_to(Path("/app/libexec/cage/core") / name)
    env = dict(PATH="/usr/cage/bin:/usr/bin", HOME=str(output / "home"), LANG="C.UTF-8",
               WINEARCH="win64", WINEDEBUG="-all", PYTHONSAFEPATH="1", CAGE_BUILD_PREFIX=str(output / "work"))
    # Xvfb and its private native closure are invisible to the guard and Wine's search path.
    display = MONO / "display"
    server = subprocess.Popen([display / "Xvfb", "-displayfd", "1", "-nolisten", "tcp",
                               "-noreset", "-screen", "0", "1024x768x24"],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=dict(env, LD_LIBRARY_PATH=str(display)))
    try:
        env["DISPLAY"] = _read_display(server.stdout.fileno(), timeout=15)
        if server.poll() is not None:
            raise DesktopError("private display unavailable")
        subprocess.run(["/usr/bin/bash", "-ec", script], stdin=subprocess.DEVNULL,
                       cwd=output, env=env, check=True)
    finally:
        server.terminate()
        server.wait(timeout=10)


def build(manifest, plan, scratch, lock_fd, check):
    from builder.executor import _write_host_chocolatey_package_evidence
    from runtime.shared_flatpak.first_launch import check_executable
    from artifact.desktop import normalize_seed

    delivery = plan["mono"]
    check_mount(EXTRA, delivery["downloads"])
    downloads, verified = _inputs(manifest, EXTRA, feed=None)
    if (downloads != delivery["downloads"]
            or digest_json(inventory_tree(MONO / "seed")) != delivery["foundation"]["seedDigest"]):
        raise DesktopError("incorrect installed inputs or Mono seed")
    # The portal resolves /var/tmp in the host namespace. Pass the matching app-cache path.
    output = scratch / "out"
    output.mkdir()
    isolated_build(output, lock_fd, check)
    seed = check_executable(output, "prefix", manifest)
    inventory = normalize_seed(seed)
    for docs in _real_path(seed, "drive_c/users").glob("*/Documents"):
        if docs.is_symlink() or not docs.is_dir() or any(docs.iterdir()):
            raise DesktopError("unexpected installer documents")
    evidence = _real_path(output, "metadata/chocolatey-package-evidence.json")
    # Each module emits a numbered report. Reserve the aggregate path
    # exclusively for the parent's independent inventory and SHA-512 check.
    if evidence.exists() or not _write_host_chocolatey_package_evidence(manifest, output, verified):
        raise DesktopError("installed packages differ from the verified offline feed")
    return seed, inventory


def isolated_build(output, lock_fd, check):
    exposed = Path(os.environ["XDG_CACHE_HOME"]) / "tmp/cage-first-launch"
    if output.name == "out":
        exposed /= "out"
    if not exposed.samefile(output):
        raise DesktopError("cannot expose private installer scratch")
    bootstrap = ('import sys; sys.path.insert(0,"/app/libexec/cage"); '
                 'from runtime.shared_flatpak.chocolatey import child; child(*sys.argv[1:])')
    command = ["/usr/bin/flatpak-spawn", "--sandbox", "--clear-env", "--watch-bus", "--no-network",
               "--directory=/", f"--sandbox-expose-path={exposed}", "/usr/bin/python3", "-I", "-S",
               "-c", bootstrap, str(exposed), *_mounted(flatpak_instance(Path("/.flatpak-info").read_text()))]

    def start():
        # The trusted portal client retains the lock. Do not forward it or
        # any interactive descriptors to the installer.
        return subprocess.Popen(command, pass_fds=(lock_fd,), stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    with check(operation=start) as process:
        if process.wait():
            raise DesktopError("isolated installation failed")
    check()
