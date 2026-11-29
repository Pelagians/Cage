"""Copy and merge workspace files into a Wine prefix."""
from __future__ import annotations

from dataclasses import dataclass
import re
import shlex
from typing import Any

from core.windows_paths import WindowsPathError, split_path
from .base import ModuleBase, ModuleError, files_exclusions
from ..build_step import BuildStep


@dataclass
class FilesModule(ModuleBase):
    type: str = "files"
    mappings: list[dict[str, Any]] | None = None

    def build(self) -> list[BuildStep]:
        if not self.mappings:
            raise ModuleError("files module requires 'mappings' field")
        from core.sources import container_source_path

        commands: list[str] = []
        for mapping in self.mappings:
            source = mapping.get("source")
            target = mapping.get("target")
            if not source or not target:
                raise ModuleError("files module mapping requires 'source' and 'target'")
            mode = mapping.get("mode", "copy")
            if mode not in {"copy", "merge"}:
                raise ModuleError(f"unsupported files mapping mode: {mode}")
            try:
                drive, parts = split_path(target)
            except WindowsPathError as error:
                raise ModuleError(f"files target contains an unsafe path: {target}") from error
            if drive != "C" or not parts:
                raise ModuleError("files target must be a path below C:/")
            args = ["copy", container_source_path(source), target]
            if mapping.get("sha256"):
                expected = mapping["sha256"]
                if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
                    raise ModuleError("files mapping sha256 must be 64 hexadecimal characters")
                args.extend(["--sha256", expected.lower()])
            if mode == "merge":
                args.append("--merge")
            args.extend("--exclude=" + name for name in files_exclusions(mapping))
            commands.append('python3 "${CAGE_BUNDLE_MOUNT:-/opt/cage}/build/windows_paths.py" ' + shlex.join(args))
        return [BuildStep(commands=commands, description=f"Copy {len(self.mappings)} file(s)",
                          kind="copy-tree", metadata={"mappings": self.mappings})]
