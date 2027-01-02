"""Pinned native Wine/FEX payload shared by Flatpak and OCI adapters."""
from __future__ import annotations

import hashlib
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import tempfile
import urllib.request

from runtime.desktop_launch import DesktopError, inventory_tree, verify_inventory, copy_file

LOCK = Path(__file__).with_name("wine-arm64ec-11.20-fex-2610.json")
WINE_DLL_DIRECTORY = "lib64/wine-wow64/wine"
NATIVE_EXIT_VENDOR = Path(__file__).parent / 'vendor/wine-11.20-exit1'


def runtime_target():
    return json.loads(LOCK.read_text())


def shared_target(*, audio=False):
    """Keep the original shared Wine ABI unless the signed plan grants audio."""
    if audio:
        return runtime_target()
    return json.loads((LOCK.parent / "legacy/wine-arm64ec-11.20-fex-2610-preaudio.json").read_text())


def existing_runtime_target(target):
    """Read/launch old sealed bundles without changing their runtime identity.

    Producers still use runtime_target(). Only exact previously shipped
    pins are accepted here; this does not permit cross-runtime prefix migration.
    """
    current = runtime_target()
    if target == current or target == {**current, 'id': current['id']+'-wayland', 'graphics': 'wayland'}:
        return target
    for name in ('wine-arm64ec-11.20-fex-2610-preaudio.json', 'wine-arm64ec-11.20-fex-2610-exit1.json', 'wine-arm64ec-11.20-fex-2610-cage1.json',
                 'wine-arm64ec-11.20-fex-2610.json'):
        previous = json.loads((LOCK.parent / 'legacy' / name).read_text())
        # The exit1 builds also shipped a distinct Wayland target.
        if target == previous or ('nativeExit' in previous and
                                  target == {**previous, 'id': previous['id']+'-wayland', 'graphics': 'wayland'}):
            return target
    raise DesktopError('unknown ARM64EC runtime identity; retained state was not changed')


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def install_termination_guard(root):
    """Replace one verified RPM DLL; the compiler is build/reproduction-only."""
    target = runtime_target()
    patch = target['translation']['terminationGuard']
    vendor = Path(__file__).parent / 'vendor/fex-2610-cage1'
    source = vendor / 'source.json'
    if sha256_file(source) != patch['sourceSha256']:
        raise DesktopError('FEX source/build identity mismatch')
    record = json.loads(source.read_text())['dll']
    external = os.environ.get('CAGE_FEX_TERMINATION_GUARD')
    archive = Path(external) if external else vendor / 'libarm64ecfex.dll.xz'
    if not archive.is_file():
        raise DesktopError('ARM64EC producer requires a locally supplied exact guard DLL; '
                           'rebuild it from source and set CAGE_FEX_TERMINATION_GUARD')
    with archive.open('rb') as stream:
        data = stream.read(record['size'] + 1)
    if hashlib.sha256(data).hexdigest() == record['compressedSha256']:
        decoder = lzma.LZMADecompressor(memlimit=128 * 1024**2)
        data = decoder.decompress(data, max_length=record['size'] + 1)
        if not decoder.eof or decoder.unused_data:
            raise DesktopError('FEX termination guard archive checksum mismatch')
    if len(data) != record['size'] or hashlib.sha256(data).hexdigest() != record['sha256']:
        raise DesktopError('FEX termination guard DLL checksum mismatch')
    destination = Path(root) / WINE_DLL_DIRECTORY / 'aarch64-windows/libarm64ecfex.dll'
    if destination.is_symlink() or not destination.is_file() or sha256_file(destination) != patch['rpmDllSha256']:
        raise DesktopError('FEX termination guard requires the exact pinned RPM DLL')
    temporary = destination.with_suffix('.dll.cage-new')
    try:
        with temporary.open('xb') as output:
            output.write(data)
        temporary.chmod(stat.S_IMODE(destination.stat().st_mode))
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    notices = Path(root) / 'share/licenses/cage-fex-2610-cage1'
    notices.mkdir(parents=True, exist_ok=True)
    for original in (source, vendor / 'LICENSES.txt',
                     Path(__file__).parent / 'patches/fex-2610-process-termination.patch'):
        shutil.copyfile(original, notices / original.name)


def _native_exit_source():
    target = runtime_target()['nativeExit']
    source = NATIVE_EXIT_VENDOR / 'source.json'
    if sha256_file(source) != target['sourceSha256']:
        raise DesktopError('Wine native exit source identity mismatch')
    record = json.loads(source.read_text())
    patch = Path(__file__).parent / 'patches/wine-11.20-native-exit-order.patch'
    rpm = next(p for p in runtime_target()['packages'] if p['name'] == 'wine-core')
    if (record['schemaVersion'] != 'cage.runtime-instruction-patch/v1' or record['id'] != target['id']
            or record['source']['rpmSha256'] != rpm['sha256'] or sha256_file(patch) != record['patch']['sha256']):
        raise DesktopError('Wine native exit source/patch identity mismatch')
    return record, (source, NATIVE_EXIT_VENDOR / 'NOTICE.txt', patch)


def _native_exit_payload(data, record):
    elf = record['elf']
    if len(data) != elf['size'] or hashlib.sha256(data).hexdigest() != elf['originalSha256']:
        raise DesktopError('Wine native exit repair requires the exact pinned RPM ELF')
    output = bytearray(data); end = 0
    for edit in sorted(elf['edits'], key=lambda item: item['offset']):
        offset = edit['offset']; before = bytes.fromhex(edit['before']); after = bytes.fromhex(edit['after'])
        if (offset < end or not before or len(before) != len(after) or offset + len(before) > len(output)
                or output[offset:offset + len(before)] != before):
            raise DesktopError('Wine native exit instruction identity mismatch')
        output[offset:offset + len(before)] = after; end = offset + len(before)
    if hashlib.sha256(output).hexdigest() != elf['sha256']:
        raise DesktopError('Wine native exit transformed ELF checksum mismatch')
    return bytes(output)


def native_exit_payload(data):
    """Reproduce the source-equivalent instruction edit and derived build ID."""
    record, _ = _native_exit_source()
    return _native_exit_payload(data, record)


def install_native_exit_order(root):
    """Keep the Wine process socket open until kernel teardown, after libc exit."""
    record, notices = _native_exit_source()
    destination = Path(root) / record['elf']['path']
    if destination.is_symlink() or not destination.is_file() or destination.stat().st_size != record['elf']['size']:
        raise DesktopError('Wine native exit repair requires the exact pinned RPM ELF')
    data = _native_exit_payload(destination.read_bytes(), record)
    temporary = destination.with_name(destination.name + '.cage-new')
    created = False
    try:
        with temporary.open('xb') as output:
            created = True
            output.write(data)
        temporary.chmod(stat.S_IMODE(destination.stat().st_mode))
        os.replace(temporary, destination)
    finally:
        if created:temporary.unlink(missing_ok=True)
    directory = Path(root) / 'share/licenses/cage-wine-11.20-exit1'
    directory.mkdir(parents=True, exist_ok=True); directory.chmod(0o755)
    for original in notices:
        copied = directory / original.name
        shutil.copyfile(original, copied); copied.chmod(0o644)


def acquire_packages(cache, *, pin=None):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    result = []
    for package in (pin or runtime_target())["packages"]:
        path = cache / package["url"].rsplit("/", 1)[1]
        if not path.exists():
            temporary = path.with_suffix(".partial")
            try:
                with urllib.request.urlopen(package["url"], timeout=120) as response, temporary.open("wb") as out:
                    total = 0
                    for chunk in iter(lambda: response.read(1024 * 1024), b""):
                        total += len(chunk)
                        if total > 512 * 1024**2:
                            raise DesktopError("ARM runtime package exceeds download limit")
                        out.write(chunk)
                if sha256_file(temporary) != package["sha256"]:
                    raise DesktopError("ARM runtime package checksum mismatch: " + path.name)
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
        if path.is_symlink() or sha256_file(path) != package["sha256"]:
            raise DesktopError("ARM runtime package checksum mismatch: " + path.name)
        result.append(path)
    return result


def extract_cpio(stream, root):
    """Extract the RPM newc stream with bounded size and contained paths/links."""
    root = Path(root)
    links, total = {}, 0
    while True:
        header = stream.read(110)
        if len(header) != 110 or header[:6] not in (b"070701", b"070702"):
            raise DesktopError("invalid RPM cpio stream")
        fields = [int(header[i:i + 8], 16) for i in range(6, 110, 8)]
        inode, mode, _, _, count, _, size, major, minor, _, _, name_size, _ = fields
        if not 1 <= name_size <= 4096:
            raise DesktopError("invalid cpio name length")
        raw_name = stream.read(name_size)
        if len(raw_name) != name_size or raw_name[-1:] != b"\0":
            raise DesktopError("invalid cpio name")
        name = raw_name[:-1].decode("utf-8")
        stream.read(-(110 + name_size) % 4)
        if name == "TRAILER!!!":
            return
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts or not relative.parts:
            raise DesktopError("unsafe RPM member path")
        total += size
        if total > 4 * 1024**3:
            raise DesktopError("RPM payload exceeds extraction limit")
        selected = (relative.as_posix() in {"usr/lib64", "usr/share"} or relative.parts[:2] == ("usr", "bin") or any(
            relative.is_relative_to(p) for p in ("usr/lib64/wine-wow64", "usr/share/wine", "usr/share/licenses")))
        path = root.joinpath(*relative.parts[1:])  # /usr becomes adapter's /app or /usr.
        if selected:
            if mode & 0o6000 or any(p.is_symlink() for p in [path, *path.parents] if p != root.parent):
                raise DesktopError("unsafe RPM member mode or linked parent")
            path.parent.mkdir(parents=True, exist_ok=True)
        if selected and stat.S_ISREG(mode):
            key = (major, minor, inode)
            if count > 1 and key in links:
                if path.exists():
                    path.unlink()
                os.link(links[key], path)
            else:
                links[key] = path
            with path.open("r+b" if path.exists() else "wb") as output:
                remaining = size
                while remaining:
                    chunk = stream.read(min(remaining, 1024 * 1024))
                    if not chunk:
                        raise DesktopError("truncated RPM member")
                    output.write(chunk)
                    remaining -= len(chunk)
            path.chmod(stat.S_IMODE(mode))
        else:
            if selected and size > 4096:
                raise DesktopError("invalid RPM directory/link size")
            remaining, data = size, b""
            while remaining:
                chunk = stream.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise DesktopError("truncated RPM member")
                if selected:
                    data += chunk
                remaining -= len(chunk)
            if selected and stat.S_ISDIR(mode):
                path.mkdir(exist_ok=True)
                path.chmod(stat.S_IMODE(mode))
            elif selected and stat.S_ISLNK(mode):
                target = data.decode("utf-8")
                if os.path.isabs(target) or not (path.parent / target).resolve().is_relative_to(root.resolve()):
                    raise DesktopError("escaping RPM symlink")
                path.symlink_to(target)
            elif selected:
                raise DesktopError("unsupported RPM member type")
        stream.read(-size % 4)


def materialize_payload(cache, *, target=None):
    """Build-only rpm2cpio is unnecessary on installed consumer systems."""
    import fcntl
    cache = Path(cache).resolve()
    cache.mkdir(parents=True, exist_ok=True)
    fd = os.open(cache / "payload.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        return _materialize_payload(cache, target)


def _materialize_payload(cache, target):
    from runtime.desktop_launch import digest_json
    cache = Path(cache).resolve()
    pin = runtime_target() if target is None else existing_runtime_target(target)
    suffix = "fex-cage1-wine-exit1-audio1"
    if target is not None and pin["payloadDigest"] != runtime_target()["payloadDigest"]:
        if "nativeExit" not in pin:
            raise DesktopError("unsupported legacy ARM payload")
        suffix = "fex-cage1-wine-exit1"
    payload, receipt = cache / ("files-" + suffix), cache / ("inventory-" + suffix + ".json")
    if payload.exists():
        inventory = json.loads(receipt.read_text())
        if digest_json(inventory) != pin["payloadDigest"]:
            raise DesktopError("ARM runtime inventory does not match pinned payload identity")
        verify_inventory(payload, inventory)
        return payload
    with tempfile.TemporaryDirectory(dir=cache) as td:
        root = Path(td) / "files"
        base, base_receipt = cache / "files", cache / "inventory.json"
        inventory = json.loads(base_receipt.read_text()) if base.is_dir() and base_receipt.is_file() else None
        if inventory is not None and digest_json(inventory) == pin["rpmPayloadDigest"]:
            verify_inventory(base, inventory)
            shutil.copytree(base, root, symlinks=True, copy_function=copy_file)
        else:
            if not shutil.which("rpm2cpio"):
                raise DesktopError("ARM runtime preparation requires rpm2cpio (build dependency only)")
            root.mkdir()
            for package in acquire_packages(cache / "packages", pin=pin):
                with subprocess.Popen(["rpm2cpio", str(package)], stdout=subprocess.PIPE) as process:
                    try:
                        extract_cpio(process.stdout, root)
                        # Drain padding so the producer cannot block on a full pipe.
                        while process.stdout.read(1024 * 1024):
                            pass
                    except BaseException:
                        process.kill()
                        raise
                    if process.wait(timeout=30):
                        raise DesktopError("rpm2cpio failed")
            for name, target in (("wine", "wine64"), ("wineserver", "wineserver64")):
                (root / "bin" / name).symlink_to(target)
        if digest_json(inventory_tree(root)) != pin["rpmPayloadDigest"]:
            raise DesktopError('extracted ARM runtime differs from pinned RPM payload')
        install_termination_guard(root)
        install_native_exit_order(root)
        inventory = inventory_tree(root)
        if digest_json(inventory) != pin["payloadDigest"]:
            raise DesktopError("extracted ARM runtime payload differs from the pinned inventory")
        receipt.write_text(json.dumps(inventory, sort_keys=True) + "\n")
        root.rename(payload)
    return payload


def install_container_runtime(cache):
    """Use the same checked RPMs with distro dependency resolution inside OCI."""
    if os.uname().machine != "aarch64":
        raise DesktopError("Wine ARM64EC requires an aarch64 container")
    packages = acquire_packages(cache)
    subprocess.run(["dnf", "-y", "--setopt=install_weak_deps=False", "install", *map(str, packages)], check=True)
    install_termination_guard('/usr')
    install_native_exit_order('/usr')


def verify_container_runtime(engine, image, *, execution_target=None):
    from runtime.desktop_launch import digest_json
    target = existing_runtime_target(execution_target) if execution_target is not None else runtime_target()
    result = subprocess.run([engine, "image", "inspect", image], capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise DesktopError("cannot inspect ARM64EC runtime image: " + image)
    data = json.loads(result.stdout)[0]
    labels = data.get("Config", {}).get("Labels", {}) or {}
    if data.get("Architecture") != "arm64" or labels.get("org.pelagian.cage.session-contract") != "cage.native-wine/v1" or labels.get("io.cage.runtime.target-sha256") != digest_json(target):
        raise DesktopError("ARM64EC image architecture, session contract or pinned Wine/FEX identity mismatch")


def seal_native_bundle(bundle, manifest, image):
    """Same immutable seed and first-use state contract as desktop exports."""
    from artifact.desktop import normalize_seed
    from core.compatibility import compatibility_environment
    from runtime.desktop_launch import digest_json
    bundle = Path(bundle)
    inventory = normalize_seed(bundle / "prefix")
    target = {**runtime_target(), "carrierImage": image}
    plan = {"schemaVersion": "cage.desktop-export-plan/v0", "target": target,
            "desktop": {**manifest.desktop, "id": manifest.desktop.get("id", manifest.name)},
            "application": {"name": manifest.name, "version": manifest.version},
            "launch": manifest.launch.to_dict() if manifest.launch else {},
            "seedDigest": digest_json(inventory), "sourceManifestDigest": digest_json(manifest.to_dict()),
            "environment": {**compatibility_environment(manifest.compatibility), **(manifest.launch.env if manifest.launch else {})},
            "layout": {"runtime": "/usr", "seed": "/opt/cage/bundle/prefix"}}
    (bundle / "metadata/seed-inventory.json").write_text(json.dumps(inventory, sort_keys=True) + "\n")
    import shutil
    from runtime import desktop_launch
    (bundle / "metadata/cage-desktop-launch.py").write_bytes(desktop_launch.standalone_bytes())
    plan["state"] = {"managerVersion": 1}
    plan["launcherSha256"] = hashlib.sha256((bundle / "metadata/cage-desktop-launch.py").read_bytes()).hexdigest()
    (bundle / "metadata/native-launch.json").write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")


def verified_native_plan(bundle):
    """Read the launch plan and verify it against this bundle's sealed files."""
    from runtime.desktop_launch import digest_json
    bundle = Path(bundle)
    plan = json.loads((bundle / "metadata/native-launch.json").read_text())
    inventory = json.loads((bundle / "metadata/seed-inventory.json").read_text())
    graph = json.loads((bundle / "metadata/graph.json").read_text())
    if graph.get('graphics', {}).get('wineGraphics') == 'wayland':
        raise DesktopError('native ARM Wayland is limited to desktop adapters; OCI launch remains unsupported')
    target = existing_runtime_target(graph['runnerRuntime'].get('executionTarget'))
    if (plan["target"] != {**target, "carrierImage": graph["runnerRuntime"]["image"]}
            or plan["seedDigest"] != digest_json(inventory)
            or plan["sourceManifestDigest"] != digest_json(json.loads((bundle / "manifest.cage.json").read_text()))):
        raise DesktopError("native container seed/runtime/recipe seal mismatch; rebuild with the selected ARM runtime")
    helper = bundle / "metadata/cage-desktop-launch.py"
    if plan.get("launcherSha256") and (helper.is_symlink() or not helper.is_file() or hashlib.sha256(helper.read_bytes()).hexdigest() != plan["launcherSha256"]):
        raise DesktopError("native lifecycle helper seal mismatch")
    verify_inventory(bundle / "prefix", inventory)
    return plan


def native_launch_prefix(plan):
    helper = ("/opt/cage/bundle/metadata/cage-desktop-launch.py" if plan.get("launcherSha256")
              else "/usr/lib/cage-runtime/runtime/desktop_launch.py")
    return ('export XDG_DATA_HOME="${CAGE_STATE:-/var/lib/cage/state}"\n'
            f'exec /usr/bin/python3 -I {helper} /opt/cage/bundle/metadata/native-launch.json')


def native_launch_script(bundle, file_arguments, state_action=None):
    return native_command(verified_native_plan(bundle), file_arguments, state_action)


def native_command(plan, file_arguments, state_action=None):
    import shlex
    if state_action and not plan.get("launcherSha256"):
        raise DesktopError("rebuild the bundle to enable safe update/rollback controls")
    if state_action == "state-info" and file_arguments:
        raise DesktopError("state-info does not open application documents")
    arguments = ["--cage-" + state_action] if state_action else []
    if plan.get("state", {}).get("managerVersion") == 1 and state_action != "state-info":
        arguments.append("--")
    return native_launch_prefix(plan) + " " + shlex.join(arguments + file_arguments) + "\n"


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--container-install"]:
        install_container_runtime("/tmp/cage-arm-rpms")
