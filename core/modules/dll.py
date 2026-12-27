"""Ordered verified DLL deployment and Wine loader policy."""
from __future__ import annotations

from dataclasses import dataclass
import shlex

from core.build_step import BuildStep
from core.sources import container_source_path
from core.compatibility import DLL_OVERRIDE_VALUES
from core.windows_paths import build_resolve
from .base import ModuleBase


def deploy_commands(install: dict[str, str]) -> list[str]:
    source = container_source_path(install["source"])
    name = install["source"].replace("\\", "/").rsplit("/", 1)[-1]
    return [
        f"echo {shlex.quote(install['sha256'].lower() + '  ' + source)} | sha256sum -c -",
        build_resolve(f"C:/windows/{install['target']}/{name}"),
        'test ! -d "$cage_windows_path"',
        f'install -D -m 0644 -- {shlex.quote(source)} "$cage_windows_path"',
    ]


@dataclass
class DllModule(ModuleBase):
    type: str = "dll"
    install: dict[str, str] | None = None
    overrides: dict[str, str] | None = None
    evidence: dict[str, str] | None = None

    def build(self) -> list[BuildStep]:
        steps: list[BuildStep] = []
        if self.install:
            target = self.install["target"]
            steps.append(BuildStep(
                deploy_commands(self.install), f"Deploy verified DLL to {target}", kind="dll-deploy",
                metadata={"source": self.install["source"], "sha256": self.install["sha256"],
                          "target": target, "evidence": self.evidence}))
        if self.overrides:
            commands = ["wine reg add 'HKCU\\Software\\Wine\\DllOverrides' "
                        + f"/v {shlex.quote(name.lower().removesuffix('.dll'))} /t REG_SZ /d {shlex.quote(DLL_OVERRIDE_VALUES[policy])} /f"
                        for name, policy in self.overrides.items()]
            steps.append(BuildStep(commands, "Configure Wine DLL override policy", kind="dll-overrides",
                                   metadata={"overrides": self.overrides, "evidence": self.evidence}))
        return steps
