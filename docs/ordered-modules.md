# Ordered application modules

Cage executes `modules` in declaration order. Foundation selection, prefix
initialization or adoption, launch configuration, Linux state capture and
artifact sealing are separate lifecycle operations. `build/build-plan.json`
defines the ordered IDs used by the build script, graph and evidence. A
failed build records its operation ID in `logs/failed-operation`.

## Inputs and paths

| Path | Meaning |
| --- | --- |
| `sources/setup.msi` | Workspace input, read-only in the build at `/workspace/sources/setup.msi` |
| `/work/unpacked/setup.exe` | Temporary build state, discarded after the build |
| `/etc/vendor-app/config` | Linux application state, captured only when a script declares it in `outputs` or an extract module targets it |
| `C:/Program Files/App/file` | Active Wine prefix `drive_c`; file destinations resolve there |
| `D:/setup.exe` | Explicit, currently mounted ISO media drive; never inferred from an ISO |

Workspace file inputs are audited; SHA-256 is checked when declared. `install`, `files`, registry file imports, script files, ISO, extraction, and DLL deployment use the same source verification pass. A media drive input is bound to the preceding named mount operation. Sources should be immutable and include a SHA-256 when available.

`install` accepts `source`, optional `installer: exe|msi`, `args` (list),
`workingDirectory`, `environment`, `timeout` (seconds), `expectedExitCodes`
and `sha256`. Only `.exe` and `.msi` infer an installer. MSI defaults to
`/qn /norestart` when `args` is omitted; EXE has no default silent flags.
Chocolatey uses a separate module. Cage adopts its verified foundation once
and runs each package action at its declared position, with both per-action
and combined evidence. See [Chocolatey configuration](mono-chocolatey.md).

`script` accepts exactly one of `run` or `file`, plus `shell: /bin/bash|/bin/sh`, `workingDirectory`, string `environment`, positive `timeout`, `user: root`, and nonempty `outputs`. It is an explicitly unsafe escape hatch. `outputs` must name absolute application-owned Linux paths, such as `/etc/vendor-app` or `/opt/vendor-app`. Shell commands run as root during the ordered build; Wine and application operations continue to run as the `abc` application user. The selected runtime image must advertise `root-build-operations=v1`, so older images fail before execution. That capability is part of a newly built runtime identity and needs its normal qualification; the pinned foundation image stays unchanged. At the end, Cage copies the *resulting files* into a deterministic `linux-state.tar` with file modes and owners, checks its contents, and seals its hash against the immutable base image digest. It does not rerun scripts at export. Undeclared container filesystem changes are discarded; protected Shell/runtime locations, including `/init`, `/usr`, and Cage's lifecycle paths, cannot be declared as outputs. A recipe requiring changes to those components needs a separately qualified derived runtime. Recipes using Chocolatey foundations reject arbitrary script, registry, extraction, and DLL mutations of the prepared foundation.

Normal `cage run` constructs and caches a derived application runtime image from the sealed Linux snapshot when needed. OCI export uses the same snapshot layer over the pinned base image, plus the built Windows prefix bundle and launch contract. `RUN rm -rf` on declared outputs followed by `ADD linux-state.tar /` replaces their complete final trees, including removals within a declared directory. The derived image tag hashes the immutable base reference and the deterministic archive; `metadata/linux-state.json` binds it to the bundle. OCI export may additionally add graphics-specific labels and bundle metadata. Pelagian Shell `/init` remains inherited from the qualified base.

For a locally built, unpublished CI candidate, Cage records its content-addressed image ID as the base identity. Docker BuildKit cannot use that bare ID in `FROM`, so export stages a local tag and verifies that it resolves to the recorded ID before building. Published runtimes continue to use their repository digest directly.

`install.expectedExitCodes` matches every Unix process status, including zero.
It cannot observe the full Windows MSI return code (for example `3010`). Use
`windows-service` for supported checked servicing and restart evidence. A
hashed media installer resolves through the active drive mapping and verifies
the mounted file before Wine starts.

`extract` accepts ZIP archives targeting an empty, non-root `C:` directory.
It also supports ZIP, TAR and explicitly selected ISO extraction to Linux
destinations, and pinned CAB member extraction to `C:`.

## Registry, DLLs, checks

`registry` accepts exactly one of `file` (optional `sha256`) or `changes`. Structured `set`, `deleteValue`, and `deleteKey` compile into a `.reg` import. Set supports `string`, `expandString`, `dword`, `qword`, and hex `binary`; omitted `name` selects the unnamed default value. Keys must start with `HKCU` or `HKLM`. The operation records the active prefix and application Wine user. Explicit 32/64 view selection and alternate users are rejected until Wine-specific behavior is qualified; use the default view. File imports are declared verified inputs.

Use [`dxvk` and `vkd3d-proton`](capabilities/README.md#vulkan-dxvk-and-vkd3d-proton)
for automatic installation of Direct3D translators. Each defaults to the
latest release qualified by the installed Cage version. Set `version` to a
quoted supported version to pin it. They share DXGI and set native launch overrides.
The host prepares verified archives only for real builds. Declaring either
module leaves the application's GPU and network permissions unchanged.

`dll` has independent `install` and `overrides` operations. Installation requires a source, SHA-256, and explicit `system32` or `syswow64` target. Loader policies accept `native`, `builtin`, both orders, or `disabled`. The generic `dll` module requires you to supply the file. Optional `evidence` carries an ID, observed failure, artifact path, and tested runtime identity into the operation record. Global `compatibility.dllPolicy` remains a launch policy for existing v0 recipes; migrate build-time mutations to ordered `dll`. `check` supports a file existence/hash assertion or an explicit command/exit-code assertion at its recipe position. Command checks are marked unsafe. Final artifact verification still runs independently.

Global `compatibility.dllPolicy` is launch-only. Build setup clears inherited `WINEDLLOVERRIDES` so ordered `dll` registry overrides affect later build operations. At launch, global policy takes precedence through the environment even when it differs from the prefix registry. Move build-time policy into ordered `dll` modules; explicit per-operation environment can override registry loader behavior for that operation. `system32` is the 64-bit directory in win64 prefixes; `syswow64` is the 32-bit directory and is rejected for win32 prefixes. The generic DLL installer does not inspect PE architecture. The pinned Direct3D modules check it automatically.

Prefix initialization alone uses Cage's scoped `mscoree,mshtml=` bootstrap override to avoid Wine Mono/Gecko setup. It does not persist into subsequent ordered operations or the final launch policy.

## ISO and extraction

`iso` is a named resource. `mount` requires `id`, ISO `source`, `drive: D` (or another D–Y letter), and `mountPath` to an operator-mounted, read-only host directory inside the workspace. Cage verifies that the host path is an actual read-only mountpoint, exposes it through the read-only workspace bind, maps it to a Wine CD-ROM drive, and records the `host-mounted-read-only` backend. The ISO file is separately hash verified when `sha256` is declared. The operator is responsible for proving that the mountpoint presents *that exact ISO*; Cage currently cannot authenticate this relationship. Missing mount support fails before container execution. No loop mount, privilege escalation, or implicit extraction fallback exists. `unmount` names the resource; unmatched release and use of inactive drive letters fail compilation. Outstanding media are released before sealing. Container failure discards its temporary prefix and mount mapping. Build-only mappings do not enter the bundle. Runtime media needs a future explicit runtime dependency.

`extract` takes `source`, `target`, optional `sha256`, and `maxBytes`. It accepts tested ZIP and TAR variants through Python's archive libraries. ISO requires an explicit `backend: bsdtar|7z` available in the build image, and otherwise fails clearly. The chosen backend is recorded in the plan. The shared safe media extractor rejects traversal and links, checks quotas, and requires an empty target. `/work/...` is temporary; an application-owned target outside `/work` is captured in the final Linux image. Extraction is a separate operation from mounting.

Disc A completing, unmounting, then mounting disc B for a *new* installer fits sequential modules. An installer already running and prompting for disc 2 needs a future explicit media-swap or interactive installer mechanism.

## Foundation state and private feeds

Producer-owned foundation state is distinct from application-specific
registry, DLL and shim operations. Private feeds need their own authenticated,
verifiable package receipts. The [Chocolatey guide](mono-chocolatey.md)
describes the verified offline package path and its limits.

## Deliberately deferred

A genuine Containerfile fragment would need a builder that executes `RUN --mount`, `ENV`, `LABEL`, and `COPY` at the specified recipe position and checks protected runtime changes before claiming qualification. A final-export-only fragment changes semantics, so `containerfile` remains unsupported. Explicit registry views/users, additional rootless ISO/FUSE backends and in-process disc swaps require targeted integration work. Chocolatey package version pinning and verified acquisition are supported within the limits described in the [Chocolatey guide](mono-chocolatey.md).

The future compatibility catalogue should hold evidence-backed fixes that expand *in place* into ordinary registry/DLL/check/install operations, never another executor. Its evidence should identify application/version, failure category and diagnostic artifact, tested Cage and Wine runtime identities, selected ordered operations, checks, result, and limitations. A separately versioned shim artifact should record its source/build provenance, architecture, interfaces, hash, destination, override policy, tested runtimes, and evidence. Wine source patches belong to runtime construction, requalification, and a new immutable runtime digest; an application recipe cannot mutate Wine itself or retain stale qualification metadata. No application recipe `wine-patch` module exists.
