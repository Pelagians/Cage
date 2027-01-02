"""Build the same Wine FEX overlay for the two qualified ARM64 runner layouts."""
import argparse
import json
from pathlib import Path
import tarfile
import tempfile

from runtime import arm64ec
from runtime.desktop_launch import _real_path, digest_json, inventory_tree

MODULES = tuple(f"aarch64-{directory}/lib{abi}fex.{suffix}"
                for abi in ("wow64", "arm64ec") for directory, suffix in (("unix", "so"), ("windows", "dll")))
RUNNER_FILES = ("bin/wine", "bin/wineserver", "share/fex-emu/Config.json", *(f"lib/wine/{p}" for p in MODULES))
# digest_json of relative path -> SHA-256. Keep each runner's Wine, server and configuration.
STOCK = {
    "soda": "5e52d3302b4e14d2a4d5dc0f8400abdb221c2b918b8caf0b7e426df298f71f84",  # 11.0-10
    "ge": "ad2268ccf9f726171f0c5d814763cd971d1ec55a73ac3a3c953836a65165fa9f",  # GE-Proton11-20
}
WINE_MODULES = "3b98eaa9e02af77de06214de2200b195a5fb7698c5c40b5134a35984d8a6a5e7"


def stage(runner, inventory, archive, cache):
    """Emit only the two matched pairs and notices, never edit a live deployment."""
    if digest_json({p: inventory.get(p) for p in RUNNER_FILES}) != STOCK[runner]:
        raise ValueError(f"unexpected {runner} ARM64 Wine/FEX inventory")
    target = arm64ec.runtime_target()
    package, = (p for p in target["packages"] if p["name"] == "fex-emu-wine")
    rpm, = arm64ec.acquire_packages(cache, only=package["name"])
    with tempfile.TemporaryDirectory(dir=archive.parent) as work:
        root = Path(work)
        arm64ec.extract_rpm(rpm, root)
        arm64ec.install_termination_guard(root)
        files = {f"lib/wine/{p}": root / arm64ec.WINE_DLL_DIRECTORY / p for p in MODULES}
        modules = {name: arm64ec.sha256_file(path) for name, path in files.items()}
        if digest_json(modules) != WINE_MODULES:
            raise ValueError("unexpected Wine FEX module set")
        for item in inventory_tree(root / "share/licenses"):
            if item["type"] == "file":
                name = "share/licenses/" + item["path"]
                files[name] = root / name
        with tarfile.open(archive, "x") as output:
            for name, path in sorted(files.items()):
                info = tarfile.TarInfo(name)
                info.size = path.stat().st_size
                info.mode = 0o755 if name.endswith(".dll") else 0o644
                with path.open("rb") as stream:
                    output.addfile(info, stream)
    return {"sha256": arm64ec.sha256_file(archive), "package": package,
            "translation": target["translation"], "modules": modules, "original": STOCK[runner]}


def ge_inventory(files):
    # The ARM64 release points bin at bin-arm64. No other links are needed.
    if not (files / "bin").is_symlink() or (files / "bin").readlink() != Path("bin-arm64"):
        raise ValueError("unexpected GE-Proton bin layout")
    return {p: arm64ec.sha256_file(_real_path(files, p.replace("bin/", "bin-arm64/"))) for p in RUNNER_FILES}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Stage Wine FEX for a private GE-Proton ARM64 build")
    parser.add_argument("files", type=Path, help="verified stock GE-Proton files directory")
    parser.add_argument("archive", type=Path, help="new overlay tar relative to files/")
    parser.add_argument("cache", type=Path, help="Wine RPM cache")
    args = parser.parse_args()
    stock = ge_inventory(args.files)
    print(json.dumps(stage("ge", stock, args.archive, args.cache), indent=2, sort_keys=True))
