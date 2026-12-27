"""Require exact translator versions and the software Vulkan probe results."""
from pathlib import Path
import re
import sys

from core.modules.direct3d import RELEASES


def check(log, releases=RELEASES):
    dxvk = releases["dxvk"].version
    if dxvk == "3.2":
        # This older release embeds the literal Git tag, including its prefix.
        dxvk = "v3.2"
    proton = releases["vkd3d-proton"].version
    if proton.count(".") == 1:
        proton += ".0"
    for marker in (f"DXVK: {dxvk}", f"vkd3d-proton - applicationVersion: {proton}.",
                   "DXGI adapter: llvmpipe", "D3D11 red pixel + present OK", "D3D12 green pixel + present OK",
                   *(rf"C:\windows\system32\{dll}.dll" for dll in ("dxgi", "d3d11", "d3d12", "d3d12core"))):
        if not re.search(re.escape(marker) + r"(?=\s|$)", log, re.IGNORECASE):
            raise ValueError(f"Missing {marker}\n{log}")
        print(marker)


if __name__ == "__main__":
    check(Path(sys.argv[1]).read_text(errors="replace"))
