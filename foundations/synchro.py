"""Single Synchro lock and installer, also staged into isolated producers."""
from pathlib import Path
import shutil
import struct

VERSION = "4.2.0"
PWSH = r"C:\Program Files\PowerShell\7\pwsh.exe"
ENVIRONMENT = r"HKLM\System\CurrentControlSet\Control\Session Manager\Environment"
CORE_VERSION = "7.6.5"
PWSH_SHA256 = "362a356ce7f0940ec74f73a8fc2c990a2cc24a38a11c90bbd8eca947110ad139"
POWERSHELL = {
    "filename": f"PowerShell-{CORE_VERSION}-win-x64.zip",
    "license": "MIT; bundled runtime and third-party terms",
    "origin": f"https://github.com/PowerShell/PowerShell/releases/download/v{CORE_VERSION}/PowerShell-{CORE_VERSION}-win-x64.zip",
    "sha256": "32eb8f6cdce08f86e987d625a2733e54ac3e289ae7e1621b14c0b5bcec2434ea",
}
WRAPPERS = {
    "synchro32": ("syswow64", 0x14C, "ca76d774273ffa37053545f8e4ad63c8914461828f1d1eef7a1915c9656fed4c"),
    "synchro64": ("system32", 0x8664, "b1d594bd44abc01007b9dd2adea5248f09906fa8d4c6cea7f36a4279e2de91e0"),
}


def dependencies():
    base = f"https://codeberg.org/Synchro/powershell-wrapper-for-wine/releases/download/v{VERSION}"
    return {key: dict(filename=f"powershell{key[-2:]}.exe", sha256=pin,
                      origin=f"{base}/powershell{key[-2:]}.exe", license="GPL-2.0 (see upstream notices)")
            for key, (_, _, pin) in WRAPPERS.items()}


def destination(system):
    return f"windows/{system}/WindowsPowerShell/v1.0/powershell.exe"


def install(work):
    drive = work / "prefix/drive_c"
    for key, entry in dependencies().items():
        system, machine, _ = WRAPPERS[key]
        source = work / "dependencies" / entry["filename"]
        for path in (source, drive / "windows" / system / "cmd.exe"):
            with path.open("rb") as stream:
                header = stream.read(64)
                if len(header) != 64 or not header.startswith(b"MZ"):
                    raise ValueError(f"missing DOS header in {path.name}")
                stream.seek(struct.unpack_from("<I", header, 60)[0])
                if stream.read(6) != struct.pack("<4sH", b"PE\0\0", machine):
                    raise ValueError(f"wrong PE machine for {system}/{path.name}")
        target = drive / destination(system)
        if target.parent.resolve() != target.parent.absolute():
            raise ValueError("linked PowerShell destination")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.unlink(missing_ok=True)
        shutil.copyfile(source, target)
        target.chmod(0o755)


if __name__ == "__main__":
    install(Path("/work"))
    import subprocess
    subprocess.run(["wine", "reg", "add", ENVIRONMENT, "/v", "PWSH_PATH", "/t", "REG_SZ", "/d", PWSH, "/f"],
                   check=True, timeout=30)
