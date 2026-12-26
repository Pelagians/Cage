"""Offline, lab-only admission of reviewed 11.22 Wine Builder fixtures."""
import json
import shutil
from pathlib import Path
import sys
import tarfile
import tempfile

from runtime.desktop_launch import digest_json, inventory_tree
from runtime.release_candidate import digest, uploaded_asset

REPO = "jfacemyer/Affinity-on-Linux-Wine-Builder"
ROOT = "ElementalWarrior-wine-11.22"
PINS = {
    "11.22-r3": (464778627, 817451483, "c452de2fc9e6c5a247ea7bd3df2f4e0fedae3e60",
                 ROOT + ".tar.xz", 111888128, "b7fdbcb00e90e420a6f725ef5e60da0d1d829f2d747dfc2431789960a102082f"),
    "11.22-r4": (470686609, 901124539, "9b80d5bc4695d7645778928f4984ad5aa0edfac4",
                 "AoL-Manager-Wine-11.22-r4.tar.xz", 111892108,
                 "9fb2dd34af92243be35b55ff787ef08ebd28ab8e151da2ff1428e55924077c03"),
}


# Hashes of the subset measured in the isolated architecture and dependency audit.
PAYLOADS = {
    "11.22-r3": "d3e080d6c1df3a245c1d138a9fcce10583b2543e1f434c67ac522b71df4e6880",
    "11.22-r4": "1ffd21c110b1aa6d91b24fca4a036ada449c90fbd4ede91d42db2c744240f55e",
}


def reviewed(tag, release, ref):
    rid, aid, commit, name, size, sha = PINS[tag]
    if (release["id"] != rid or release["tag_name"] != tag or release["draft"]
            or ref["ref"] != "refs/tags/" + tag or ref["object"]["type"] != "commit"
            or ref["object"]["sha"] != commit):
        raise ValueError("unexpected release or tag")
    asset = uploaded_asset(release, REPO, tag, name)
    if asset["id"] != aid or asset["size"] != size or asset["digest"] != "sha256:" + sha:
        raise ValueError("unexpected asset")
    # The tag identifies the builder, without attesting the Wine source tree.
    return dict(family=REPO, wine="11.22", tag=tag, builderRevision=commit,
                releaseId=rid, assetId=aid, name=name, size=size, sha256=sha)


def unpack(archive, directory):
    """Allow only ordered directories, regular files and sibling symlinks."""
    dirs, seen, total = set(), set(), 0
    for member in archive:
        name = member.name
        path = Path(name)
        total += member.size
        if (not path.parts or path.parts[0] != ROOT or ".." in path.parts
                or name != path.as_posix() or name in seen or len(seen) >= 10000
                or (path != Path(ROOT) and path.parent not in dirs)
                or member.size < 0 or total > 1024**3 or member.issparse()):
            raise ValueError("unexpected archive path or size")
        if member.issym():
            if "/" in member.linkname or member.linkname in ("", ".", ".."):
                raise ValueError("unexpected symlink")
        elif (not (member.isfile() or member.isdir()) or member.mode not in (0o644, 0o755)
              or member.isdir() and member.mode != 0o755):
            raise ValueError("unexpected member or permissions")
        if member.isdir():
            dirs.add(path)
        seen.add(name)
        archive.extract(member, directory, filter="data")
        if member.isdir():
            (directory / path).chmod(0o700)  # Stable private staging modes regardless of umask.
    return directory / ROOT


def stage(tag, release, ref, archive, destination):
    record = reviewed(tag, json.loads(release.read_bytes()), json.loads(ref.read_bytes()))
    if not archive.is_file() or archive.stat().st_size != record["size"]:
        raise ValueError("unexpected runner bytes")
    destination.mkdir(mode=0o700)
    with tempfile.TemporaryDirectory(dir=destination) as scratch:
        # Extract only the bytes verified here, even if the input is replaced.
        snapshot = Path(scratch) / "input.xz"
        shutil.copyfile(archive, snapshot)
        if snapshot.stat().st_size != record["size"] or digest(snapshot) != record["sha256"]:
            raise ValueError("unexpected runner digest")
        with tarfile.open(snapshot, "r|xz") as stream:
            tree = unpack(stream, Path(scratch))
        record["archiveInventory"] = digest_json(inventory_tree(tree))
        payload = Path(scratch) / "payload"
        for name in ("bin/wine", "bin/wineserver", "bin/wineboot", "bin/winecfg", "lib/wine", "share/wine"):
            target = payload / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.parent.chmod(0o700)
            (tree / name).rename(target)
        record["payloadInventory"] = digest_json(inventory_tree(payload))
        if record["payloadInventory"] != PAYLOADS[tag]:
            raise ValueError("unexpected runtime inventory")
        payload.rename(destination / "payload")
        (destination / "identity.json").write_text(json.dumps(record, indent=2) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 6 or sys.argv[1] not in PINS:
        sys.exit("expected TAG RELEASE_JSON REF_JSON ARCHIVE NEW_DIRECTORY")
    stage(sys.argv[1], *map(Path, sys.argv[2:]))
