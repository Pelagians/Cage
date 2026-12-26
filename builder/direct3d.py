"""Prepare only pinned Direct3D DLLs on the host, before running Wine."""
from __future__ import annotations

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
from core.modules.direct3d import Direct3DModule, RELEASES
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
            for project, member, spec in module.payloads():
                wanted.setdefault(project, {})[member] = spec["sha256"]

    root = Path(cache_dir) if cache_dir else Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "cage"
    for project, members in wanted.items():
        release = RELEASES[project]
        data = _archive(release, root / "direct3d")
        if release.url.endswith(".zst"):
            try:
                data = subprocess.run(["zstd", "-dc"], input=data, stdout=subprocess.PIPE,
                                      timeout=60, check=True).stdout
            except (FileNotFoundError, subprocess.SubprocessError) as exc:
                raise ValueError("VKD3D-Proton requires zstd on the build host") from exc
        try:
            _extract(data, project, release, members, directory)
        except (EOFError, tarfile.TarError, KeyError) as exc:
            raise ValueError(f"invalid {project} archive: {exc}") from exc


def _extract(data, project, release, members, directory):
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member, digest in members.items():
            entry = archive.getmember(f"{project}-{release.version}/{member}")
            if not entry.isfile() or not 0 < entry.size <= 32 * 1024**2:
                raise ValueError(f"invalid Direct3D member: {member}")
            payload = archive.extractfile(entry).read()
            if hashlib.sha256(payload).hexdigest() != digest:
                raise ValueError(f"Direct3D DLL SHA-256 mismatch: {member}")
            _, machine, _, _, flags = pe_identity(payload)
            if machine != (0x8664 if member.startswith("x64/") else 0x14c) or not flags & 0x2000:
                raise ValueError(f"wrong Direct3D DLL architecture or type: {member}")
            path = directory / member
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("xb") as output:
                output.write(payload)


def verify_install(manifest, prefix):
    """Catch overwritten DLLs and conflicting app-local copies before sealing."""
    executables = [e["executable"] for e in manifest.entrypoints]
    if manifest.launch:
        executables.append(manifest.launch.entrypoint)
    app_dirs = {path.replace("\\", "/").rsplit("/", 1)[0] for path in executables if path[:2].lower() == "c:"}
    for module in manifest.modules:
        if not isinstance(module, Direct3DModule):
            continue
        for _, member, spec in module.payloads():
            name = member.split("/")[1]
            target = prefix_target(prefix, f"C:/windows/{spec['target']}/{name}")
            if not target.is_file() or sha256_file(target) != spec["sha256"]:
                raise ValueError(f"missing or changed Direct3D DLL: {target}")
            for directory in app_dirs:
                local = prefix_target(prefix, f"{directory}/{name}")
                if local.exists() and directory.lower() not in {"c:/windows/system32", "c:/windows/syswow64"}:
                    raise ValueError(f"app-local DLL shadows Direct3D module: {local}")
