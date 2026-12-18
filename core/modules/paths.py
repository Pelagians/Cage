"""Shared build path classification and protected Linux artifact destinations."""
from __future__ import annotations

from pathlib import PurePosixPath
import re
import shlex

from core.windows_paths import WindowsPathError, build_resolve, split_path
from .base import ModuleError

_PROTECTED = ("/init", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/opt/cage",
              "/etc/s6-overlay", "/etc/services.d", "/etc/cont-init.d", "/run", "/proc",
              "/etc/passwd", "/etc/group", "/etc/shadow", "/etc/sudoers",
              "/etc/ld.so.preload", "/sys", "/dev", "/tmp", "/workspace", "/work", "/var/run")


def validate_linux_output(path: str) -> str:
    """Limit captured image state to explicit application-owned absolute paths."""
    if not isinstance(path, str) or not path.startswith("/") or path == "/":
        raise ModuleError("Linux artifact output must be an absolute application path")
    if "\\" in path or any(part in {"", ".", ".."} for part in path[1:].split("/")):
        raise ModuleError(f"unsafe Linux artifact output: {path}")
    if any(path == item or path.startswith(item + "/") or item.startswith(path + "/")
           for item in _PROTECTED):
        raise ModuleError(f"Linux artifact output overlaps a protected runtime/build path: {path}")
    return path


def validate_linux_outputs(paths: list[str]) -> list[str]:
    """Reject duplicate and nested declarations before capture or reconstruction."""
    validated: list[str] = []
    for path in paths:
        validate_linux_output(path)
        if any(path == earlier or path.startswith(earlier + "/")
               or earlier.startswith(path + "/") for earlier in validated):
            raise ModuleError(f"Linux artifact outputs overlap: {path}")
        validated.append(path)
    return validated


def build_input_path(source: str) -> tuple[list[str], str]:
    from core.sources import container_source_path
    if re.match(r"^[A-Za-z]:", source):
        try:
            drive, _ = split_path(source)
        except WindowsPathError as error:
            raise ModuleError(str(error)) from error
        if drive == "C":
            return [build_resolve(source)], '"$cage_windows_path"'
        raise ModuleError("Windows input for this operation must be on the prefix's C: drive")
    return [], shlex.quote(container_source_path(source))
