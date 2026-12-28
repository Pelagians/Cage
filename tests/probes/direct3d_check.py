"""Require exact translator versions and the software Vulkan probe results."""
from pathlib import Path
import re
import sys

from core.modules.direct3d import RELEASES


def check(log, releases=RELEASES, *, adapter="llvmpipe"):
    dxvk = releases["dxvk"].version
    if dxvk == "3.2":
        # This older release embeds the literal Git tag, including its prefix.
        dxvk = "v3.2"
    proton = releases["vkd3d-proton"].version
    if proton.count(".") == 1:
        proton += ".0"
    for width, folders in [(64, "system32"), (32, "(?:syswow64|system32)")]:
        # On WoW64 GetModuleFileName can retain system32. Hash the file
        # through the guest process's own redirector and inspect its mapped PE.
        digest = releases["dxvk"].files[f"x{width}/d3d9.dll"]
        match = re.search(rf"D3D9 PE{width} blue pixel \+ present OK C:\\windows\\{folders}\\d3d9\.dll {digest}(?=\s|$)",
                          log, re.IGNORECASE)
        device = re.search(rf"D3D9 PE{width} adapter: ([^\r\n]+)", log)
        if not match or not device or not device[1].strip():
            raise ValueError(f"Expected qualified DXVK D3D9 PE{width} path, digest, adapter, pixel and presentation\n{log}")
        print(device[0], match[0])
    for marker in (f"DXVK: {dxvk}", f"vkd3d-proton - applicationVersion: {proton}.",
                   f"DXGI adapter: {adapter}", "PE32 child exit 0", "D3D11 red pixel + present OK", "D3D12 green pixel + present OK",
                   *(rf"C:\windows\system32\{dll}.dll" for dll in ("dxgi", "d3d11", "d3d12", "d3d12core"))):
        if not re.search(re.escape(marker) + r"(?=\s|$)", log, re.IGNORECASE):
            raise ValueError(f"Missing {marker}\n{log}")
        print(marker)


if __name__ == "__main__":
    check(Path(sys.argv[1]).read_text(errors="replace"))
