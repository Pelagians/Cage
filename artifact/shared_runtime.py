"""Stage a complete native Flatpak runtime from independently reviewed inputs."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from artifact.desktop import desktop_target
from artifact.storage import real_path
from compat.static_analysis import AnalysisError, pe_file_machine
from runtime.arm64ec import WINE_DLL_DIRECTORY
from runtime.desktop_launch import DesktopError, copy_file, digest_json, inventory_tree, verify_inventory
from runtime.shared_flatpak import REF, WINE_VERSION
from runtime.shared_flatpak.policy import EXTENSION


def _platform_files(platform, expected, arch):
    # A deployed /usr contains absolute links as well as links to optional
    # locale and driver extensions. Hash their literal targets without resolving
    # them against the build host. Never follow these links during staging.
    rows = inventory_tree(platform, state_snapshot=True)
    if digest_json(rows) != expected:
        raise DesktopError("Freedesktop platform inventory mismatch")
    external = {
        "etc/mtab": "/proc/self/mounts",
        "etc/resolv.conf": "/run/host/monitor/resolv.conf",
    }
    if arch == "aarch64":
        external.update({"bin/ld.so": "/lib/ld-linux-aarch64.so.1",
                         "lib/arm-linux-gnueabihf": "/app/lib/arm-linux-gnueabihf"})
    else:
        external.update({"bin/ld.so": "/lib64/ld-linux-x86-64.so.2",
                         "lib/i386-linux-gnu": "/app/lib/i386-linux-gnu"})
    for item in rows:
        name = item["path"]
        if name in ("cage", "share/cage") or (name in ("bin", "share") and item["type"] != "directory"):
            raise DesktopError("occupied or linked platform staging path")
        if item["type"] == "symlink":
            target = os.path.normpath(Path("/usr") / Path(name).parent / item["target"])
            if not (target.startswith("/usr/") or external.get(name) == target
                    or name.startswith("etc/") and target.startswith("/etc/pki/")):
                raise DesktopError(f"unexpected platform link: {name}")
    return [item for item in rows if item["path"] != ".ref"]


def _wine_files(wine, expected, *, mono=False, arm=False):
    rows = inventory_tree(wine)
    if digest_json(rows) != expected:
        raise DesktopError("Wine input inventory mismatch")
    if arm:
        # The repaired RPM inventory covers the exact ELF, both FEX DLLs,
        # aliases, WoW64 trees and notices. Never repair arbitrary input here.
        if mono or expected != desktop_target("wine-arm64ec")["payloadDigest"]:
            raise DesktopError("expected the locked ARM Wine/FEX payload")
        return rows
    # Admit only the loader, server, two aliases and upstream module/data
    # trees. A runner cannot add commands like python3 or gpgv to the PATH.
    subtrees = ("lib/wine/x86_64-unix", "lib/wine/x86_64-windows", "share/wine")
    directories = {"bin", "lib", "lib/wine", "share", *subtrees}
    files = {"bin/wine", "bin/wineserver", "share/wine/wine.inf",
             "lib/wine/x86_64-unix/ntdll.so", "lib/wine/x86_64-windows/ntdll.dll"}
    aliases = {"bin/wineboot", "bin/winecfg"}
    optional = "lib/wine/i386-windows"
    allowed = tuple(name + "/" for name in (*subtrees, optional))
    for item in rows:
        name = item["path"]
        if name in directories or name == optional:
            valid = item["type"] == "directory"
        elif name in files:
            valid = item["type"] == "file" and item["bytes"] > 0
        elif name in aliases:
            valid = item.get("target") == "wine"
        else:
            valid = name.startswith(allowed) and (
                item["type"] != "symlink" or "/" not in item["target"] and (wine / name).is_file())
        if not valid:
            raise DesktopError(f"unexpected Wine payload member: {name}")
    if not (directories | aliases | files) <= {item["path"] for item in rows}:
        raise DesktopError("incomplete Wine payload")
    if mono and not any(row["path"] == optional + "/ntdll.dll" and row["type"] == "file" for row in rows):
        raise DesktopError("expected the mixed-architecture Wine distribution")
    return rows


def _check_executables(files, arch):
    arm = arch == "aarch64"
    root = files / "cage" / (WINE_DLL_DIRECTORY if arm else "lib/wine")
    machine = 183 if arm else 62
    programs = ("wine64", "wineserver64") if arm else ("wine", "wineserver")
    for name in ("bin/bash", "bin/gpgv", "bin/python3", "bin/zenity", *(f"cage/bin/{p}" for p in programs)):
        path = files / name
        if name == "bin/python3" and path.is_symlink() and re.fullmatch(r"python3\.[0-9]+", os.readlink(path)):
            path = path.parent / path.readlink()
        if path.is_symlink() or not path.is_file() or not path.stat().st_mode & 0o111:
            raise DesktopError(f"missing or invalid runtime executable: {name}")
        with path.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != machine.to_bytes(2, "little"):
            raise DesktopError(f"expected {arch} ELF executable: {name}")
    modules = [(root / (arch + "-windows/ntdll.dll"), 0xAA64 if arm else 0x8664)]
    if arm or (root / "i386-windows").exists():
        modules.append((root / "i386-windows/ntdll.dll", 0x14C))
    for path, expected in modules:
        try:
            if path.is_symlink() or pe_file_machine(path) != expected:
                raise DesktopError("unexpected Wine module architecture")
        except (OSError, AnalysisError) as exc:
            raise DesktopError("invalid Wine ntdll.dll") from exc


def stage_runtime(output, platform, wine, ref, *, platform_commit, platform_digest,
                  wine_digest, wine_source, wine_version, mono=None):
    """Return a new build-export context. No acquisition, signing or publication.

    The publisher authenticates the platform deployment and upstream Wine
    separately. Supply independently trusted digest_json(inventory_tree(...))
    pins for its files/ (state_snapshot=True) and prepared Wine tree respectively.
    A source name and a checksum alone cannot establish redistribution rights.
    """
    match = REF.fullmatch(ref) if isinstance(ref, str) else None
    if not match:
        raise DesktopError("invalid runtime ref")
    arch = match["architecture"]
    arm = arch == "aarch64"
    target = desktop_target("wine-arm64ec" if arm else "wine")
    if arm and (mono is not None or wine_version != target["version"] or wine_source != target["baseSource"]):
        raise DesktopError("unqualified shared ARM runtime inputs")
    family = r"(?:[A-Za-z_][A-Za-z0-9_]*\.){2,}[A-Za-z_][A-Za-z0-9_-]*"
    segment = r"[A-Za-z0-9_][A-Za-z0-9_+.-]*"
    if (not all(isinstance(x, str) for x in (ref, wine_version, wine_source))
            or not re.fullmatch(family + "/" + target["architecture"] + r"/[A-Za-z0-9_][A-Za-z0-9._-]*", ref)
            or ref.split("/")[0] == EXTENSION or platform_commit != target["platformCommit"]
            or not WINE_VERSION.fullmatch(wine_version)
            or not re.fullmatch(rf"(?:https://[A-Za-z0-9.-]+/)?{segment}(?:/{segment})*", wine_source)):
        raise DesktopError("invalid runtime ref, platform commit or Wine provenance")
    output, platform, wine = map(real_path, (output, platform, wine))
    if output.is_relative_to(platform) or output.is_relative_to(wine):
        raise DesktopError("runtime output must be outside both inputs")
    if output.exists():
        raise FileExistsError(output)
    runner = _wine_files(wine, wine_digest, mono=mono is not None, arm=arm)
    system = _platform_files(platform, platform_digest, arch)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        files = Path(scratch) / "files"
        shutil.copytree(platform, files, symlinks=True, copy_function=copy_file,
                        ignore=lambda path, names: {".ref"} if Path(path) == platform else set())
        if inventory_tree(files, state_snapshot=True) != system:
            raise DesktopError("staged platform changed")
        staged = files / "cage"
        shutil.copytree(wine, staged, symlinks=True, copy_function=copy_file)
        verify_inventory(staged, runner)
        if arm:
            from builder.flatpak import _wine_graphics_names
            for member in (staged / "bin").iterdir():
                if member.name not in {"wine", "wineserver", "wine64", "wineserver64", "wineboot", "winecfg"}:
                    member.unlink()
            _wine_graphics_names(staged / WINE_DLL_DIRECTORY)
            runner = inventory_tree(staged)
        _check_executables(files, arch)
        output.mkdir(mode=0o700)
        files = files.rename(output / "files")

    share = files / "share/cage"
    share.mkdir()
    (share / "policy").mkdir()
    sources = {
        "runtime": ref,
        "target": dict(provider=target["provider"], architecture=target["architecture"],
                       windowsArchitecture=target["windowsArchitecture"], prefixArchitecture=target["prefixArchitecture"]),
        "platform": {"ref": f'{target["platform"]}/{target["architecture"]}/{target["branch"]}',
                     "commit": platform_commit, "inventorySha256": platform_digest},
        "wine": {"source": wine_source, "version": wine_version, "inventorySha256": wine_digest},
    }
    if mono is not None:
        if wine_version != target["version"]:
            raise DesktopError("unqualified Wine version for the local Mono runtime")
        sources["mono"], sources["monoConstructionSha256"] = _stage_mono(files, *mono, platform_digest, wine_digest)
        runner = inventory_tree(files / "cage")
    sources["wine"]["stagedInventorySha256"] = digest_json(runner)
    (share / "component-sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    (output / "export").mkdir()
    # Write the descriptor last. Only a fully verified context is exportable.
    (output / "metadata").write_text(
        f"[Runtime]\nname={ref.split('/')[0]}\nruntime={ref}\nsdk={ref}\n\n"
        # Mirror the pinned Freedesktop platform's native GL extension point.
        # Both PE widths use the same 64-bit Unix loader.
        "[Extension org.freedesktop.Platform.GL]\n"
        f"versions={target['branch']};{target['branch']}-extra;1.4\nversion=1.4\n"
        f"directory=lib/{arch}-linux-gnu/GL\nsubdirectories=true\nno-autodownload=true\n"
        "autodelete=false\nadd-ld-path=lib\ndownload-if=active-gl-driver\n"
        "enable-if=active-gl-driver\nautoprune-unless=active-gl-driver\n"
        "merge-dirs=vulkan/icd.d;glvnd/egl_vendor.d;egl/egl_external_platform.d;OpenCL/vendors;"
        "lib/dri;lib/d3d;lib/gbm;vulkan/explicit_layer.d;vulkan/implicit_layer.d;vdpau\n\n"
        f"[Extension {EXTENSION}]\ndirectory=share/cage/policy\nversion=1\n"
        "no-autodownload=false\nautodelete=false\n")
    return output


def mono_definition(platform, wine, display):
    """Bind the local source-XDT inputs to a fresh /usr/cage producer observation."""
    from foundations.desktop_mono import native_construction

    native = native_construction(desktop_target(), "flatpak")
    return dict(schemaVersion="cage.shared-mono/v1", publication="local-only",
                componentLocks=native["componentLocks"], displaySha256=display,
                targetCommits={"platform": desktop_target()["platformCommit"],
                               "platformInventory": platform, "wineInventory": wine},
                loaderInventory=[row.replace("/app/", "/usr/cage/") for row in native["loaderInventory"]])


def _stage_mono(files, source, expected_receipt, platform, wine):
    from artifact.desktop import serialized_seed_inventory
    from builder.desktop_mono import stage_seed
    from foundations.desktop_mono import verify_seed_receipt

    source = real_path(source)
    receipt = json.loads((source / "receipt.json").read_bytes())
    if digest_json(receipt) != expected_receipt:
        raise DesktopError("unreviewed local Mono foundation")
    display = source / "display"
    rows = inventory_tree(display)
    if ({row["path"] for row in rows} != {"Xvfb", "libXfont2.so.2", "libaudit.so.1", "libbsd.so.0",
            "libcap-ng.so.0", "libcrypto.so.4", "libfontenc.so.1", "libmd.so.0", "libunwind.so.8"}
            or any(row["type"] != "file" for row in rows)):
        raise DesktopError("unexpected private display closure")
    definition = mono_definition(platform, wine, digest_json(rows))
    verify_seed_receipt(receipt, definition)
    runner = files / "cage"
    for alias in ("winepath", "wineconsole"):
        (runner / "bin" / alias).symlink_to("wine")
    # A signed declaration alone cannot change the measured loader binding.
    from core.sources import sha256_file
    for row in definition["loaderInventory"][1:]:
        pin, name = row.split()[-2:]
        if sha256_file(files / name.removeprefix("/usr/")) != pin:
            raise DesktopError("unexpected Mono loader")
    home = files / "share/cage/mono"
    home.mkdir()
    shutil.copytree(display, home / "display", symlinks=True)
    verify_inventory(home / "display", rows)
    binaries = stage_seed(source / "prefix", receipt, home / "seed")
    # The signed runtime includes the exact producer definition digest. The overlap
    # contract excludes only the platform, which the reviewer approves as a pair.
    contract = digest_json([definition["componentLocks"], wine, definition["displaySha256"]])
    return dict(publication="local-only", contractSha256=contract,
                seedDigest=digest_json(serialized_seed_inventory(receipt["inventory"], "flatpak")),
                chocolateyFiles=binaries), receipt["constructionSha256"]
