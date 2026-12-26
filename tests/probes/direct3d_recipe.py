"""Make a private Cage probe recipe from a locally built PE and two release archives."""
import hashlib
import json
from pathlib import Path
import platform
import subprocess

# Upstream release asset digests. Extract only the required x64 DLLs.
ARCHIVES = {
    "dxvk-3.2.1.tar.gz": (
        "18798917339c189a6b310f7f72a52fb85bbffc3b2c947b7934b5d271e522405c", ("dxgi", "d3d11")),
    "vkd3d-proton-3.2.tar.zst": (
        "48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b", ("d3d12", "d3d12core")),
}


def main():
    files = {"direct3d.exe": Path("direct3d.exe").read_bytes()}
    policy = dict.fromkeys(("mscoree", "mshtml", "winemenubuilder.exe"), "disabled")
    for archive, (expected, names) in ARCHIVES.items():
        data = Path(archive).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            raise SystemExit(f"Unexpected SHA-256 for {archive}")
        compression = "--gzip" if archive.endswith(".gz") else "--zstd"
        for name in names:
            member = archive.split(".tar.")[0] + "/x64/" + name + ".dll"
            files[name + ".dll"] = subprocess.check_output(
                ["tar", compression, "-xOf", "-", member], input=data)
            policy[name] = "native"

    sources, mappings = [], []
    Path("sources").mkdir()
    for name, content in files.items():
        path = "sources/" + name
        Path(path).write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        sources.append(dict(id=Path(name).stem, path=path, sha256=digest, type="files",
                            policy="bring-your-own-files"))
        mappings.append(dict(source=path, target="C:/Demo/" + name, sha256=digest))
    arm = platform.machine() == "aarch64"
    recipe = dict(
        schemaVersion="cage.app/v0", name="vulkanproof", version="1.0",
        runtime=dict(provider="wine-arm64ec" if arm else "wine", version="11.20" if arm else "11.0",
                     network="none", wineGraphics="xwayland"),
        sources=sources, modules=[dict(type="files", mappings=mappings)],
        compatibility=dict(arch="win64", windowsVersion="win11", dllPolicy=policy),
        launch=dict(entrypoint="C:/Demo/direct3d.exe", workingDirectory="C:/Demo",
                    env=dict(DXVK_LOG_LEVEL="info", VKD3D_DEBUG="info")),
        desktop=dict(id="local.cage.Direct3D", name="Local Vulkan Proof", summary="Private graphics check",
                     license="GPL-3.0-only", homepage="https://github.com/Pelagians/Cage",
                     categories=["Graphics"], documentsDirectory="CageDirect3D"))
    if not arm:
        # v0 x86 Wine advertises local desktop mode only for an update profile.
        # This disposable probe has no user documents or settings to carry over.
        recipe["desktop"]["updates"] = dict(profile="direct3d/v1", settings=[], documents=[])
    print(json.dumps(recipe, indent=2))


if __name__ == "__main__":
    main()
