"""Pinned, native Windows Direct3D implementations for the existing Wine prefix."""
from __future__ import annotations

from dataclasses import dataclass

from core.build_step import BuildStep
from core.compatibility import CompatibilityPolicyError, SCHEMA_VERSION
from .base import ModuleBase, ModuleError
from .dll import DllModule

MOUNT = "/work/cage-direct3d"


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    # Exact release member names and hashes, including both PE architectures.
    files: dict[str, str]


RELEASES = {
    "dxvk": Release(
        "3.2.1",
        "https://github.com/doitsujin/dxvk/releases/download/v3.2.1/dxvk-3.2.1.tar.gz",
        18671440, "18798917339c189a6b310f7f72a52fb85bbffc3b2c947b7934b5d271e522405c", {
            "x32/d3d10core.dll": "db8611fd10bf8702289859ff6a53e51659b91dcb7606e9f471581bb84645e934",
            "x32/d3d11.dll": "4a0d231282b66d2a2f3aabf0c1080439e7bbafd38f008d855e6342ba16e096df",
            "x32/d3d8.dll": "0856419c442c9ba5c180ad32f82f45e6d4f90891c8e117cf39ccd07bb8b30cc5",
            "x32/d3d9.dll": "a55b3977be2d0772acdecab9c8dd77737ca796482cc9153ebd98e4a915bcfa99",
            "x32/dxgi.dll": "2fa0fd986c7dc7991a1a615d91cbe3136af6a32f238ffcd53bb81aea08f5d8f8",
            "x64/d3d10core.dll": "dc901e0083cdd4e17c735c0efa15c8c94c35fd75929765604e8cfcf5f9e566e6",
            "x64/d3d11.dll": "6ddc278ea2cab3bc86ccbc82d3d71f38a8c9acc5f5068e3cce8b5ec0f7db761a",
            "x64/d3d8.dll": "9d9e7b65bdfc2c68f41188c5af9cdff6955bdd21ac414aa02c1f8e069b17f27c",
            "x64/d3d9.dll": "4dfa75535232d7197e20d03a04e4929883d0c8090338cd3d6a9d611d9bedb3db",
            "x64/dxgi.dll": "eeada6e931a810333c8888dc7eea7195c7ed735ec8f7cebbbbb9ff6eac26e401",
        }),
    "vkd3d-proton": Release(
        "3.2",
        "https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.2/vkd3d-proton-3.2.tar.zst",
        5739576, "48c7bec7ce0846d045d97998a66a9d1a34bc7643ef6dae75a3cb81e810d08d9b", {
            "x64/d3d12.dll": "c53ef84c0948df474b71c50c70dfd3e885101af3a5582c276a48e181e760c90b",
            "x64/d3d12core.dll": "9718e470804f3f1bd78fa2cb6af8dbecbb1b2184d2becab35b513723be8a5340",
            "x86/d3d12.dll": "1476aa93b1f6dbc2a0e630a9fee2cc9a6e2ae941a2c77a1a8c711c43a531acc4",
            "x86/d3d12core.dll": "4a41b6d81086ce4501e890bf758c97171029aa314e6b43ad7ff8b7dfa5163ef0",
        }),
}


@dataclass
class Direct3DModule(ModuleBase):
    version: str = ""
    win32: bool = False
    include_dxgi: bool = True

    def __post_init__(self):
        if self.version != RELEASES[self.type].version:
            raise ModuleError(f"unsupported {self.type} version {self.version!r}, "
                              f"omit version or pin {RELEASES[self.type].version!r}")

    def to_dict(self):
        return {"type": self.type, "version": self.version}

    def payloads(self):
        # VKD3D-Proton shares DXGI with DXVK. The first translator installs it.
        for project, release in RELEASES.items():
            for member, sha in release.files.items():
                arch, name = member.split("/")
                if name == "dxgi.dll":
                    if not self.include_dxgi:
                        continue
                elif project != self.type:
                    continue
                if self.win32 and arch == "x64":
                    continue
                target = "system32" if self.win32 or arch == "x64" else "syswow64"
                yield project, member, dict(source=f"{MOUNT}/{member}", target=target, sha256=sha)

    def build(self):
        commands, files, archives = [], [], {}
        for project, member, install in self.payloads():
            release = RELEASES[project]
            archives[project] = dict(version=release.version, url=release.url, size=release.size, sha256=release.sha256)
            files.append(dict(project=project, member=member, **install))
            commands.extend(DllModule(install=install).build()[0].commands)
        return [BuildStep(commands, f"Install {self.type} {self.version}", kind="dll-deploy",
                          metadata=dict(archives=archives, files=files))]


def requested(manifest):
    return any(isinstance(module, Direct3DModule) for module in manifest.modules)


def configure(modules, policy, provider, launch, entrypoints):
    """Compile placement and launch overrides without changing device permissions."""
    seen, names = set(), set()
    for module in modules:
        if not isinstance(module, Direct3DModule):
            continue
        if module.type in seen:
            raise CompatibilityPolicyError(f"duplicate {module.type} module")
        module.include_dxgi = not seen
        seen.add(module.type)
        module.win32 = policy.get("arch") == "win32"
        names.update(member.split("/")[1].removesuffix(".dll") for _, member, _ in module.payloads())
    if not seen:
        return
    arch = policy.get("arch", "win64")
    if arch == "win32" and provider == "wine-arm64ec":
        raise CompatibilityPolicyError("ARM64EC Direct3D modules require a win64 prefix")
    for env in [policy.get("env", {}), launch.env if launch else {}, *(e.get("env", {}) for e in entrypoints)]:
        if env.get("WINEARCH", arch) != arch:
            raise CompatibilityPolicyError("WINEARCH conflicts with Direct3D prefix architecture")
        if "WINEDLLOVERRIDES" in env:
            raise CompatibilityPolicyError("Direct3D modules cannot be combined with raw WINEDLLOVERRIDES")
    for module in modules:
        if module.type == "dll":
            installed = (module.install or {}).get("source", "").replace("\\", "/").split("/")[-1]
            if any(key.lower().removesuffix(".dll") in names for key in [installed, *(module.overrides or {})]):
                raise CompatibilityPolicyError("dll module conflicts with Direct3D module")
    policy.setdefault("schemaVersion", SCHEMA_VERSION)
    overrides = policy.setdefault("dllPolicy", {})
    # WINEDLLOVERRIDES replaces the entire Wine startup policy. Keep Cage's
    # unattended defaults so first use cannot open a Mono or Gecko installer.
    for name in ("mscoree", "mshtml", "winemenubuilder.exe"):
        overrides.setdefault(name, "disabled")
    for name in sorted(names):
        if overrides.setdefault(name, "native") != "native":
            raise CompatibilityPolicyError(f"Direct3D module requires native {name}")
