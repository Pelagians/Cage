"""Flatpak's networkless installation hook. Only the staged stdlib and Cage are available."""
import json
import os
from pathlib import Path
import shutil
import sys
import tarfile
import tempfile

if __name__ == "__main__":
    sys.path.insert(0, "/app/share/cage")
from runtime import desktop_inventory as desktop


def normalized(rows):
    """Predict Flatpak's canonicalization, including the owner execute bit."""
    for row in rows:
        if row["type"] == "symlink":
            yield row
        else:
            executable = row["type"] == "directory" or row["mode"] & 0o100
            yield dict(row, mode=0o755 if executable else 0o644)


def unpack(archive, destination, limit):
    # Give each archive a private empty root. Never extract beside the other download.
    top = archive.name.rsplit(".", 2)[0]

    def checked(members):
        # tarfile can reapply the data filter during directory fixup. Count
        # each actual header once, separately from extraction policy.
        remaining = limit
        seen = set()
        for member in members:
            path = Path(member.name)
            if (not path.is_relative_to(top) or ".." in path.parts or path in seen
                    or not (member.isdir() or member.isfile() or member.issym() or member.islnk())):
                raise ValueError("unexpected archive member")
            if member.issym() or member.islnk():
                base = path.parent if member.issym() else Path()
                if not Path(os.path.normpath(base / member.linkname)).is_relative_to(top):
                    raise ValueError("link leaves archive root")
            seen.add(path)
            remaining -= member.size
            if remaining < 0:
                raise ValueError("archive exceeds approved size")
            yield member

    with tempfile.TemporaryDirectory(dir=destination.parent) as scratch:
        with tarfile.open(archive, "r:gz" if archive.suffix == ".gz" else "r:xz") as stream:
            stream.extractall(scratch, members=checked(stream), filter="data")
        root = Path(scratch) / top
        if root.is_symlink() or not root.is_dir():
            raise ValueError("missing archive root")
        root.rename(destination)
    archive.unlink()


def prepare_prefix(extra):
    # PV copies the whole prefix into its mutable runtime. Keep every link
    # inside that tree. Never change the verified depot or copy an old wrapper.
    original = desktop._real_path(extra, "depot/pressure-vessel")
    pv = extra / "pv"
    shutil.copytree(original, pv, symlinks=True, copy_function=os.link,
                    ignore=lambda path, names: {"pressure-vessel-wrap", "pressure-vessel-unruntime"}
                    if Path(path) == original / "bin" else set())
    (pv / "bin").rename(pv / "stock-bin")
    (pv / "bin").mkdir()  # empty until Flatpak mounts the tools


def prepare(files):
    extra = files / "extra"
    source = json.loads((files / "share/cage/component-sources.json").read_bytes())
    name, item = source["directory"], source["download"]
    if (name not in ("ge", "depot") or source["architecture"] != os.uname().machine
            or list(extra.iterdir()) != [extra / item["name"]]):
        raise ValueError("wrong architecture or unexpected downloads")
    archive = desktop._real_path(extra, item["name"])
    if archive.parent != extra or not archive.is_file() or archive.stat().st_size != item["size"]:
        raise ValueError("invalid archive")
    unpack(archive, extra / name, item["installedSize"])
    rows = desktop.inventory_tree(extra, state_snapshot=True)
    if desktop.digest_json(list(normalized(rows))) != source["stagedInventorySha256"]:
        raise ValueError("unexpected extracted Proton inventory")
    if name == "depot":
        prepare_prefix(extra)


if __name__ == "__main__":
    prepare(Path("/app"))
