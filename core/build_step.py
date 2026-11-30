"""Build step abstraction for module-first architecture."""
from __future__ import annotations

from dataclasses import dataclass, field
import shlex
import re
from typing import Any

from .windows_paths import build_resolve, build_resolve_media, split_path

@dataclass(frozen=True)
class BuildStep:
    """A single build operation that produces shell commands.

    Build steps are the universal unit of work in Cage. Each module produces one
    or more build steps that are executed in declaration order during the build
    process. `kind` and `unsafe` are persisted into build-plan/provenance so
    failures can be attributed without parsing one giant shell blob.
    """

    commands: list[str]
    description: str
    kind: str = "raw-shell"
    environment: dict[str, str] = field(default_factory=dict)
    working_dir: str | None = None
    timeout: int | None = None
    unsafe: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_shell_lines(self) -> list[str]:
        """Convert this build step to shell script lines."""
        lines = []

        if self.description:
            # A newline in a recipe description must never escape a shell comment.
            lines.extend(f"# {line}" for line in self.description.splitlines())

        body = []
        for key, value in self.environment.items():
            body.append(f"export {key}={_shell_quote(value)}")

        if self.working_dir:
            normalized = self.working_dir.replace("\\", "/")
            if re.match(r"^[A-Za-z]:", normalized):
                drive, _ = split_path(normalized)
                if drive == "C":
                    body.extend([build_resolve(normalized), 'cd -- "$cage_windows_path"'])
                elif "D" <= drive <= "Y":
                    media_root = self.metadata.get("workingDriveRoot")
                    if not media_root:
                        raise ValueError(f"working directory requires an active media drive {drive}:")
                    body.extend([build_resolve_media(normalized, media_root), 'cd -- "$cage_windows_path"'])
                else:
                    raise ValueError("working directory must be on C: or a declared media drive (D: through Y:)")
            else:
                body.append(f"cd {_shell_quote(self.working_dir)}")

        body.extend(self.commands)
        if self.timeout is not None:
            if not isinstance(self.timeout, int) or isinstance(self.timeout, bool) or self.timeout <= 0:
                raise ValueError("BuildStep.timeout must be a positive integer")
            script = "set -euo pipefail\n" + "\n".join(body)
            lines.append(
                f"timeout --signal=TERM --kill-after=15s {self.timeout}s "
                f"bash -c {shlex.quote(script)}"
            )
        elif self.working_dir or self.environment:
            lines.extend(["(", *body, ")"])
        else:
            lines.extend(body)
        return lines

    def to_dict(self) -> dict[str, Any]:
        """Serialize the build step into the machine-readable build plan."""
        payload: dict[str, Any] = {
            "kind": self.kind,
            "description": self.description,
            "commands": self.commands,
            "unsafe": self.unsafe,
        }
        if self.environment:
            payload["environment"] = self.environment
        if self.working_dir:
            payload["workingDir"] = self.working_dir
        if self.timeout is not None:
            payload["timeout"] = self.timeout
        if self.metadata:
            payload["metadata"] = self.metadata
        return payload


def _shell_quote(value: str) -> str:
    """Quote a value for shell."""
    return "'" + value.replace("'", "'\"'\"'") + "'"


__all__ = ["BuildStep"]
