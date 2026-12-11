# Local Wine Mono Chocolatey foundation

`cage build RECIPE --mono-foundation` selects local construction with
Wine Mono, external PowerShell and a native Scoop-based shim generator.
The recipe uses the ordinary `chocolatey` module. Existing ID-only lists and
historical foundation bindings keep their current behavior. For example:

```yaml
schemaVersion: cage.app/v0
name: 7zip-local
version: "1"
runtime:
  provider: wine
  version: "11.0"
  image: ghcr.io/pelagians/cage-wine@sha256:5515773f552f8f5a1f5d897c0f4caa9c4a1add745818eb26133d7c52c61dee18
build:
  network: bridge
modules:
  - type: chocolatey
    install:
      packages:
        - id: 7zip.install
          version: "26.6.0"
launch:
  entrypoint: C:/Program Files/7-Zip/7zFM.exe
```

Versioned entries also accept `sha512`, the lowercase hex digest of the
original nupkg. Cage verifies exact requests against Chocolatey's live
inventory and then verifies the exported nupkg and nuspec on the host.
Public Community feed packages must match the host-resolved exact
SHA-512 receipt. For other HTTPS feeds a pinned `sha512` is required.
Use separate IDs across ordered Chocolatey modules. Versioned entries
execute in recipe order; an ID-only module keeps its existing grouped
install. A failed install or receipt prevents application registration.

For pre-execution verification, add `--verified-chocolatey-inputs` to the
container build. Declare an exact version for every package, including
transitive dependencies, and use the same HTTPS v2 feed throughout the
recipe. Cage resolves the public feed receipt, compares any recipe SHA-512,
then downloads and checks each nupkg and its embedded ID and version before
starting the application container. Custom feeds require a recipe SHA-512
for each package. Keep recipe hashes to bind future builds to the same
bytes independently of the public feed's current metadata.

Cage records nuspec dependency ranges and rejects missing declarations.
Chocolatey handles version ranges, framework selection, dependency
ordering, and package validation against the read-only staged feed. The
bundle records acquisition in `metadata/chocolatey-verified-inputs.json`
and still checks the installed files and exact inventory. This does not
verify network downloads made by installer scripts: for example jq's nupkg
requires the checksummed external executable even when the nupkg is served
locally. `--foundation-offline` governs the separate foundation producer.

## Build inputs and reproducibility

List the supported construction **candidates** with
`cage foundations --mono-foundation`. `--include-experimental` lists the
separate opt-in Experimental runner. Candidate definitions are not
qualification claims. `cage plan RECIPE --mono-foundation` exposes the
exact runner and complete input lock without contacting a registry.

`foundations/mono/inputs.json`, `open-inputs.json` and `nuget-lock.json`
bind the source, toolchain and dependencies. From an installed wheel,
prepare the filtered source and helper inputs:

```sh
python3 -m foundations.mono.prepare_inputs "$PWD/vendor"
```

The helper checks the exact fetched revisions, excludes the proprietary
generator and its notice, and checks all three generated archives against
the installed lock. `--vendor-package` uses an already acquired official
package. The equivalent manual preparation is:

```sh
mkdir -p vendor
git -C /path/to/choco archive 37541d3b7e7b3079d69e70a0bfd70f302b808e4d \
  -- . ':(exclude)lib/PowerShell' \
  ':(exclude)src/chocolatey.resources/tools/shimgen.exe' \
  ':(exclude)src/chocolatey.resources/tools/shimgen.license.txt' |
  gzip -n > vendor/chocolatey-37541d3-scoop-source.tar.gz
git -C /path/to/ScoopInstaller-Shim archive 12e61a77fc9d869c536c29b6699b7bc6641c47b5 \
  -- zig/shim.zig zig/version LICENSE UNLICENSE SPEC.md |
  gzip -n > vendor/scoop-shim-12e61a7.tar.gz
python3 - /path/to/chocolatey.2.7.4.nupkg <<'PY'
import hashlib
import sys
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

original = Path(sys.argv[1])
if hashlib.sha256(original.read_bytes()).hexdigest() != \
        "aec2dbd6ce91b7378eb4a0c21524e748d30332ea856e898404999f77328bd504":
    raise SystemExit("Unexpected Chocolatey nupkg")
with ZipFile(original) as src, ZipFile("vendor/chocolatey.2.7.4-scoop-helpers.zip", "w") as dst:
    for member in src.infolist():
        if (member.filename.startswith("tools/chocolateyInstall/")
                and not member.filename.casefold().endswith(("/shimgen.exe", "/shimgen.license.txt"))):
            dst.writestr(member, src.read(member), compress_type=ZIP_STORED)
PY
cage build RECIPE --mono-foundation --foundation-inputs "$PWD/vendor" \
  --foundation-cache-dir /path/to/private/cache
```

Cage checks the exact archive bytes. Supply the NuGet.Client archive,
its submodule archives and package feed from the
[source-XDT lock](licensing/source-xdt-qualification.md) in the same
directory. The other downloadable runtime assets can be acquired from
their pinned origins. `--foundation-offline` uses supplied or previously
verified cached vendor assets and
preloaded immutable images for construction; it does not disable HTTPS
in the separate application build. The pinned SDK builds offline with
only the locked NuGet packages, verifies the `net48` package closure,
and stages the unofficial `2.7.4-cage-source-xdt` CLI with component notices.
The NuGet targeting pack is build-time reference metadata only.

The generator keeps Chocolatey's tool location and supported generator
arguments. Its launchers use an embedded configuration and Windows
console and GUI subsystems. Both automatic shims and `Install-BinFile`
are supported; requested icons and proprietary `--shimgen-*` launcher
switches are outside this interface. Package uninstall removes the shim
executable. The legacy Mono profile still requires an exact written
`cage.mono-shimgen-authorization/v1` record when used in a package build.

The producer verifies the Wine image and loaders, provisions Wine Mono
and PowerShell ZIP in a clean prefix, and verifies the wrapper, compiler,
and package lifecycle in a disposable copy. The plan binds the Mono
method, version and payload digest for each exact runner. Development
uses its carrier's 11.3.0 add-on; the other candidates use the verified
10.4.1 MSI. The native generator requires no extra Mono compiler
references.

Cage atomically saves the foundation under its construction key, with
separate archive and manifest digests. Each application receives a fresh
writable copy. The consumer verifies the archive and actual executable
and library hashes before adding Chocolatey's existing opt-in for the
unofficial build. Do not configure this option at the Wine, host, or
Chocolatey global level.

## Independent runtime qualification

The runtime workflow can run the Mono qualification lane on a dedicated
private worker after a maintainer explicitly configures
`CAGE_MONO_QUALIFICATION_ENABLED` and `CAGE_MONO_QUALIFICATION_STATE`.
Restrict the `cage-mono-qualification` group to this repository and
workflow on `main`, and protect the `mono-authorized-qualification`
environment. The worker needs isolated
rootless Podman, the digest-pinned OCI images (including the SDK), Python,
`curl`, `jq`, `7zz`, and a mode-0700 state directory with the locked inputs
under `vendor/` and an offline build/install wheelhouse under `wheelhouse/`.
Private runner archives may be imported into that store
beforehand; no aliases substitute for missing manifests.

The job uses installed Cage and pre-execution verification for the exact
public 7-Zip and jq workloads. Allow the worker to reach the Community feed
and its HTTPS redirect endpoints plus the exact upstream installer downloads.
The controlled producer and app receipt launches run separately with
network disabled.
It keeps previous successful proofs locally and skips an unchanged key
only when the application and lifecycle receipts, sealed producer cache,
and locally loaded carrier manifest and config still verify. The construction
key includes the consumer assets and the application proof fixtures. For
manual qualification, set `CAGE_INCLUDE_EXPERIMENTAL=true` to include
Soda Experimental. An independent foundation job does not gate the
plain OCI candidate jobs. The workflow reports compact results and does
not upload the prepared prefix or application bundles.

## Upstream review and distribution

The external build excludes the legacy host code and `Pipeline`-typed
members only when selected. The ordinary build's interfaces and behavior
remain unchanged. A maintainable upstream evolution would move the
in-process host types and their assembly resolver to an optional adapter,
leave the external execution contract free of SMA types, and retain a
compatibility surface for existing extension consumers in the default
build. Test public API compatibility and both build modes on upstream
before submitting. The current local build intentionally does not claim
official Chocolatey signing or extension compatibility.

The prepared prefix remains local-only. Chocolatey, PowerShell, Wine
Mono, Synchro, and separately bundled tools have separate licenses.
Preserve the source lock, notices and component terms. Replacing native
Framework does not clear redistribution of the resulting prefix.
