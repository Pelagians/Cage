#!/usr/bin/env python3
"""Rebuild UMU and pressure-vessel helper files in a network-disabled Linux sandbox."""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from core.sources import sha256_file
from runtime.desktop_launch import inventory_tree


def check(actual, expected, label):
    if actual != expected:
        raise ValueError(f"{label}: expected {expected}, got {actual}")


def checked(path, expected):
    check(sha256_file(path), expected, path)
    return path


def run(*args, **kwargs):
    subprocess.run(args, check=True, **kwargs)


def source(inputs, work, lock):
    """Import a single pre-fetched Git snapshot. Never initialize submodules."""
    src = work / lock["id"]
    upstream = lock["source"]
    git = ["git", "-C", src]
    run("git", "init", "-q", src)
    cache = inputs / (lock["id"] + ".git")
    run(*git, "-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", "--depth=1",
        cache.as_uri(), upstream["commit"])
    run(*git, "checkout", "-q", "--detach", "FETCH_HEAD")
    check(subprocess.check_output([*git, "rev-parse", "HEAD", "HEAD^{tree}"], text=True).split(),
          [upstream["commit"], upstream["tree"]], lock["id"])
    for patch in lock["patches"]:
        path = checked(ROOT / "runtime/patches/ge" / patch["path"], patch["sha256"])
        check(path.read_bytes().splitlines()[0].split()[1].decode(), patch["commit"], path)
        run(*git, "apply", "--index", path)
    check(subprocess.check_output([*git, "write-tree"], text=True).strip(), lock["tree"], src)
    os.environ["SOURCE_DATE_EPOCH"] = str(lock["sourceDateEpoch"])
    return src


def launcher(src, inputs, out, lock):
    # Upstream's --user-install target builds the Hatchling wheel, vendors its
    # dependencies plus truststore, and copies the package entry point to root.
    tools = src.parent / "build-tools"
    for name, digest in lock["build"].items():
        with zipfile.ZipFile(checked(inputs / name, digest)) as z:
            z.extractall(tools)
    run("python3", "-S", "-m", "hatchling", "build", "-t", "wheel", cwd=src,
        env=dict(os.environ, PYTHONPATH=str(tools)))
    wheel = src / f'dist/umu_launcher-{lock["source"]["version"]}-py3-none-any.whl'
    members = {"__main__.py": (src / "umu/__main__.py").read_bytes()}
    for path in [wheel, *(checked(inputs / n, h) for n, h in lock["runtime"].items())]:
        with zipfile.ZipFile(path) as z:
            for item in z.infolist():
                if item.is_dir():
                    continue
                name = item.filename
                if name in members or name.endswith((".so", ".pyc")) or ".data/" in name:
                    raise ValueError(f"unexpected wheel member: {name}")
                members[name] = z.read(item)
    check(members["umu/__main__.py"], members["__main__.py"], "zipapp entry point")
    # zipapp.create_archive depends on filesystem enumeration order.
    path = out / "umu-run"
    path.write_bytes(b"#!/usr/bin/env python3\n")
    with zipfile.ZipFile(path, "a") as archive:
        for name in sorted(members):
            item = zipfile.ZipInfo(name, time.gmtime(lock["sourceDateEpoch"])[:6])
            item.external_attr = 0o100644 << 16
            archive.writestr(item, members[name], compress_type=zipfile.ZIP_DEFLATED)
    path.chmod(0o755)
    checked(path, lock["sha256"])
    run("python3", "-I", "-S", path, "--version")


def sdk(inputs, target):
    # Extract Fedora build requirements privately, preserving the host.
    # The linker hashes the temporary RPATH into the ELF build ID before installation.
    # Use a fixed name in the sandbox's private /tmp.
    sdk = Path("/tmp/cage-sdk")
    sdk.mkdir()
    for name, digest in target["rpms"].items():
        rpm = checked(inputs / name, digest)
        with subprocess.Popen(["rpm2cpio", rpm], stdout=subprocess.PIPE) as stream:
            run("cpio", "--quiet", "-idmu", "--no-absolute-filenames", stdin=stream.stdout, cwd=sdk)
        check(stream.returncode, 0, name)
    usr = sdk / "usr"
    for pc in usr.glob("*/pkgconfig/*.pc"):
        pc.write_text(pc.read_text().replace("=/usr", "=" + str(usr)))
    for link in (usr / "lib64").glob("*.so"):
        if link.is_symlink() and not link.exists():
            lib = Path("/usr/lib64") / link.readlink()
            if lib.is_file():
                link.with_name(lib.name).symlink_to(lib)
    os.environ.update(PATH=f"{usr}/bin:/usr/bin:/bin", LD_LIBRARY_PATH=f"{usr}/lib64",
                      PYTHONPATH=f"{usr}/lib/python3.14/site-packages",
                      PKG_CONFIG_PATH=f"{usr}/lib64/pkgconfig:{usr}/share/pkgconfig")


def pressure_vessel(src, inputs, out, lock, target, jobs):
    work = src.parent
    sdk(inputs, target)
    build = work / "build"
    os.environ["CFLAGS"] = f"-ffile-prefix-map={work}=/usr/src/cage"
    run("meson", "setup", build, src, "--prefix=/usr", "--libdir=lib", "--libexecdir=libexec",
        "--buildtype=release", "--wrap-mode=nodownload", "-Dpressure_vessel=true",
        "-Dui=disabled", "-Dman=disabled", "-Dgtk_doc=disabled", "-Dintrospection=disabled",
        "-Dversion=" + lock["source"]["version"])
    run("ninja", "-C", build, "-j", str(jobs))
    # Use Meson's installed ELF, with its build-only search paths removed.
    run("meson", "install", "-C", build, "--destdir", work / "install", "--no-rebuild",
        "--skip-subprojects", "--tags", "runtime")
    wrapper, = (work / "install").rglob("pressure-vessel-wrap")
    # The relocatable install places this source script next to the real ELF.
    unruntime = src / "pressure-vessel/pressure-vessel-unruntime"
    for path, pin in ((wrapper, target["wrapperSha256"]), (unruntime, lock["unruntimeSha256"])):
        shutil.copyfile(checked(path, pin), out / path.name)
        (out / path.name).chmod(0o755)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True, help="new private directory")
    parser.add_argument("--jobs", type=int, choices=range(1, 9), default=2)
    components = ("umu-launcher", "steam-runtime-tools")
    parser.add_argument("--component", choices=components, help="build just this component")
    args = parser.parse_args()
    work, inputs = args.work.resolve(), args.inputs.resolve()
    work.mkdir()
    os.umask(0o022)
    os.environ.clear()
    os.environ.update(HOME=str(work), PATH="/usr/bin:/bin", LANG="C.UTF-8", TZ="UTC",
                      PYTHONDONTWRITEBYTECODE="1", GIT_CONFIG_NOSYSTEM="1", GIT_ALLOW_PROTOCOL="file")
    out = work / "helpers"
    out.mkdir()
    sources = {}
    for name in ([args.component] if args.component else components):
        path = ROOT / "runtime/vendor" / name / "source.json"
        lock = json.loads(path.read_bytes())
        check(lock["id"], name, path)
        target = lock["targets"][platform.machine()]
        for binary, digest in target["tools"].items():
            checked(Path(binary), digest)
        src = source(inputs, work, lock)
        if name == "umu-launcher":
            launcher(src, inputs, out, lock)
            files = ("umu-run",)
        else:
            pressure_vessel(src, inputs, out, lock, target, args.jobs)
            files = ("pressure-vessel-wrap", "pressure-vessel-unruntime")
        for file in files:
            os.utime(out / file, (lock["sourceDateEpoch"],) * 2)
        sources[name] = sha256_file(path)
    receipt = {"architecture": platform.machine(), "inventory": inventory_tree(out), "sources": sources}
    (work / "receipt.json").write_text(json.dumps(receipt, indent=2) + "\n")


if __name__ == "__main__":
    main()
