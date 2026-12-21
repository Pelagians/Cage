"""Stage a complete x86-64 Flatpak runtime from independently reviewed inputs."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from artifact.desktop import desktop_target
from artifact.storage import real_path
from compat.static_analysis import AnalysisError, pe_file_machine
from runtime.desktop_launch import DesktopError, copy_file, digest_json, inventory_tree, verify_inventory
from runtime.shared_flatpak.policy import EXTENSION


def _platform_files(platform, expected):
    # A deployed /usr contains absolute links as well as links to optional
    # locale and driver extensions. Hash their literal targets without resolving
    # them against the build host. Never follow these links during staging.
    rows = inventory_tree(platform, state_snapshot=True)
    if digest_json(rows) != expected:
        raise DesktopError("Freedesktop platform inventory mismatch")
    external = {
        "bin/ld.so": "/lib64/ld-linux-x86-64.so.2",
        "etc/mtab": "/proc/self/mounts",
        "etc/resolv.conf": "/run/host/monitor/resolv.conf",
        "lib/i386-linux-gnu": "/app/lib/i386-linux-gnu",
    }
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


def _wine_files(wine, expected):
    rows = inventory_tree(wine)
    if digest_json(rows) != expected:
        raise DesktopError("Wine input inventory mismatch")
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
    return [item for item in rows if item["path"] != optional and not item["path"].startswith(optional + "/")]


def _check_executables(files):
    for name in ("bin/bash", "bin/gpgv", "bin/python3", "bin/zenity", "cage/bin/wine", "cage/bin/wineserver"):
        path = files / name
        if name == "bin/python3" and path.is_symlink() and re.fullmatch(r"python3\.[0-9]+", os.readlink(path)):
            path = path.parent / path.readlink()
        if path.is_symlink() or not path.is_file() or not path.stat().st_mode & 0o111:
            raise DesktopError(f"missing or invalid runtime executable: {name}")
        with path.open("rb") as stream:
            header = stream.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
            raise DesktopError(f"expected x86-64 ELF executable: {name}")
    try:
        machine = pe_file_machine(files / "cage/lib/wine/x86_64-windows/ntdll.dll")
    except AnalysisError as exc:
        raise DesktopError("invalid Wine ntdll.dll") from exc
    if machine != 0x8664:
        raise DesktopError("expected x86-64 Wine modules")


def stage_runtime(output, platform, wine, ref, *, platform_commit, platform_digest,
                  wine_digest, wine_source, wine_version):
    """Return a new build-export context. No acquisition, signing or publication.

    The publisher authenticates the platform deployment and upstream Wine
    separately. Supply independently trusted digest_json(inventory_tree(...))
    pins for its files/ (state_snapshot=True) and prepared Wine tree respectively.
    A source name and a checksum alone cannot establish redistribution rights.
    """
    target = desktop_target()
    family = r"(?:[A-Za-z_][A-Za-z0-9_]*\.){2,}[A-Za-z_][A-Za-z0-9_-]*"
    segment = r"[A-Za-z0-9_][A-Za-z0-9_+.-]*"
    if (not all(isinstance(x, str) for x in (ref, wine_version, wine_source))
            or not re.fullmatch(family + r"/x86_64/[A-Za-z0-9_][A-Za-z0-9._-]*", ref)
            or ref.split("/")[0] == EXTENSION or platform_commit != target["platformCommit"]
            or not re.fullmatch(r"11\.[0-9]{1,2}", wine_version)
            or not re.fullmatch(rf"(?:https://[A-Za-z0-9.-]+/)?{segment}(?:/{segment})*", wine_source)):
        raise DesktopError("invalid runtime ref, platform commit or Wine provenance")
    output, platform, wine = map(real_path, (output, platform, wine))
    if output.is_relative_to(platform) or output.is_relative_to(wine):
        raise DesktopError("runtime output must be outside both inputs")
    if output.exists():
        raise FileExistsError(output)
    runner = _wine_files(wine, wine_digest)
    system = _platform_files(platform, platform_digest)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        files = Path(scratch) / "files"
        shutil.copytree(platform, files, symlinks=True, copy_function=copy_file,
                        ignore=lambda path, names: {".ref"} if Path(path) == platform else set())
        if inventory_tree(files, state_snapshot=True) != system:
            raise DesktopError("staged platform changed")
        shutil.copytree(wine, files / "cage", symlinks=True, copy_function=copy_file,
                        ignore=lambda path, names: {"i386-windows"} if Path(path) == wine / "lib/wine" else set())
        verify_inventory(files / "cage", runner)
        _check_executables(files)
        output.mkdir(mode=0o700)
        files = files.rename(output / "files")

    share = files / "share/cage"
    share.mkdir()
    (share / "policy").mkdir()
    sources = {
        "runtime": ref,
        "platform": {"ref": f'{target["platform"]}/x86_64/{target["branch"]}',
                     "commit": platform_commit, "inventorySha256": platform_digest},
        "wine": {"source": wine_source, "version": wine_version, "inventorySha256": wine_digest,
                 "stagedInventorySha256": digest_json(runner)},
    }
    (share / "component-sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    (output / "export").mkdir()
    # Write the descriptor last. Only a fully verified context is exportable.
    (output / "metadata").write_text(
        f"[Runtime]\nname={ref.split('/')[0]}\nruntime={ref}\nsdk={ref}\n\n"
        f"[Extension {EXTENSION}]\ndirectory=share/cage/policy\nversion=1\n"
        "no-autodownload=false\nautodelete=false\n")
    return output
