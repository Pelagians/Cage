"""Prepare only pinned Direct3D DLLs on the host, before running Wine."""
from __future__ import annotations

import gzip
import hashlib
from http.client import HTTPException
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from urllib.request import Request

from compat.static_analysis import pe_identity
from core.modules.direct3d import Direct3DModule, Release
from core.sources import open_publisher_download, sha256_file
from core.windows_paths import prefix_target


def _archive(release, cache):
    cache.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = cache / release.sha256
    if cache.is_symlink() or path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError(f"unsafe Direct3D cache entry: {path}")
    cached = path.exists()
    if cached:
        with path.open("rb") as stream:
            data = stream.read(release.size + 1)
    else:
        request = Request(release.url, headers={"User-Agent": "Cage-Direct3D"})
        try:
            with open_publisher_download(request, timeout=90) as response:
                if not response.geturl().startswith("https://"):
                    raise ValueError("Direct3D download redirected outside HTTPS")
                data = response.read(release.size + 1)
        except (HTTPException, OSError) as exc:
            raise ValueError(f"cannot download {release.url}: {exc}") from exc
    if len(data) != release.size or hashlib.sha256(data).hexdigest() != release.sha256:
        raise ValueError(f"Direct3D archive size or SHA-256 mismatch: {path if cached else release.url}")
    if not cached:
        with tempfile.TemporaryDirectory(dir=cache) as scratch:
            temp = Path(scratch) / "archive"
            temp.write_bytes(data)
            temp.replace(path)
    return data


def stage(manifest, directory, cache_dir=None):
    """Keep the host cache out of the build sandbox. Never run upstream setup scripts."""
    wanted = {}
    for module in manifest.modules:
        if isinstance(module, Direct3DModule):
            for project, release, member, spec in module.payloads():
                _, members = wanted.setdefault(project, (release, {}))
                members[member] = spec["sha256"]

    root = Path(cache_dir) if cache_dir else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "cage"
    for project, (release, members) in wanted.items():
        data = _archive(release, root / "direct3d")
        for member, payload in dlls(data, project, release, members):
            if hashlib.sha256(payload).hexdigest() != members[member]:
                raise ValueError(f"Direct3D DLL SHA-256 mismatch: {member}")
            path = directory / member
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(payload)


def _unpack(data, zstd):
    limit = 128 * 1024**2
    if zstd:
        try:
            with tempfile.TemporaryFile() as source:
                source.write(data)
                source.seek(0)
                with subprocess.Popen(["zstd", "-dc", "-M128MB"], stdin=source, stdout=subprocess.PIPE) as proc:
                    raw = proc.stdout.read(limit + 1)
                    if len(raw) > limit:
                        proc.kill()
                    if proc.wait(timeout=60):
                        raise ValueError("invalid or oversized VKD3D-Proton archive")
        except (FileNotFoundError, subprocess.SubprocessError) as exc:
            raise ValueError("VKD3D-Proton requires zstd on the build host") from exc
    else:
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as stream:
            raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("oversized Direct3D archive")
    return raw


def dlls(data: bytes, project: str, release: Release, members):
    """Only read the allowlisted PEs. Share validation with release discovery."""
    root = f"{project}-{release.version}/"
    expected = {root + member: member for member in members}
    seen = set()
    try:
        raw = _unpack(data, release.url.endswith(".zst"))
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            for index, entry in enumerate(archive):
                if index >= 1024:
                    raise ValueError("too many Direct3D archive entries")
                if entry.name not in expected:
                    continue
                member = expected[entry.name]
                if member in seen or not entry.isfile() or not 0 < entry.size <= 32 * 1024**2:
                    raise ValueError(f"invalid Direct3D member: {member}")
                seen.add(member)
                payload = archive.extractfile(entry).read()
                _, machine, _, _, flags = pe_identity(payload)
                if machine != (0x8664 if member.startswith("x64/") else 0x14c) or not flags & 0x2000:
                    raise ValueError(f"wrong Direct3D DLL architecture or type: {member}")
                yield member, payload
    except (EOFError, gzip.BadGzipFile, tarfile.TarError) as exc:
        raise ValueError(f"invalid {project} archive: {exc}") from exc
    if seen != set(members):
        raise ValueError(f"missing {project} DLLs: {sorted(set(members) - seen)}")


def verify_install(manifest, prefix):
    """Catch overwritten DLLs and conflicting app-local copies before sealing."""
    executables = [e["executable"] for e in manifest.entrypoints]
    if manifest.launch:
        executables.append(manifest.launch.entrypoint)
    app_dirs = {path.replace("\\", "/").rsplit("/", 1)[0] for path in executables if path[:2].lower() == "c:"}
    checked_local = set()
    for module in manifest.modules:
        if not isinstance(module, Direct3DModule):
            continue
        for _, _, member, spec in module.payloads():
            name = member.split("/")[1]
            target = prefix_target(prefix, f"C:/windows/{spec['target']}/{name}")
            if not target.is_file() or sha256_file(target) != spec["sha256"]:
                raise ValueError(f"missing or changed Direct3D DLL: {target}")
            if name in checked_local:
                continue
            checked_local.add(name)
            for directory in app_dirs:
                local = prefix_target(prefix, f"{directory}/{name}")
                if local.exists() and directory.lower() not in {"c:/windows/system32", "c:/windows/syswow64"}:
                    raise ValueError(f"app-local DLL shadows Direct3D module: {local}")
