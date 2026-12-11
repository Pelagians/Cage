"""Manifest constants and schema definitions."""
from __future__ import annotations

SCHEMA_VERSION = "cage.app/v0"
LEGACY_SCHEMA_VERSION = "cage.dev/v0"
SUPPORTED_SCHEMA_VERSIONS = {SCHEMA_VERSION, LEGACY_SCHEMA_VERSION, "cage.app/v1"}

ALLOWED_RUNTIME_PROVIDERS = {"wine", "staging", "umu-proton-ge"}
ALLOWED_RUNTIME_NETWORK_MODES = {"none", "bridge", "host"}
ALLOWED_WINE_GRAPHICS_MODES = {"xwayland", "wayland"}

ROOT_FIELDS = {
    "schemaVersion",
    "name",
    "version",
    "runtime",
    "build",
    "modules",
    "sources",
    "config",
    "compatibility",
    "launch",
    "entrypoints",
    "fileAssociations",
    "exports",
    "provenance",
    "desktop",
}
RUNTIME_FIELDS = {"provider", "version", "source", "channel", "digest", "runner", "network", "image", "imageRef", "wineGraphics", "foundation"}
BUILD_FIELDS = {"network"}
LAUNCH_FIELDS = {"entrypoint", "args", "env", "workingDirectory"}
SOURCE_FIELDS = {"id", "name", "type", "policy", "url", "source", "path", "sha256", "description"}
ENTRYPOINT_FIELDS = {"id", "name", "executable", "args", "env", "workingDirectory"}
FILE_ASSOCIATION_FIELDS = {"entrypoint", "extensions", "mime"}
ALLOWED_SOURCE_TYPES = {"installer", "iso", "archive", "files", "prefix", "font", "other"}
ALLOWED_SOURCE_POLICIES = {"bring-your-own-files", "bring-your-own-installer", "bring-your-own-licensed-media", "bring-your-own-prefix", "redistributable", "synthetic-fixture", "external-local-file-required", "requires-local-installer-and-overlay", "class-marker-only"}
