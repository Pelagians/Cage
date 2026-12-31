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
        # DXVK can mask the D3D9 adapter reported to the game. Bind the
        # selected Vulkan device to this process, before the next Game line.
        exe = "direct3d32.exe" if width == 32 else "direct3d.exe"
        blocks = re.split(r"info:\s+Game: ", log)
        selected = next((block for block in blocks[1:] if block.splitlines()[0].strip() == exe), "")
        actual = re.search(r"Creating device:\s+info:\s+([^\r\n]+):\s+info:\s+Driver\s+:\s+([^\r\n]+)", selected)
        if (not actual or not re.match(re.escape(adapter) + r"(?=\s|$)", actual[1], re.I)
                or not re.search(r"DXVK: " + re.escape(dxvk) + r"(?=\s|$)", selected)):
            raise ValueError(f"Unverified PE{width} DXVK device for {exe}: {selected[:2000]}")
        print(exe, actual[1], actual[2], match[0])
    for marker in (f"DXVK: {dxvk}", f"vkd3d-proton - applicationVersion: {proton}.",
                   f"DXGI adapter: {adapter}", "PE32 child exit 0", "D3D11 red pixel + present OK", "D3D12 green pixel + present OK",
                   *(rf"C:\windows\system32\{dll}.dll" for dll in ("dxgi", "d3d11", "d3d12", "d3d12core"))):
        if not re.search(re.escape(marker) + r"(?=\s|$)", log, re.IGNORECASE):
            raise ValueError(f"Missing {marker}\n{log}")
        print(marker)


if __name__ == "__main__":
    check(Path(sys.argv[1]).read_text(errors="replace"))
