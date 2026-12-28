"""Generate the same two-module recipe on both Wine carriers."""
import hashlib
import json
from pathlib import Path
import platform

from runtime.catalog import host_architecture


def wine_runtime():
    """Use the same Wine provider and version for the probe and its local OCI image."""
    return ("wine-arm64ec", "11.20") if host_architecture(platform.machine()) == "aarch64" else ("wine", "11.0")


def probe_recipe(*, revision_app_id=None):
    programs = ["direct3d.exe", "direct3d32.exe"]
    hashes = {path: hashlib.sha256(Path(path).read_bytes()).hexdigest() for path in programs}
    recipe = dict(
        schemaVersion="cage.app/v0", name="vulkanproof", version="1.0",
        runtime=dict(provider="wine", version="11.0", network="none", wineGraphics="xwayland"),
        execution=dict(runtimeTargets=[
            dict(provider=provider, version=version, architecture=arch, windowsArchitecture="x86_64",
                 prefixArchitecture="win64")
            for provider, version, arch in [("wine", "11.0", "x86_64"), ("wine-arm64ec", "11.20", "aarch64")]]),
        sources=[dict(id=Path(path).stem, path=path, sha256=hashes[path], type="files", policy="bring-your-own-files")
                 for path in programs],
        modules=[
            dict(type="files", mappings=[dict(source=path, target="C:/Demo/" + path, sha256=hashes[path])
                                         for path in programs]),
            dict(type="dxvk"),
            dict(type="vkd3d-proton"),
        ],
        compatibility=dict(arch="win64", windowsVersion="win11"),
        launch=dict(entrypoint="C:/Demo/direct3d.exe", workingDirectory="C:/Demo",
                    env=dict(DXVK_LOG_LEVEL="info", VKD3D_DEBUG="info")),
        desktop=dict(id=revision_app_id or "local.cage.Direct3DQualification", name="Direct3D Modules",
                     summary="Private graphics check",
                     license="GPL-3.0-only", homepage="https://github.com/Pelagians/Cage",
                     categories=["Graphics"], documentsDirectory="CageDirect3DModules"))
    recipe["desktop"]["updates"] = dict(profile="direct3d/v1", settings=[], documents=[])
    # The Freedesktop AMD64 sandbox needs an explicit deployment-wide
    # grant for this mixed-width child. ARM FEX uses native ARM syscalls.
    recipe["execution"]["runtimeTargets"][0]["flatpakMultiarchFor"] = recipe["desktop"]["id"]
    return recipe


if __name__ == "__main__":
    print(json.dumps(probe_recipe(), indent=2))
