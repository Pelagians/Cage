"""Pinned, native Windows Direct3D implementations for the existing Wine prefix."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from pathlib import Path

from core.build_step import BuildStep
from core.compatibility import CompatibilityPolicyError, SCHEMA_VERSION
from .base import ModuleBase, ModuleError
from .dll import DllModule

MOUNT = "/work/cage-direct3d"


def version_key(version):
    if not isinstance(version, str) or not re.fullmatch(
            r"(?:0|[1-9][0-9]{0,5})(?:\.(?:0|[1-9][0-9]{0,5})){1,2}", version):
        raise ValueError("expected a stable numeric release version")
    major, minor, *patch = map(int, version.split("."))
    return major, minor, patch[0] if patch else 0


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    # Exact release member names and hashes, including both PE architectures.
    files: dict[str, str]
    tag_object: str
    revision: str


# New defaults append to the catalog. Old recipes and stored manifests keep
# resolving their exact pins, even after an automatic release update.
CATALOG = Path(__file__).with_name("direct3d.json")
HISTORY = {project: {row["version"]: Release(**row) for row in rows}
           for project, rows in json.loads(CATALOG.read_text(encoding="utf-8")).items()}
RELEASES = {project: next(reversed(rows.values())) for project, rows in HISTORY.items()}


@dataclass
class Direct3DModule(ModuleBase):
    version: str = ""
    win32: bool = False
    include_dxgi: bool = True
    dxgi_version: str = ""
    # Stored manifests have already been resolved and cannot tell us pin intent.
    pinned: bool | None = field(default=None, compare=False)

    def __post_init__(self):
        if self.version not in HISTORY[self.type] and self.version != RELEASES[self.type].version:
            raise ModuleError(f"unsupported {self.type} version {self.version!r}, "
                              f"omit version or pin {RELEASES[self.type].version!r}")

    def to_dict(self):
        return {"type": self.type, "version": self.version}

    def release(self, project):
        version = self.version if project == self.type else self.dxgi_version
        current = RELEASES[project]
        return current if not version or version == current.version else HISTORY[project][version]

    def payloads(self):
        # VKD3D-Proton shares DXGI with DXVK. The first translator installs it.
        for project in dict.fromkeys(("dxvk", self.type)):
            release = self.release(project)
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
            release = self.release(project)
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
    dxgi = next((m.version for m in modules if m.type == "dxvk"), RELEASES["dxvk"].version)
    for module in modules:
        if not isinstance(module, Direct3DModule):
            continue
        if module.type in seen:
            raise CompatibilityPolicyError(f"duplicate {module.type} module")
        module.include_dxgi = not seen
        module.dxgi_version = dxgi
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
