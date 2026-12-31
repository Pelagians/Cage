"""Runtime catalog loader and matrix generator for Cage.

The catalog is the single source of truth for supported runtime provider
versions, local image refs, published GHCR image refs, Dockerfiles, and
container build arguments. Mutable aliases such as ``latest`` resolve to pinned
runner versions before they enter bundle metadata.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

CATALOG_PATH = Path(__file__).with_name("catalog.json")
ROOT = Path(__file__).resolve().parents[1]
CANDIDATE_CHANNELS = {"wine-development": "development", "soda": "soda", "soda-experimental": "soda-experimental"}


def host_architecture(value: str) -> str:
    aliases = {"amd64": "x86_64", "x86_64": "x86_64", "arm64": "aarch64", "aarch64": "aarch64"}
    if not isinstance(value, str) or value.lower() not in aliases:
        raise ValueError(f"unknown runtime target architecture: {value!r}")
    return aliases[value.lower()]


def desktop_target(provider="wine"):
    if provider == "wine-arm64ec":
        from runtime.arm64ec import runtime_target
        return runtime_target()
    return json.loads(Path(__file__).with_name("desktop-wine-11.0.json").read_text())


def guest_machine(target):
    """The launch program's COFF machine is independent of the Wine prefix."""
    return 0x14C if target and target["windowsArchitecture"] == "i386" else 0x8664


def select_runtime_target(rows, runtime, architecture, *, wine_version=None):
    """Select one exact declaration. Channel aliases and catalog defaults are not pins."""
    arch = host_architecture(architecture)
    if runtime.image or runtime.digest or runtime.source:
        raise ValueError("custom runtime conflicts with declared targets")
    catalog = load_catalog()
    primary = []
    alternates = []
    for row in rows:
        provider, version = row["provider"], row["version"]
        entry = _resolve(catalog, provider, version)
        # Explicit alternate Wine versions are admitted only for signed shared
        # construction. They cannot be substituted for an eager carrier.
        if not entry and provider == "wine" and re.fullmatch(r"11\.[0-9]{1,2}", version):
            alternates.append(row)
        elif not entry or not entry.runtime_usable or entry.version != version:
            raise ValueError("unknown runtime target or channel")
        if (row["architecture"] != (entry.architecture if entry and entry.architecture else "x86_64")
                or "channel" in row and (not entry or row["channel"] != entry.channel)):
            raise ValueError("unknown runtime target or channel")
        if (provider, version) == (runtime.provider, runtime.version):
            if runtime.channel and (not entry or entry.channel != runtime.channel):
                raise ValueError("conflicting runtime channel")
            primary.append(row)
    if len(primary) != 1:
        raise ValueError("primary runtime target was not requested or is ambiguous")
    matches = [row for row in rows if row["architecture"] == arch]
    if wine_version is not None:
        matches = [row for row in matches if row["version"] == wine_version and row["provider"] == "wine"]
    elif primary[0] in matches:
        matches = primary
    if len(matches) != 1:
        raise ValueError(f"runtime target for {arch} was not requested or is ambiguous")
    chosen = matches[0]
    if wine_version is None and chosen in alternates:
        raise ValueError("uncatalogued Wine version needs explicit signed shared construction")
    return chosen


def execution_error(runtime: dict[str, Any]) -> str | None:
    """Current execution support is separate from stored artifact verification."""
    provider = runtime.get("provider")
    launcher = runtime.get("launcher") or "wine"
    if launcher != "wine" or (provider is not None and (
            not isinstance(provider, str) or get_provider(provider) is None)):
        return f"unsupported Cage execution runtime: provider={provider!r}, launcher={launcher!r}"
    return None


@dataclass(frozen=True)
class CatalogVersion:
    provider: str
    version: str
    requested_version: str
    resolved_version: str
    build_value: str
    tag: str
    channel: str | None
    ci_build: bool
    runtime_usable: bool
    launcher: str
    notes: str
    local_image: str
    published_image_name: str
    dockerfile: str
    build_arg: str
    default_registry: str
    family: str | None = None
    runner: str | None = None
    runner_version: str | None = None
    package_version: str | None = None
    launcher_version: str | None = None
    aliases: tuple[str, ...] = ()
    publish_tags: tuple[str, ...] = ()
    architecture: str | None = None
    session_contract: str | None = None

    @property
    def local_ref(self) -> str:
        return f"{self.local_image}:{self.tag}"

    @property
    def published_repository(self) -> str:
        return f"{self.default_registry}/{self.published_image_name}"

    @property
    def published_ref(self) -> str:
        return f"{self.published_repository}:{self.tag}"

    @property
    def published_alias_refs(self) -> tuple[str, ...]:
        return tuple(
            f"{self.published_repository}:{tag}"
            for tag in self.publish_tags
        )

    @property
    def dockerfile_path(self) -> Path:
        return ROOT / self.dockerfile

    def build_arg_line(self) -> str:
        return f"{self.build_arg}={self.build_value}"

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "provider": self.provider,
            "version": self.version,
            "requestedVersion": self.requested_version,
            "resolvedVersion": self.resolved_version,
            "buildValue": self.build_value,
            "tag": self.tag,
            "channel": self.channel,
            "ciBuild": self.ci_build,
            "runtimeUsable": self.runtime_usable,
            "launcher": self.launcher,
            "notes": self.notes,
            "localImage": self.local_image,
            "localRef": self.local_ref,
            "publishedImageName": self.published_image_name,
            "publishedRef": self.published_ref,
            "publishedAliasRefs": list(self.published_alias_refs),
            "dockerfile": self.dockerfile,
            "buildArg": self.build_arg,
            "buildArgLine": self.build_arg_line(),
            "aliases": list(self.aliases),
            "publishTags": list(self.publish_tags),
            "family": self.family,
            "runner": self.runner,
            "runnerVersion": self.runner_version,
            "packageVersion": self.package_version,
            "launcherVersion": self.launcher_version,
        }
        return {k: v for k, v in payload.items() if v not in (None, [], ())}


def load_catalog(path: Path = CATALOG_PATH) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("schemaVersion") != "cage.runtime-catalog/v0":
        raise ValueError("runtime catalog schemaVersion must be cage.runtime-catalog/v0")
    if not isinstance(data.get("providers"), dict):
        raise TypeError("runtime catalog providers must be an object")
    return data


def list_catalog_providers() -> list[str]:
    return sorted(load_catalog()["providers"])


def get_provider(provider: str) -> dict[str, Any] | None:
    return load_catalog()["providers"].get(provider)


def published_repository(family: str) -> str:
    catalog = load_catalog()
    provider = catalog["providers"].get("staging" if family == "wine-staging" else family)
    if provider is not None:
        name = provider["publishedImageName"]
    elif family in CANDIDATE_CHANNELS and family in catalog["releaseSources"]:
        name = f"cage-{family}"
    else:
        raise ValueError(f"runtime family has no published repository: {family}")
    return f"{catalog['defaultRegistry']}/{name}"


def is_release_candidate(provider: str, version: str, channel: str | None, image: str | None) -> bool:
    """Explicit opt-in to a digest-pinned release outside the bundled catalog."""
    soda = r"[0-9]+\.[0-9]+-[0-9]+"
    versions = {"development": r"[0-9]+\.[1-9][0-9]*", "soda": soda, "soda-experimental": soda}
    if provider != "wine" or channel not in versions or not re.fullmatch(versions[channel], version):
        return False
    family = next(family for family, name in CANDIDATE_CHANNELS.items() if name == channel)
    repository = re.escape(published_repository(family))
    return re.fullmatch(rf"{repository}@sha256:[a-f0-9]{{64}}", image or "") is not None


def resolve_catalog_version(provider: str, version: str | None = None,
                            channel: str | None = None) -> CatalogVersion | None:
    return _resolve(load_catalog(), provider, version, channel)


def _resolve(catalog: dict[str, Any], provider: str, version: str | None,
             channel: str | None = None) -> CatalogVersion | None:
    pdata = catalog["providers"].get(provider)
    if pdata is None:
        return None

    versions = pdata.get("versions", {})
    aliases = pdata.get("versionAliases", {}) or {}
    requested = version or "default"
    if requested == "default":
        resolved = str(pdata.get("defaultVersion"))
    else:
        resolved = str(aliases.get(requested, requested))

    vdata = versions.get(resolved)
    if vdata is None and channel:
        for candidate_version, candidate_data in versions.items():
            if candidate_data.get("channel") == channel:
                resolved = candidate_version
                vdata = candidate_data
                break
    if vdata is None:
        return None

    resolved_aliases = tuple(
        alias for alias, target in aliases.items() if str(target) == resolved
    )
    publish_tags = tuple(vdata.get("publishTags") or resolved_aliases)
    runner = str(vdata.get("runner", pdata.get("runner", provider)))
    runner_version = str(vdata.get("runnerVersion", resolved))

    return CatalogVersion(
        provider=provider,
        version=resolved,
        requested_version=requested,
        resolved_version=resolved,
        build_value=str(vdata.get("buildValue", resolved)),
        tag=str(vdata.get("tag", resolved)),
        channel=vdata.get("channel"),
        ci_build=bool(vdata.get("ciBuild", False)),
        runtime_usable=bool(vdata.get("runtimeUsable", True)),
        launcher=str(pdata.get("launcher", "wine")),
        notes=str(pdata.get("notes", "")),
        local_image=str(pdata["localImage"]),
        published_image_name=str(pdata["publishedImageName"]),
        dockerfile=str(pdata["dockerfile"]),
        build_arg=str(pdata["buildArg"]),
        default_registry=str(catalog.get("defaultRegistry", "ghcr.io/pelagians")),
        family=(str(vdata.get("family", pdata.get("family")))
                if vdata.get("family", pdata.get("family")) is not None else None),
        runner=runner,
        runner_version=runner_version,
        package_version=(str(vdata.get("packageVersion"))
                         if vdata.get("packageVersion") is not None else None),
        launcher_version=(str(vdata.get("launcherVersion", pdata.get("launcherVersion")))
                          if vdata.get("launcherVersion", pdata.get("launcherVersion")) is not None else None),
        aliases=resolved_aliases,
        publish_tags=publish_tags,
        architecture=pdata.get("architecture"),
        session_contract=pdata.get("sessionContract"),
    )


def _entries(*, ci_only: bool = False) -> Iterator[CatalogVersion]:
    catalog = load_catalog()
    for provider, data in sorted(catalog["providers"].items()):
        for version in sorted(data.get("versions") or {}):
            entry = _resolve(catalog, provider, version)
            if entry is not None and (not ci_only or entry.ci_build):
                yield entry


def ci_matrix() -> dict[str, list[dict[str, str]]]:
    return {"include": [{
        "provider": entry.provider,
        "version": entry.version,
        "requested_version": entry.requested_version,
        "resolved_version": entry.resolved_version,
        "tag": entry.tag,
        "dockerfile": entry.dockerfile,
        "build_arg": entry.build_arg_line(),
        "image_name": entry.published_image_name,
        "published_repository": entry.published_repository,
        "published_ref": entry.published_ref,
        "published_alias_refs": "\n".join(entry.published_alias_refs),
        "local_image": entry.local_image,
        "runtime_usable": str(entry.runtime_usable).lower(),
    } for entry in _entries(ci_only=True)]}


def shell_build_entry(provider: str, version: str) -> str:
    entry = resolve_catalog_version(provider, version)
    if entry is None:
        raise SystemExit(f"Unknown runtime catalog entry: {provider}:{version}")
    values = {
        "CATALOG_PROVIDER": entry.provider,
        "CATALOG_REQUESTED_VERSION": entry.requested_version,
        "CATALOG_VERSION": entry.version,
        "CATALOG_RESOLVED_VERSION": entry.resolved_version,
        "CATALOG_TAG": entry.tag,
        "CATALOG_LOCAL_IMAGE": entry.local_image,
        "CATALOG_PUBLISHED_IMAGE_NAME": entry.published_image_name,
        "CATALOG_DOCKERFILE": entry.dockerfile,
        "CATALOG_BUILD_ARG_LINE": entry.build_arg_line(),
        "CATALOG_PUBLISH_TAGS": " ".join(entry.publish_tags),
    }
    return "\n".join(f"{k}={shlex.quote(v)}" for k, v in values.items())


def shell_build_list() -> str:
    return "\n".join("\t".join([
        entry.provider, entry.version, entry.tag, entry.local_image,
        entry.dockerfile, entry.build_arg_line(), entry.published_image_name,
        " ".join(entry.publish_tags),
    ]) for entry in _entries(ci_only=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m runtime.catalog")
    parser.add_argument("--ci-matrix", action="store_true",
                        help="Print GitHub Actions matrix JSON")
    parser.add_argument("--shell-build-list", action="store_true",
                        help="Print tab-separated local build entries")
    parser.add_argument("--shell-build-entry", nargs=2,
                        metavar=("PROVIDER", "VERSION"),
                        help="Print shell assignments for one build entry")
    parser.add_argument("--list", action="store_true",
                        help="Print the normalized catalog entries as JSON")
    parser.add_argument("--published-repository", metavar="FAMILY",
                        help="Print the registry repository for a runner family")
    args = parser.parse_args(argv)

    if args.published_repository:
        print(published_repository(args.published_repository))
    elif args.ci_matrix:
        print(json.dumps(ci_matrix(), separators=(",", ":")))
    elif args.shell_build_list:
        print(shell_build_list())
    elif args.shell_build_entry:
        print(shell_build_entry(args.shell_build_entry[0],
                                args.shell_build_entry[1]))
    elif args.list:
        entries = [entry.to_dict() for entry in _entries()]
        print(json.dumps(entries, indent=2, sort_keys=True))
    else:
        parser.print_help()
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
