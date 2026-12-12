"""Portable recipe module."""
from __future__ import annotations

from dataclasses import dataclass
from .base import ModuleBase, ModuleError
from .extract import ExtractModule
from ..build_step import BuildStep

@dataclass
class PortableModule(ModuleBase):
    """Portable app staging module."""
    type: str = "portable"
    source: str | None = None
    target: str | None = None

    def build(self) -> list[BuildStep]:
        """Generate build steps for portable app extraction."""
        if not self.source:
            raise ModuleError("portable module requires 'source' field")
        if not self.target:
            raise ModuleError("portable module requires 'target' field")

        if not self.source.lower().endswith(".zip"):
            raise ModuleError("portable requires a ZIP source; use extract for other archive formats")
        from core.windows_paths import WindowsPathError, split_path

        try:
            drive, parts = split_path(self.target)
        except WindowsPathError as exc:
            raise ModuleError(str(exc)) from exc
        if drive != "C" or not parts:
            raise ModuleError("portable requires a non-root C: destination; use extract for Linux output")
        return ExtractModule(source=self.source, target=self.target).build()
