"""Compatibility policy normalization for Cage recipes.

The compatibility policy is the stable layer above Wine internals. It records
application/runtime intent such as Windows version, WINEARCH, DLL
override policy, and environment variables without exposing raw loader-order
or trace internals as primary schema.
"""
from __future__ import annotations

import re
from typing import Any

SCHEMA_VERSION = "cage.compatibility-policy/v0"
ALLOWED_FIELDS = {"arch", "windowsVersion", "dllPolicy", "env"}
ALLOWED_ARCHES = {"win32", "win64"}
ALLOWED_WINDOWS_VERSIONS = {
    "winxp", "winxp64", "win7", "win8", "win81", "win10", "win11",
}
DLL_OVERRIDE_VALUES = {
    "disabled": "",
    "native": "n",
    "builtin": "b",
    "native,builtin": "n,b",
    "builtin,native": "b,n",
}
_DLL_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class CompatibilityPolicyError(ValueError):
    """Raised when a compatibility policy is invalid."""


def normalize_compatibility_policy(compatibility: dict[str, Any]) -> dict[str, Any]:
    """Normalize the current recipe's compatibility policy."""
    merged = _object(compatibility, "compatibility")
    # A serialized module-generated DLL policy must round-trip through the recipe parser.
    if merged.get("schemaVersion") == SCHEMA_VERSION:
        merged = {k: v for k, v in merged.items() if k != "schemaVersion"}
    _reject_unknown(merged, ALLOWED_FIELDS, "compatibility")

    if not merged:
        return {}

    normalized: dict[str, Any] = {"schemaVersion": SCHEMA_VERSION}
    if "arch" in merged:
        normalized["arch"] = _arch(merged["arch"])
    if "windowsVersion" in merged:
        normalized["windowsVersion"] = _windows_version(merged["windowsVersion"])
    if "dllPolicy" in merged:
        dll_policy = _dll_policy(merged["dllPolicy"])
        if dll_policy:
            normalized["dllPolicy"] = dll_policy
    if "env" in merged:
        env = _env(merged["env"])
        if env:
            normalized["env"] = env

    return normalized if len(normalized) > 1 else {}


def compatibility_environment(policy: dict[str, Any] | None) -> dict[str, str]:
    """Return runtime/build environment variables implied by normalized policy."""
    if not policy:
        return {}
    env: dict[str, str] = {}
    if arch := policy.get("arch"):
        env["WINEARCH"] = str(arch)
    for key, value in (policy.get("env") or {}).items():
        env[str(key)] = str(value)
    overrides = compile_wine_dll_overrides(policy.get("dllPolicy") or {})
    if overrides:
        env["WINEDLLOVERRIDES"] = overrides
    return {key: env[key] for key in sorted(env)}


def compile_wine_dll_overrides(policy: dict[str, str] | None) -> str:
    """Compile normalized DLL policy into deterministic WINEDLLOVERRIDES."""
    if not policy:
        return ""
    normalized = _dll_policy(policy)
    parts: list[str] = []
    for dll in sorted(normalized):
        parts.append(f"{dll}={DLL_OVERRIDE_VALUES[normalized[dll]]}")
    return ";".join(parts)


def _arch(value: Any) -> str:
    if not isinstance(value, str) or value not in ALLOWED_ARCHES:
        raise CompatibilityPolicyError("compatibility.arch must be one of: " + ", ".join(sorted(ALLOWED_ARCHES)))
    return value


def _windows_version(value: Any) -> str:
    if not isinstance(value, str) or value not in ALLOWED_WINDOWS_VERSIONS:
        raise CompatibilityPolicyError(
            "compatibility.windowsVersion must be one of: " + ", ".join(sorted(ALLOWED_WINDOWS_VERSIONS))
        )
    return value


def _dll_policy(value: Any) -> dict[str, str]:
    policy = _object(value, "compatibility.dllPolicy")
    normalized: dict[str, str] = {}
    for dll, raw_policy in policy.items():
        if not isinstance(dll, str) or not _DLL_NAME_RE.fullmatch(dll):
            raise CompatibilityPolicyError("compatibility.dllPolicy keys must be DLL/module names")
        if not isinstance(raw_policy, str):
            raise CompatibilityPolicyError(f"compatibility.dllPolicy.{dll} must be a string")
        if raw_policy not in DLL_OVERRIDE_VALUES:
            raise CompatibilityPolicyError(
                f"compatibility.dllPolicy.{dll} must be one of: "
                + ", ".join(sorted(DLL_OVERRIDE_VALUES))
            )
        name = dll.lower().removesuffix(".dll")
        if not name or name in normalized:
            raise CompatibilityPolicyError(f"duplicate normalized DLL policy name: {dll}")
        normalized[name] = raw_policy
    return {dll: normalized[dll] for dll in sorted(normalized)}


def _env(value: Any) -> dict[str, str]:
    env = _object(value, "compatibility.env")
    normalized: dict[str, str] = {}
    for key, raw_value in env.items():
        if not isinstance(key, str) or not _ENV_NAME_RE.fullmatch(key):
            raise CompatibilityPolicyError("compatibility.env keys must be shell-safe environment variable names")
        if not isinstance(raw_value, str):
            raise CompatibilityPolicyError(f"compatibility.env.{key} must be a string")
        normalized[key] = raw_value
    return {key: normalized[key] for key in sorted(normalized)}


def _object(value: Any, location: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise CompatibilityPolicyError(f"{location} must be an object")
    return value


def _reject_unknown(data: dict[str, Any], allowed: set[str], location: str) -> None:
    unknown = sorted(set(data) - allowed)
    if unknown:
        label = "field" if len(unknown) == 1 else "fields"
        raise CompatibilityPolicyError(f"unknown {label} at {location}: " + ", ".join(unknown))
