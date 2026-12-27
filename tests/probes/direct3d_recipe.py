"""Generate the same two-module recipe on both Wine carriers."""
import hashlib
import json
from pathlib import Path
import platform


def wine_runtime():
    """Use the same Wine provider and version for the probe and its local OCI image."""
    return ("wine-arm64ec", "11.20") if platform.machine() == "aarch64" else ("wine", "11.0")


def main():
    digest = hashlib.sha256(Path("direct3d.exe").read_bytes()).hexdigest()
    provider, version = wine_runtime()
    recipe = dict(
        schemaVersion="cage.app/v0", name="vulkanproof", version="1.0",
        runtime=dict(provider=provider, version=version, network="none", wineGraphics="xwayland"),
        sources=[dict(id="probe", path="direct3d.exe", sha256=digest, type="files", policy="bring-your-own-files")],
        modules=[
            dict(type="files", mappings=[dict(source="direct3d.exe", target="C:/Demo/direct3d.exe", sha256=digest)]),
            dict(type="dxvk"),
            dict(type="vkd3d-proton"),
        ],
        compatibility=dict(arch="win64", windowsVersion="win11"),
        launch=dict(entrypoint="C:/Demo/direct3d.exe", workingDirectory="C:/Demo",
                    env=dict(DXVK_LOG_LEVEL="info", VKD3D_DEBUG="info")),
        desktop=dict(id="local.cage.Direct3DQualification", name="Direct3D Modules", summary="Private graphics check",
                     license="GPL-3.0-only", homepage="https://github.com/Pelagians/Cage",
                     categories=["Graphics"], documentsDirectory="CageDirect3DModules"))
    if provider == "wine":
        # v0 x86 Wine advertises local desktop mode only for an update profile.
        # This disposable probe has no user documents or settings to carry over.
        recipe["desktop"]["updates"] = dict(profile="direct3d/v1", settings=[], documents=[])
    print(json.dumps(recipe, indent=2))


if __name__ == "__main__":
    main()
