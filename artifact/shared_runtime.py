"""Stage a complete native Flatpak runtime from independently reviewed inputs."""
from configparser import ConfigParser, Error as ConfigError
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import subprocess

from artifact.desktop import desktop_target
from artifact.storage import real_path
from compat.static_analysis import AnalysisError, pe_file_machine
from runtime.arm64ec import WINE_DLL_DIRECTORY, shared_target
from runtime.desktop_launch import DesktopError, copy_file, digest_json, inventory_tree, verify_inventory
from runtime.shared_flatpak import REF, WINE_VERSION, apply_extra, proton
from runtime.shared_flatpak.policy import COMMIT, EXTENSION, TOOLS


GL_MERGE_DIRS = ("vulkan/icd.d;glvnd/egl_vendor.d;egl/egl_external_platform.d;OpenCL/vendors;"
                 "lib/dri;lib/d3d;lib/gbm;vulkan/explicit_layer.d;vulkan/implicit_layer.d;vdpau")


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
        if mono or expected not in (shared_target()["payloadDigest"], desktop_target("wine-arm64ec")["payloadDigest"]):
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


def _check_elf(path, arch):
    machine = 183 if arch == "aarch64" else 62
    if path.is_symlink() or not path.is_file() or not path.stat().st_mode & 0o111:
        raise DesktopError(f"missing or invalid runtime executable: {path}")
    with path.open("rb") as stream:
        header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != machine.to_bytes(2, "little"):
        raise DesktopError(f"expected {arch} ELF executable: {path}")


def _check_executables(files, arch, *, payload=None):
    arm = arch == "aarch64"
    root = files / "cage" / (WINE_DLL_DIRECTORY if arm else "lib/wine")
    programs = ("wine64", "wineserver64") if arm else ("wine", "wineserver")
    paths = [files / "bin" / name for name in ("bash", "gpgv", "python3", "zenity")]
    if payload:
        paths.extend(payload / name for name in ("depot/pressure-vessel/bin/pv-verify",
                                                  "depot/pressure-vessel/bin/pressure-vessel-wrap",
                                                  "ge/files/bin/wineserver"))
    else:
        paths.extend(files / "cage/bin" / name for name in programs)
    for path in paths:
        if path == files / "bin/python3" and path.is_symlink() and re.fullmatch(r"python3\.[0-9]+", os.readlink(path)):
            path = path.parent / path.readlink()
        _check_elf(path, arch)
    if payload:
        return
    modules = [(root / (arch + "-windows/ntdll.dll"), 0xAA64 if arm else 0x8664)]
    if arm or (root / "i386-windows").exists():
        modules.append((root / "i386-windows/ntdll.dll", 0x14C))
    for path, expected in modules:
        try:
            if path.is_symlink() or pe_file_machine(path) != expected:
                raise DesktopError("unexpected Wine module architecture")
        except (OSError, AnalysisError) as exc:
            raise DesktopError("invalid Wine ntdll.dll") from exc


def _proton_downloads(target, rows):
    arch, release, steam = target["architecture"], target["release"], target["steamRuntime"]
    if not re.fullmatch(r"GE-Proton[0-9]+-[0-9]+", release) or not re.fullmatch(r"4\.0\.[0-9]{8}\.[0-9]+", steam):
        raise DesktopError("expected immutable Proton and Steam runtime releases")
    suffix = "-arm64" if arch == "aarch64" else ""
    assets = (
        (f"{release}-{arch}.tar.gz", f"https://github.com/GloriousEggroll/proton-ge-custom/releases/download/{release}", "ge/"),
        (f"SteamLinuxRuntime_4{suffix}.tar.xz", f"https://repo.steampowered.com/steamrt4/images/{steam}", "depot/"),
    )
    result = []
    for name, base, prefix in assets:
        item = target["archives"].get(name, {})
        size, digest = item.get("size"), item.get("sha256")
        installed = sum(row.get("bytes", 0) for row in rows if row["path"].startswith(prefix))
        if (type(size) is not int or size <= 0 or not installed or not isinstance(digest, str)
                or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise DesktopError("missing or incorrect Proton archive pin")
        result.append(dict(name=name, size=size, sha256=digest, installedSize=installed, url=f"{base}/{name}"))
    return result


def _stage_proton(files, payload, rows, target):
    if (set(payload.iterdir()) != {payload / "ge", payload / "depot"}
            or any((payload / name).is_symlink() for name in ("ge", "depot"))):
        raise DesktopError("expected only GE-Proton and the original Steam depot")
    required = {"ge/proton", "ge/version", "ge/toolmanifest.vdf", "ge/files/bin/wineserver",
                "depot/toolmanifest.vdf", "depot/_v2-entry-point", "depot/pressure-vessel/bin/pv-verify"}
    if not required.issubset(target["pins"]):
        raise DesktopError("missing approved Proton component")
    if digest_json(list(apply_extra.normalized(rows))) != target["extraDigest"]:
        raise DesktopError("unexpected prepared Proton inventory")
    downloads = _proton_downloads(target, rows)
    platform = payload / "depot" / ("steamrt4_platform_" + target["steamRuntime"])
    if not (platform / "files/.ref").is_file() or not (platform / "metadata").is_file():
        raise DesktopError("missing approved Steam runtime platform")
    subprocess.run([payload / "depot/pressure-vessel/bin/pv-verify", payload / "depot"], check=True)
    cage = files / "cage"
    cage.mkdir()
    (cage / "tools").mkdir()
    (cage / "tools/pv").symlink_to(Path("../..") / proton.PV)
    for name in proton.PAYLOADS:
        (cage / name).symlink_to(f"../share/cage/{name}/extra/{name}")
    return downloads


def _stage_preparation(files, platform, arch):
    # Related refs run apply_extra before the parent exists. Use just the
    # bootstrap and archive modules from that same verified platform. Identical
    # files are shared by OSTree across both extensions and the parent.
    lib = platform / "lib" / (arch + "-linux-gnu")
    loader = "ld-linux-aarch64.so.1" if arch == "aarch64" else "ld-linux-x86-64.so.2"
    stdlib, = (platform / "lib").glob("python3.*")
    (files / "bin").mkdir(parents=True)
    (files / "lib").mkdir()
    for name in ("bash", "python3"):
        shutil.copy(platform / "bin" / name, files / "bin" / name)
    for name in (loader, "libc.so.6", "libreadline.so.8", "libtinfo.so.6", "libtinfow.so.6", "libncursesw.so.6",
                 "libm.so.6", "libz.so.1", "liblzma.so.5", f"lib{stdlib.name}.so.1.0"):
        shutil.copy(lib / name, files / "lib" / name)
    (files / "lib" / stdlib.name).mkdir()
    for entry in stdlib.iterdir():
        dest = files / "lib" / stdlib.name / entry.name
        if entry.name in ("collections", "compression", "encodings", "importlib", "json", "pathlib", "re", "urllib"):
            shutil.copytree(entry, dest, ignore=shutil.ignore_patterns("__pycache__"))
        elif entry.name == "lib-dynload":
            dest.mkdir()
            for module in entry.glob("*.so"):
                if module.name.split(".")[0] in ("_bisect", "_blake2", "_heapq", "_json", "_lzma",
                                                  "_md5", "_posixsubprocess", "_random", "_sha1", "_sha2",
                                                  "_sha3", "_struct", "binascii", "fcntl", "math", "select", "zlib"):
                    shutil.copy(module, dest)
        elif entry.suffix == ".py":
            shutil.copy(entry, dest)
    share = files / "share/cage"
    (share / "runtime").mkdir(parents=True)
    shutil.copyfile(apply_extra.__file__, share / "apply_extra.py")
    shutil.copyfile(apply_extra.desktop.__file__, share / "runtime/desktop_inventory.py")
    hook = files / "bin/apply_extra"
    hook.write_text(f"#!/app/lib/{loader} /app/bin/bash\n"
                    f"exec /app/lib/{loader} /app/bin/python3 -I -B -S /app/share/cage/apply_extra.py\n")
    hook.chmod(0o755)


def _stage_payloads(output, ref, arch, rows, downloads):
    from artifact.shared_flatpak import _extension

    for name, item in zip(("ge", "depot"), downloads, strict=True):
        folder = output / name
        files = folder / "files"
        _stage_preparation(files, output / "files", arch)
        source = dict(architecture=arch, directory=name, download=item,
                      stagedInventorySha256=digest_json([row for row in apply_extra.normalized(rows)
                                                        if row["path"].split("/", 1)[0] == name]))
        (files / "share/cage/component-sources.json").write_text(json.dumps(source, indent=2) + "\n")
        extension = proton.PAYLOADS[name]
        _extension(folder, ref, extension, download=item)
        # Bind the hook, bootstrap and archive contract, independently of the
        # first parent that publishes this immutable extension.
        metadata = ConfigParser(interpolation=None)
        metadata.read(folder / "metadata")
        version = digest_json([dict(metadata["Extra Data"]), list(apply_extra.normalized(inventory_tree(files)))])
        (output / "files/share/cage" / name).mkdir()
        yield (f"\n[Extension {extension}]\ndirectory=share/cage/{name}\n"
               f"version={version}\nno-autodownload=false\nautodelete=false\n")


def _runtime_header(ref):
    return f"[Runtime]\nname={ref.split('/')[0]}\nruntime={ref}\nsdk={ref}\n\n"


def _graphics(files, target, proton):
    arch = target["architecture"]

    def gl(name, abi, selector):
        return (f"[Extension org.freedesktop.Platform.{name}]\n{selector}\n"
                f"directory=lib/{abi}-linux-gnu/GL\nsubdirectories=true\nno-autodownload=true\n"
                "autodelete=false\nadd-ld-path=lib\ndownload-if=active-gl-driver\n"
                "enable-if=active-gl-driver\nautoprune-unless=active-gl-driver\n"
                f"merge-dirs={GL_MERGE_DIRS}\n\n")

    if not proton:
        branch = target["branch"]
        return gl("GL", arch, f"versions={branch};{branch}-extra;1.4\nversion=1.4")

    # A private branch named for the reviewed upstream commit selects one
    # deployment. The signed Tools grant binds the actual republished commit.
    def version(name, pin):
        ident, _, commit = pin.partition("=")
        if ident != "org.freedesktop.Platform." + name or not COMMIT.fullmatch(commit):
            raise DesktopError("invalid graphics release")
        return "version=" + commit

    native, = target["runtimeExtensions"]
    result = gl("GL", arch, version("GL.default", native))
    if arch == "x86_64":
        compat, driver = target["extensions"]
        # Freedesktop delegates this path to /app. The runtime owns both ABIs.
        directory = real_path(files / "lib") / "i386-linux-gnu"
        if not directory.is_symlink() or os.path.normpath(Path("/usr/lib") / directory.readlink()) != "/app/lib/i386-linux-gnu":
            raise DesktopError("unexpected platform i386 layout")
        directory.unlink()
        directory.mkdir()
        result += ("[Extension org.freedesktop.Platform.Compat.i386]\n"
                   f"{version('Compat.i386', compat)}\ndirectory=lib/i386-linux-gnu\nadd-ld-path=.\n\n")
        result += gl("GL32", "i386", version("GL32.default", driver))
    return result


def verify_graphics_update(repo, ref, original, replacement, *, gl, gl32=None):
    """Check authenticated parent commits before issuing an app-specific grant.

    Supply (old, new) upstream branch selectors for each ABI. The separate
    Tools approval binds the actual republished extension commits.
    """
    match = REF.fullmatch(ref)
    if not match or not gl or (match["architecture"] == "x86_64") != (gl32 is not None):
        raise DesktopError("unexpected graphics architecture")

    def parent(commit):
        if not COMMIT.fullmatch(commit):
            raise DesktopError("expected a pinned runtime commit")
        cmd = ["ostree", f"--repo={repo}"]
        # Directory tree and directory metadata checksums cover all of /files.
        tree = subprocess.check_output([*cmd, "ls", "-dC", commit, "/files"])
        return tree, subprocess.check_output([*cmd, "cat", commit, "/metadata"])

    tree, before = parent(original)
    other, after = parent(replacement)
    if not tree.startswith(b"d") or tree != other:
        raise DesktopError("runtime files changed")
    # Use strict parsing only to reject ambiguous input. Compare the actual
    # bytes to preserve spelling, whitespace and every unrelated field.
    metadata = ConfigParser(interpolation=None)
    try:
        metadata.read_string(before.decode())
    except (ConfigError, UnicodeError) as exc:
        raise DesktopError("invalid runtime metadata") from exc
    header = _runtime_header(ref).encode()
    if not before.startswith(header) or any("versions" in section for section in metadata.values()):
        raise DesktopError("unexpected runtime metadata")
    expected = before
    for name, pair in (("GL", gl), ("GL32", gl32)):
        if pair is None:
            continue
        old, new = pair
        section = f"Extension org.freedesktop.Platform.{name}"
        prefix = f"\n[{section}]\nversion="
        field = f"{prefix}{old}\n".encode()
        if (not COMMIT.fullmatch(old) or not COMMIT.fullmatch(new) or before.count(field) != 1
                or metadata.get(section, "version", fallback=None) != old):
            raise DesktopError("unexpected graphics selector")
        expected = expected.replace(field, f"{prefix}{new}\n".encode())
    if expected == before or expected != after:
        raise DesktopError("expected only the reviewed graphics changes")


def stage_runtime(output, platform, wine, ref, *, platform_commit, platform_digest,
                  wine_digest, wine_source, wine_version, mono=None, provider=None):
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
    ge = proton.lock(provider) if provider else None
    if provider and (not ge or mono is not None or ge["architecture"] != arch
                     or (wine_version, wine_source, wine_digest) != (ge["version"], ge["release"], ge["payloadDigest"])):
        raise DesktopError("unqualified shared Proton runtime")
    target = ge or desktop_target("wine-arm64ec" if arm else "wine")
    if not ge and arm and (mono is not None or wine_version != target["version"] or wine_source != target["baseSource"]):
        raise DesktopError("unqualified shared ARM runtime inputs")
    family = r"(?:[A-Za-z_][A-Za-z0-9_]*\.){2,}[A-Za-z_][A-Za-z0-9_-]*"
    segment = r"[A-Za-z0-9_][A-Za-z0-9_+.-]*"
    if (not all(isinstance(x, str) for x in (ref, wine_version, wine_source))
            or not re.fullmatch(family + "/" + target["architecture"] + r"/[A-Za-z0-9_][A-Za-z0-9._-]*", ref)
            or ref.split("/")[0] in (EXTENSION, TOOLS, *proton.PAYLOADS.values()) or platform_commit != target["platformCommit"]
            or not ge and not WINE_VERSION.fullmatch(wine_version)
            or not re.fullmatch(rf"(?:https://[A-Za-z0-9.-]+/)?{segment}(?:/{segment})*", wine_source)):
        raise DesktopError("invalid runtime ref, platform commit or Wine provenance")
    output, platform, wine = map(real_path, (output, platform, wine))
    if output.is_relative_to(platform) or output.is_relative_to(wine):
        raise DesktopError("runtime output must be outside both inputs")
    if output.exists():
        raise FileExistsError(output)
    if ge:
        if not ge.get("archives") or not ge.get("extraDigest") or not ge.get("steamRuntime"):
            raise DesktopError("expected pinned Proton extra data")
        runner = inventory_tree(wine, state_snapshot=True)
        if digest_json(runner) != wine_digest or platform_digest != ge["platformDigest"]:
            raise DesktopError("unexpected Proton or platform inventory")
        proton.verify(wine, ge)
    else:
        runner = _wine_files(wine, wine_digest, mono=mono is not None, arm=arm)
    system = _platform_files(platform, platform_digest, arch)
    with tempfile.TemporaryDirectory(dir=output.parent) as scratch:
        files = Path(scratch) / "files"
        shutil.copytree(platform, files, symlinks=True, copy_function=copy_file,
                        ignore=lambda path, names: {".ref"} if Path(path) == platform else set())
        if inventory_tree(files, state_snapshot=True) != system:
            raise DesktopError("staged platform changed")
        staged = files / "cage"
        if ge:
            _check_executables(files, arch, payload=wine)
            downloads = _stage_proton(files, wine, runner, ge)
        else:
            shutil.copytree(wine, staged, symlinks=True, copy_function=copy_file)
            verify_inventory(staged, runner)
        if arm and not ge:
            from builder.flatpak import _wine_graphics_names
            for member in (staged / "bin").iterdir():
                if member.name not in {"wine", "wineserver", "wine64", "wineserver64", "wineboot", "winecfg"}:
                    member.unlink()
            _wine_graphics_names(staged / WINE_DLL_DIRECTORY)
            runner = inventory_tree(staged)
        if not ge:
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
    if ge:
        sources["proton"] = dict(sources.pop("wine"), downloads=downloads,
                                 stagedInventorySha256=ge["extraDigest"], steamRuntime=ge["steamRuntime"])
        extensions = "".join(_stage_payloads(output, ref, arch, runner, downloads))
    else:
        sources["wine"]["stagedInventorySha256"] = digest_json(runner)
    (share / "component-sources.json").write_text(json.dumps(sources, indent=2) + "\n")
    # Finish runtime metadata only after verifying both inputs.
    (output / "metadata").write_text(
        f"{_runtime_header(ref)}{_graphics(files, target, ge is not None)}"
        f"[Extension {EXTENSION}]\ndirectory=share/cage/policy\nversion=1\n"
        "no-autodownload=false\nautodelete=false\n")
    if ge:
        with (output / "metadata").open("a") as metadata:
            metadata.write(extensions)
            metadata.write(f"\n[Extension {TOOLS}]\ndirectory={proton.PV}/bin\nversion=1\n"
                           "no-autodownload=false\nautodelete=false\n")
    (output / "export").mkdir()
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
