"""Safe archive extraction at its declared recipe position."""
from __future__ import annotations

from dataclasses import dataclass
import json
import shlex

from core.build_step import BuildStep
from .base import ModuleBase
from .paths import build_input_path


@dataclass
class ExtractModule(ModuleBase):
    type: str = "extract"
    source: str | None = None
    target: str | None = None
    sha256: str | None = None
    max_bytes: int = 2 * 1024**3
    backend: str | None = None
    members: list[dict[str, str]] | None = None
    pe_architecture: str | None = None

    @property
    def linux_target(self) -> bool:
        return bool(self.target and self.target.startswith("/"))

    def archive_format(self) -> str:
        lower = (self.source or "").lower()
        if lower.endswith(".zip"): return "zip"
        if lower.endswith((".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".txz")): return "tar"
        if lower.endswith(".iso"): return "iso"
        if lower.endswith(".cab"): return "cab"
        raise ValueError("extract.source must have a tested ZIP, TAR, ISO or CAB extension")

    def to_dict(self) -> dict[str, object]:
        result: dict[str, object] = {"type": "extract", "source": self.source or "", "target": self.target or ""}
        if self.sha256: result["sha256"] = self.sha256
        if self.max_bytes != 2 * 1024**3: result["maxBytes"] = self.max_bytes
        if self.backend: result["backend"] = self.backend
        if self.members: result["members"] = self.members
        if self.pe_architecture: result["peArchitecture"] = self.pe_architecture
        return result

    def build(self) -> list[BuildStep]:
        commands, source = build_input_path(self.source or "")
        kind = self.archive_format()
        backend = self.backend or ("python-zipfile" if kind == "zip" else "python-tarfile")
        if self.sha256:
            commands.append(f"test \"$(sha256sum -- {source} | cut -d ' ' -f1)\" = {shlex.quote(self.sha256.lower())}")
        if kind == "cab":
            target_setup, target = build_input_path(self.target or "")
            commands.extend(target_setup)
            arguments = [json.dumps(self.members), str(self.max_bytes)]
            if self.pe_architecture:
                arguments.extend(['--pe-architecture', self.pe_architecture])
            commands.append(f'python3 /opt/cage/build/bottles_cab.py {source} {target} '
                            + shlex.join(arguments))
            return [BuildStep(commands, f"Extract pinned CAB members from {self.source}", kind="extract-cab",
                              timeout=110, metadata=self.to_dict())]
        target = shlex.quote(self.target or "")
        if (self.target or "")[:2].lower() == "c:":
            commands.extend(['cage_archive_source=' + source])
            target_setup, target = build_input_path(self.target)
            commands.extend(target_setup)
            source = '"$cage_archive_source"'
        commands.append(f"python3 /opt/cage/build/media.py {source} {target} --max-bytes {self.max_bytes} --format {kind}"
                        + (f" --backend {backend}" if kind == "iso" else ""))
        return [BuildStep(commands, f"Extract {self.source} to {self.target}", kind="extract",
                          metadata={"source": self.source, "sha256": self.sha256, "target": self.target,
                                    "backend": backend, "format": kind, "maxBytes": self.max_bytes})]
