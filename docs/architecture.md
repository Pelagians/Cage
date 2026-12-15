# Cage Architecture

Cage is an application-first construction and distribution toolchain. It transforms declarative recipes and verified inputs into application artifacts for independently qualified compatibility runtimes and deployment targets.

## Component model

Application recipe → source verification → runtime resolution → ordered construction → artifact verification → target-specific distribution → application execution.

The recipe describes the application rather than a manually configured Wine environment. Each target resolves its own runtime, construction requirements and execution contract.

Current distribution targets include:

- Flatpak for Linux desktop applications.
- AppImage for portable standalone applications.
- OCI for containerized, headless and streamed applications.

Flatpak is the primary long-term desktop distribution target. Shared runtimes, deferred local construction, macOS and Android support are described in the [roadmap](roadmap.md).

Application construction, distribution and persistent state remain separate concerns. Cage does not require a particular Linux distribution or downstream orchestration platform.

## Design decisions

### 1. Artifact model

Cage is application-first. The user-facing artifact is an application artifact; the current v0 execution bundle is a sealed filesystem staging/debug representation:

```text
<name>-<version>/
  manifest.cage.json
  prefix/drive_c/
  runtime/runtime.json
  launch/entrypoint.json
  metadata/provenance.json
  metadata/graph.json
  build/build-plan.json
  logs/build.log
```

The bundle includes the built prefix, runtime binding, normalized recipe and manifest, launch definition, metadata, hashes, provenance, logs and `metadata/graph.json` as build and provenance metadata.

The verified application artifact is the central abstraction. OCI, Flatpak and AppImage are distinct distribution formats with independently qualified runtime and execution contracts.

No individual distribution format defines Cage's application model. Immutable application content remains separate from writable application state.

### 2. Recipe schema v0

The primary shareable authoring format is strict YAML (`cage.app/v0`). JSON remains supported for generated, normalized, test, and CLI-driven inputs. The recipe defines application identity, runtime provider, ordered modules, compatibility policy, launch entrypoint, exports, sources, hashes, and provenance.

### 3. Runtime abstraction layer

`runtime/catalog.json` lists Wine Stable, Wine Staging, and the separate
experimental ARM64EC carrier. The catalog distinguishes mutable aliases
(`latest`, `previous`, etc.) from pinned runtime image versions and writes both
requested and resolved versions into bundle metadata.

Downloadable runner archives are modeled separately from runtime image providers. `runtime.runner` can request a cacheable Wine runner alias such as `pol-8.2`; `runtime/runner_catalog.py` resolves that alias to a pinned PlayOnLinux/Phoenicis upstream Wine tarball URL/SHA-256, while `runtime/runner_cache.py` downloads, verifies, extracts, and diagnoses the local runner cache. The `pol-*` labels are not a separate PlayOnLinux provider.

### 4. Builder pipeline

The pipeline initializes bare Wine or adopts a verified foundation, then
executes ordered module steps, writes launch metadata, and exports the prefix.

### 5. Compatibility policy layer

`core/compatibility.py` normalizes compatibility intent into
`cage.compatibility-policy/v0`. The builder applies prefix architecture and
Windows version; ordered DLL operations can change loader policy during the
build. The launchers compile the global DLL policy and environment for launch.
Renderer installation and fallback selection are not implemented.

This layer intentionally avoids raw loader-order and trace-control schema. Those stay debug/research-only until hard app failures justify them.

### 6. Source integrity and compatibility evidence

`core/sources.py` verifies local source presence and sha256 values before real Wine work. It emits `cage.source-integrity/v0`, resolving `file://` and relative paths against the workspace root used by the build container.

`compat/evidence.py` emits `cage.compat-test/v0`: source integrity, bundle creation, bundle verification, run-plan evidence, and optionally real build/run execution evidence. `--mode dry-run` is dependency-light. `--mode build` runs the real container build after source integrity passes. `--mode run` adds bounded app launch evidence. The evidence envelope stays stable as execution depth increases.

`compat/corpus.py` and `compat/corpus/apps.json` provide the packaged `cage.compat-corpus/v0` seed list for app testing. The corpus is a curation/input layer, not an automatic runtime selector.


### 7. BYO files and suite metadata

`core/manifest.py` now normalizes source declarations with explicit source `type` and legal/source `policy`. This lets recipes distinguish a customer-provided installer, licensed media/ISO, file tree, font pack, or future prefix archive without Cage downloading or redistributing proprietary payloads.

`modules[].mappings[].mode: merge` is a files-module primitive: it layers the contents of a user-provided directory into a Windows target directory, which is the reproducible path for pre-installed app directories such as Office `Program Files` trees. BYO prefix import remains a possible convenience path, but the architectural bias is toward reproducible installers/media/files.

Suite metadata (`entrypoints[]` and `fileAssociations[]`) records multi-entry application suites. `cage run --entrypoint <id>` can select named entrypoints, and host file arguments are mounted read-only and routed into Wine as `Z:` paths.

Application recipes and compatibility knowledge may be shared independently of application payloads where permitted. Public recipes may describe construction from authorized vendor downloads, user-provided installers, original installation media or other verified sources.

Restricted application files, licensed prefixes, credentials and customer-specific material must remain private unless redistribution is authorized.

Recipe profiles are unsupported; recipes declare modules and compatibility policy explicitly.

`core/modules/` implements ordered application operations. Chocolatey package
actions use `modules[].packages`. Cage verifies and adopts the applicable
foundation once, proves a package lifecycle, then installs requested packages
in recipe order. The source-XDT construction binds the producer source, inputs
and Wine carrier. Use the [original verifier](licensing/foundation-distribution-readiness.md#standalone-prepared-runtime-provenance)
for predecessor artifacts. See [ordered modules](ordered-modules.md)
for plan, Linux image, media and compatibility operations.

### 8. Downloadable runner cache

`cage runners list|ensure|diagnose` exposes the runner-cache lifecycle. Diagnostics parse ELF interpreters so old 32-bit Wine builds can fail with actionable evidence such as missing `/lib/ld-linux.so.2` instead of an opaque shell error.

Real build/run execution keeps runner archives host-cached but container-executed: `runtime.runner` requests are mounted read-only at `/opt/cage-runner`, `CAGE_RUNNER_BIN` is exported, and the mounted `bin/` is prepended to `PATH` inside the runtime image. Host diagnostics may show missing 32-bit loader support, but execution can still proceed inside Wine runtime images because those images install i386 Wine support. A Chocolatey foundation binds Wine to an exact producer image digest, so its recipe cannot also select `runtime.runner`.

### 9. Execution graph

`metadata/graph.json` is first-class build/provenance output. It records runtime image selection, artifact identity, launch contract, graphics modes, build phase order, and exact-runtime compatibility and requested compatibility policy. It should not become a general runtime scheduler; runtime execution should verify the artifact, prepare state, start display services if requested, and launch the application contract.

### 10. Bundle inspection and verification

`cage bundle inspect` and `cage bundle verify` form the validation layer between bundle creation and future `cage run`. Verification consumes the bundle's manifest, runtime binding, launch contract, provenance, build plan, and `metadata/graph.json` without requiring container execution.

### 11. Local artifact index

`artifact/index.py` maintains the local `cage.artifact-index/v0` cache at `dist/.cage/artifacts.json` by default. `cage build` registers verified bundles by app name and version. `cage artifacts list` and `cage artifacts resolve <name[@version]>` expose the index, and `cage run` / `cage export oci` accept either direct bundle paths or app references.

### 12. Run planning and execution

`runtime/launcher.py` implements the current `cage run` path. It consumes verified bundle output, emits `cage.run-plan/v0` for dry runs, and executes the plan with Podman/Docker when not in dry-run mode. Every mode uses the same catalog Selkies image and inherited `/init` lifecycle. Headless mode publishes no host ports. Visible Selkies mode requires `--network bridge` and publishes only the browser HTTPS endpoint on container port `3001` to host loopback. PixelFlux remains loopback-only inside the container. Bundles are mounted read-only and prefixes are copied before launch so runtime mutation affects state, not the sealed artifact. If a graph requests `runtime.runner`, run planning records runner cache status and real execution requires a populated cache so the selected Wine runner can be mounted into the container.

### 13. OCI application export

`artifact/oci.py` implements `cage export oci`. It consumes a verified bundle, emits `cage.oci-export-plan/v0` in dry-run mode, stages a build context with a copied bundle plus `metadata/artifact.json`, generates a runnable app `Containerfile`, and builds with Podman/Docker when not in dry-run mode.

Headless and interactive exports use the same graph-resolved universal Selkies runtime and inherit `/init`. Both embed the bundle at `/opt/cage/bundle`. Runtime state and exports are separate at `/var/lib/cage/state` and `/exports`.

When `--push` is used, export records repo digest identity from image inspection. `cage image verify` then compares OCI labels to embedded `metadata/artifact.json` so registry/scheduler-visible labels cannot silently drift from Cage artifact semantics.

### 14. Kubernetes manifest export

`artifact/kube.py` implements `cage export kube`. It consumes a verified bundle or app-name reference and emits `cage.kube-export/v0` plus Kubernetes YAML. The emitter requires digest-pinned image refs by default and creates a Deployment plus state/export PVCs unless `--no-pvc` is set. Labels are normalized for Kubernetes selectors, while exact Cage artifact metadata is preserved in annotations.

Cage supports OCI output for distribution and Kubernetes execution as a downstream substrate, but Cage must not depend on Kubernetes internally. The Kubernetes path is manifest generation only: no namespace creation, no `kubectl apply`, no tenant/session policy, and no downstream production automation authority.

### 15. Desktop application export

Flatpak and AppImage exports consume verified, target-specific desktop bundles constructed through the shared recipe pipeline.

Flatpak provides native Linux application distribution, sandboxing and platform dependency management. AppImage provides portable application files with bundled compatibility components.

Both formats preserve application provenance and separate immutable application content from writable state. Managed profiles extend these contracts with capability verification, signed delivery, updates and rollback.

See [Flatpak exports](desktop-exports.md), [AppImage exports](appimage-exports.md) and [trusted releases](trusted-releases.md).

## Non-goals

Cage is not intended to:

- Replace Wine or maintain an independent Wine implementation.
- Implement a general-purpose container runtime.
- Replace existing native application package managers.
- Make mutable graphical Wine prefix management its primary application model.
- Require proprietary accounts, services or centralized distribution infrastructure.
- Incorporate downstream business logic, orchestration or tenant policy.
- Circumvent software licensing or access controls.

Cage composes existing technologies rather than unnecessarily duplicating their responsibilities.
