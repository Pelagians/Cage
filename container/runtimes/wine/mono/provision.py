#!/usr/bin/env python3
"""Stage the hash-locked shared distribution, never execute Wine or an MSI.

The output must be new. Archive ownership, links, devices and unsafe paths are
rejected, not restored. Only newly created build inputs receive normalized
timestamps; historical artifacts are read with O_NOATIME/O_NOFOLLOW.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import ssl
import stat
import struct
import tarfile
import urllib.parse
import urllib.request


READ = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
LOCK = Path(__file__).with_name("lock.json")


def read_lock(path=LOCK):
    with os.fdopen(os.open(path, READ), "rb") as stream:
        return json.load(stream)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


class HTTPSOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname not in {
            "github.com", "release-assets.githubusercontent.com",
            "objects.githubusercontent.com",
        }:
            raise ValueError("Unqualified artifact redirect")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def download(path, lock):
    opener = urllib.request.build_opener(
        HTTPSOnly(), urllib.request.HTTPSHandler(context=ssl.create_default_context())
    )
    request = urllib.request.Request(lock["archiveUrl"], headers={"User-Agent": "Cage-Wine-Mono"})
    digest = hashlib.sha256()
    count = 0
    with opener.open(request, timeout=60) as response:
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                               os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), "wb") as stream:
            while chunk := response.read(1024 * 1024):
                count += len(chunk)
                if count > lock["archiveBytes"]:
                    raise ValueError("Artifact length exceeded")
                digest.update(chunk)
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
    if count != lock["archiveBytes"] or digest.hexdigest() != lock["archiveSha256"]:
        raise ValueError("Artifact length/hash mismatch")


def stage(archive, output, lock):
    archive, output = Path(archive), Path(output)
    if os.path.lexists(output):
        raise ValueError("Output must be absent")
    records = []
    seen = set()
    total = 0
    before = archive.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size != lock["archiveBytes"]:
        raise ValueError("Artifact shape/length mismatch")
    with os.fdopen(os.open(archive, READ | os.O_NOATIME), "rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if digest != lock["archiveSha256"]:
            raise ValueError("Artifact hash mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:xz") as package:
            members = []
            # Validate every header before creating output.
            for member in package:
                members.append(member)
                if len(members) > min(lock["archiveMembers"], lock["maximumMembers"]):
                    raise ValueError("Archive member bound")
                path = PurePosixPath(member.name)
                if (path.is_absolute() or not path.parts or
                        path.parts[0] != lock["topLevelDirectory"] or
                        any(p in ("", ".", "..") for p in member.name.rstrip("/").split("/")) or
                        "\\" in member.name or any(ord(c) < 32 for c in member.name) or
                        member.name in seen or not (member.isdir() or member.isfile())):
                    raise ValueError("Unsafe, duplicate or nonregular archive member")
                seen.add(member.name)
                if not 0 <= member.size <= lock["maximumFileBytes"]:
                    raise ValueError("Archive file bound")
                total += member.size
                if total > lock["maximumLogicalBytes"]:
                    raise ValueError("Archive logical bound")
            if len(members) != lock["archiveMembers"]:
                raise ValueError("Archive member count mismatch")
            if total != lock["logicalBytes"]:
                raise ValueError("Archive logical length mismatch")
            required = {lock["topLevelDirectory"] + "/" + name for name in lock["requiredFiles"]}
            regular = {m.name for m in members if m.isfile()}
            if not required <= regular:
                raise ValueError("Required shared runtime/support files missing")
            output.mkdir(mode=0o755)
            # Keep compressed-stream order: sorting members here can cause an
            # xz restart/re-decompression for every backward seek. Deterministic
            # output metadata and the sorted manifest do not require sorted I/O.
            for member in members:
                target = output.joinpath(*PurePosixPath(member.name).parts)
                if member.isdir():
                    target.mkdir(mode=0o755, parents=True, exist_ok=True)
                    records.append({"path": member.name, "directory": True, "mode": 0o755})
                    continue
                target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
                mode = 0o755 if member.mode & 0o111 else 0o644
                digest = hashlib.sha256()
                count = 0
                with package.extractfile(member) as source:
                    with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                                           os.O_NOFOLLOW | os.O_CLOEXEC, mode), "wb") as dest:
                        os.fchmod(dest.fileno(), mode)
                        while chunk := source.read(1024 * 1024):
                            count += len(chunk)
                            if count > member.size:
                                raise ValueError("Member expanded beyond declared size")
                            digest.update(chunk)
                            dest.write(chunk)
                if count != member.size:
                    raise ValueError("Short archive member")
                records.append({"path": member.name, "directory": False, "mode": mode,
                                "bytes": count, "sha256": digest.hexdigest()})
            for relative, machine in (("bin/libmono-2.0-x86.dll", 0x14C),
                                      ("bin/libmono-2.0-x86_64.dll", 0x8664)):
                with os.fdopen(os.open(output / lock["topLevelDirectory"] / relative, READ), "rb") as pe:
                    head = pe.read(64)
                    if len(head) != 64 or head[:2] != b"MZ":
                        raise ValueError("Mono runtime is not PE")
                    pe.seek(struct.unpack_from("<I", head, 60)[0])
                    header = pe.read(6)
                    if header[:4] != b"PE\0\0" or struct.unpack_from("<H", header, 4)[0] != machine:
                        raise ValueError("Mono runtime architecture mismatch")
        after = os.fstat(stream.fileno())
        fields = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_atime_ns")
        if any(getattr(before, f) != getattr(after, f) for f in fields):
            raise ValueError("Artifact changed during staging")
    # Normalize only newly generated inputs, never the verified source archive.
    for record in sorted(records, key=lambda r: len(PurePosixPath(r["path"]).parts), reverse=True):
        path = output / record["path"]
        if record["directory"]:
            os.chmod(path, 0o755, follow_symlinks=False)
        os.utime(path, (lock["sourceDateEpoch"], lock["sourceDateEpoch"]), follow_symlinks=False)
    os.chmod(output, 0o755, follow_symlinks=False)
    os.utime(output, (lock["sourceDateEpoch"], lock["sourceDateEpoch"]), follow_symlinks=False)
    records.sort(key=lambda r: r["path"])
    return {"schema": "cage.wine-mono-staged/v1", "archiveSha256": lock["archiveSha256"],
            "version": lock["version"], "logicalBytes": total, "members": records,
            "manifestSha256": hashlib.sha256(canonical(records)).hexdigest(),
            "sourceDateEpoch": lock["sourceDateEpoch"], "WineOrMsiExecuted": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--archive", type=Path)
    source.add_argument("--download", action="store_true")
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    lock = read_lock()
    archive = args.archive
    if args.download:
        archive = args.output.parent / ("wine-mono-" + lock["version"] + "-x86.tar.xz")
        download(archive, lock)
    receipt = stage(archive, args.output, lock)
    if args.receipt:
        with os.fdopen(os.open(args.receipt, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                               os.O_NOFOLLOW | os.O_CLOEXEC, 0o600), "wb") as stream:
            stream.write(canonical(receipt) + b"\n")
    if args.download:
        archive.unlink()  # Only this invocation's verified build-time download.
    print(json.dumps({k: v for k, v in receipt.items() if k != "members"}, sort_keys=True))


if __name__ == "__main__":
    main()
