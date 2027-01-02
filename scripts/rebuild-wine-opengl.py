#!/usr/bin/env python3
"""Build a verified WoW64 OpenGL module for a fresh ARM64 runner staging tree."""
import argparse
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime.arm64ec import sha256_file
from runtime.desktop_launch import _real_path, copy_file

PATCH = ROOT / "runtime/patches/wine-wow64-explicit-flush.patch"
LOCK = ROOT / "runtime/vendor/wine-opengl/source.json"
CFLAGS = ["gcc", "-I.", "-I../../include", "-D__WINESRC__", "-D_OPENGL32_", "-DWINE_UNIX_LIB",
          "-D_GNU_SOURCE", "-fshort-wchar", "-O2", "-fno-strict-aliasing"]


def verify(path, digest):
    if path.is_symlink() or not path.is_file() or sha256_file(path) != digest:
        raise ValueError(f"unexpected input or output: {path}")


def extract(archive, pin, dest, paths):
    verify(archive, pin["sha256"])
    dest.mkdir()
    subprocess.run(["tar", "xzf", archive, "--strip-components=1", "--wildcards",
                    *("*/" + path for path in paths)], cwd=dest, check=True)


def prepare(name, pin, sources, work):
    wine = work / "wine"
    paths = ["include/*", "dlls/opengl32/*"]
    if name != "wine":
        paths.append("dlls/winevulkan/*")
    extract(sources / f"{name}.tar.gz", pin, wine, paths)
    if "downstream" in pin:
        # GE adds OpenGL calls. Preserve the order of its native and WoW64 tables.
        downstream = pin["downstream"]
        custom = work / "custom"
        extract(sources / "custom.tar.gz", downstream, custom, downstream["patches"])
        for patch in downstream["patches"]:
            subprocess.run(["git", "apply", "--include=dlls/opengl32/unix*",
                            "--include=include/wine/opengl_driver.h", "--include=include/wine/wgl.h",
                            custom / patch], cwd=wine, check=True,
                           env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(work)))
    if name != "wine":
        (wine / "dlls/vulkan-1").mkdir()
        subprocess.run([sys.executable, "make_vulkan", "-x", "vk.xml", "-X", "video.xml"],
                       cwd=wine / "dlls/winevulkan", check=True, env=dict(os.environ, XDG_CACHE_HOME=str(work)))
    gl = wine / "dlls/opengl32"
    (gl / "config.h").write_text("#define _GNU_SOURCE 1\n")
    return gl


def probe(gl, expected):
    subprocess.run([*CFLAGS, "-DWINE_NO_TRACE_MSGS", "-DWINE_NO_DEBUG_MSGS", "-ffunction-sections",
                    "-fdata-sections", "-Wl,--gc-sections", ROOT / "tests/probes/wine_opengl_flush.c",
                    "-o", "probe"], cwd=gl, check=True)
    status = subprocess.run(["./probe"], cwd=gl).returncode
    if status != expected:
        raise ValueError(f"flush probe returned {status}, expected {expected}")


def check_tables(module, expected):
    symbols = subprocess.check_output(["readelf", "--dyn-syms", "-W", module], text=True)
    for symbol in ("__wine_unix_call_funcs", "__wine_unix_call_wow64_funcs"):
        sizes = [line.split()[2] for line in symbols.splitlines() if line.endswith(" " + symbol)]
        if sizes != [str(expected)]:
            raise ValueError(f"incompatible {symbol} in {module}")


def verify_runner(dlls, pin):
    for relative, digest in pin["inputs"].items():
        verify(_real_path(dlls, relative), digest)


def main():
    lock = json.loads(LOCK.read_text())
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runner", choices=lock["runners"])
    parser.add_argument("dlls", type=Path, help="runner directory containing aarch64-unix")
    parser.add_argument("sources", type=Path, help="directory of offline source archives")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path, help="new module file, must not exist")
    mode.add_argument("--stage", action="store_true", help="replace opengl32.so in an unsealed build tree")
    args = parser.parse_args()
    if platform.machine() != "aarch64" or sys.platform != "linux":
        parser.error("requires aarch64 Linux")
    if args.output and (args.output.exists() or args.output.is_symlink()):
        parser.error("refusing to overwrite output")
    pin = lock["runners"][args.runner]
    verify(PATCH, lock["patchSha256"])
    verify_runner(args.dlls, pin)
    unix = args.dlls.absolute() / "aarch64-unix"
    original = unix / "opengl32.so"
    check_tables(original, pin["tableBytes"])
    destination = args.output or original
    with tempfile.TemporaryDirectory(dir=destination.absolute().parent) as tmp:
        gl = prepare(args.runner, pin, args.sources.absolute(), Path(tmp))
        probe(gl, 7)
        subprocess.run(["patch", "--batch", "-F0", "-p1", "-i", PATCH], cwd=gl.parents[1], check=True)
        probe(gl, 0)
        module = gl / "opengl32.so"
        subprocess.run([*CFLAGS, "-fPIC", "-fvisibility=hidden", "-shared", "-Wl,-z,defs",
                        "-Wl,-z,now", "-Wl,-z,relro", "unix_thunks.c", "unix_wgl.c", f"-L{unix}",
                        "-l:ntdll.so", "-l:win32u.so", "-lpthread", "-o", module], cwd=gl, check=True)
        check_tables(module, pin["tableBytes"])
        verify(module, pin["outputSha256"])
        verify_runner(args.dlls, pin)
        if args.stage:
            # Never modify a shared inode or publish a partial module.
            module.chmod(original.stat().st_mode & 0o777)
            os.replace(module, original)
        else:
            copy_file(module, destination)
    print(pin["version"], pin["outputSha256"], destination)


if __name__ == "__main__":
    main()
