# Ordered Windows compatibility construction

Cage recipes already execute `modules` in order. `install` runs EXE/MSI
inputs, `registry` and `dll` apply explicit changes, `files` stages the
application, and `check` can verify a file or run an explicit probe
before the next operation. `winetricks` executes the requested verbs in
sequence; a verb name alone does not pin its downloaded payloads. Global
launch DLL overrides do not control earlier installers; declare overrides
on the relevant installer or apply a registry operation before it.

The existing planner initializes bare Wine or adopts one prepared
foundation **before** module execution. The prepared foundation supplies
Chocolatey's own managed runtime and host contract; package operations
are ordered independently. `--mono-foundation` selects the exact Mono
candidate. `--local-foundation` and explicit authorized native profiles
select Microsoft Framework. The reviewed Wine Stable recipe path selects
source-XDT by default. A recipe without a prepared foundation can explicitly
construct its own prefix through
modules. Cage does not automatically remove Mono or install Framework
when a Windows application asks for it.

## New opt-in operations and inspection

For an installer with a staged and hashed source, `settleWine: true`
waits for the build prefix's Wine server to exit, after the installer
returns an allowed exit code and before the next module starts. The wait
is bounded and aborts the build on failure. It does not kill Wine, perform
a Windows reboot, or reinterpret a POSIX exit status as a Windows status
such as MSI `3010`. A future installer-specific reboot protocol needs a
Windows-side receipt and a verified restart/reprobe; never accept a
truncated status as evidence of it. Keep `expectedExitCodes` scoped to the
actual runner contract.

```sh
cage plan app.cage.yaml --ordered-history --workspace "$INPUTS"
```

The inspection requires an immutable OCI manifest reference. The root
binds the starting foundation or bare initialization, build policy and
runtime. Each stage binds its compiled operation, previous plan key and
local source observations. A later unchanged operation has a different
key if an earlier operation changes. Pin installer hashes and compare
actual outputs independently: an observed file without a declared hash,
directory, unpinned acquisition, or an opaque command is not the basis
for a reusable cache. This output is a plan, not execution or cache
eligibility evidence.

## Compatibility transitions

| Dependency | Model explicitly in recipe and verification |
| --- | --- |
| Wine Mono | Observe built-in Wine `mscoree`, both PE architectures and the actual assembly loader. Carrier addon and standalone MSI are distinct. Mono package activation must use an exact reviewed carrier or local input. |
| Framework 2.0, 3.0, 3.5 | CLR 2 line: 3.0/3.5 add libraries and servicing to that line, rather than selecting three independent CLR versions. Probe the CLR and required APIs/assemblies separately. |
| Framework 4.x | In-place update within the CLR 4 line, potentially alongside CLR 2. Test release registry keys and actual x86/AMD64 `mscoree`/CLR load; a version string alone is insufficient. |
| Modern .NET and Windows Desktop Runtime | Side-by-side by architecture and framework, with application roll-forward rules. Observe `Microsoft.NETCore.App` and `Microsoft.WindowsDesktop.App` separately. Neither replaces native .NET Framework. |
| VC++ and legacy DirectX | Keep x86 and AMD64 inputs distinct. VS 2015–2022 redistributables have a shared servicing line; older major CRTs and legacy DirectX component DLLs may coexist. Probe both architectures and specific component loads. |
| DLLs, registry and services | Reproduce installer-specific override scope, registry view, service registration and readiness; hash each supplied input and observe exact loaded modules. Avoid copying system DLLs between prefixes. |

Use bare Wine → Framework A → application → Framework B → x86/AMD64 VC++
→ extension → independent checks as a test sequence, not a known-good
transition. On a disposable prefix, compare native-to-native and
Mono-to-native independently: record Mono registration, registry views,
`mscoree` overrides, both managed loaders and the installed assemblies
before and after. Do not infer a supported native-to-Mono reversal.
Keep modern side-by-side and VC++ ordering probes separate. Native
installation requires written authorization for the exact original
installers and Wine use; no installer or prepared prefix is supplied.

After a managed runtime transition, a subsequent Chocolatey module must
run against a requalified actual Chocolatey loader and external
PowerShell, and must pass a pinned install/uninstall test in the same
prefix. Current prepared runtime diagnostics establish starting
readiness; they do not establish readiness after arbitrary registry/DLL
or Framework changes. Independent host-side acquisition can remain
available, without installing a second compatibility stack in the app.

## Intermediate cache boundary

Start with a single offline, quiescent, Wine-only installer checkpoint
before supporting general reuse. Its eventual seal needs the exact
parent archive/verified resulting state, operation plan, pinned source
closure, install/restart contract, observed image/config and loaders,
and result inventory and qualification receipt. Build in a writable
copy, never the immutable parent. Interrupted or failed candidates
cannot publish a reusable checkpoint; preserve their logs and keep the
last verified parent. Checkpoint cache reuse is deliberately unavailable
until these result and recovery checks exist. The ordered plan chain does
not change existing whole-foundation cache keys or receipt rules.
# Dependency locks and headless discovery

`cage dependency lock app.json --catalog catalog.json --catalog-sha256 SHA256
--runner-config-sha256 CONFIG --workspace inputs` compiles explicit
`{"type":"dependency","ref":"family@version/x86"}` markers at their declared
positions. Save stdout as `lock.json` and review its manifest, input hashes,
operation ranges, and parent-linked history. Build with `cage build lock.json
--dependency-lock-sha256 SHA256 --workspace inputs`. Both hashes refer to exact
file bytes. Pull the reviewed runner by digest before building; builds use the
local Podman store and check both image manifest and config IDs. No catalog
download or hidden dependency retrieval occurs during these commands.

A `cage.dependency-catalog/v1` document has a `dependencies` object keyed by
exact reference. A definition has `operations` and `verify` arrays, optional
`requires`, `replaces` and `conflicts` reference arrays, and optional `sources`
using the manifest source format. Versions are opaque pins. Use `x86`, `amd64`
or `neutral`; the architecture of EXE/MSI and installed DLL inputs must match
the pin. MSI inspection requires the local `msiinfo` tool. A replacement must
be explicit and cannot invalidate another active dependency's exact
prerequisite. `replaces` records an ordered transition; it does not uninstall
anything by itself. Locked builds are currently scoped to offline Wine/Staging
on exact amd64 Linux OCI carriers with explicit `win32` or `win64` prefixes.

Operations use ordinary Cage modules: EXE/MSI installation, ZIP/TAR extraction,
file placement, registry, DLL deployment and overrides, and file checks.
Installers use checksummed workspace files, a bounded timeout, zero POSIX exit
status and `settleWine: true`. Each dependency requires post-operation file hash
evidence. These checks do not certify framework activation, a Windows reboot,
or the absence of side effects. Ordinary recipes retain explicit Winetricks
support.

Pinned CAB extraction uses `extract` with `members`, a chain of up to four
literal `{path, sha256}` selectors, a cumulative `maxBytes` budget, and a new
`C:/` output file. DLL placement also requires `peArchitecture`; the selected
bytes are checked before placement. Catalog `font` operations compile to
ordered file placement and Windows font registration.

`windows-service` takes a pinned PE32/AMD64 helper built from
`core/third_party/windows_service.c`. It supports `msi-install`/`msi-remove`
by ProductCode, `com-register`/`com-unregister` by DLL hash, and `exe` with
an optional per-EXE `windowsVersion` restored before completion. MSI
operations record the native API status and product state before and after.
The EXE path records the DWORD returned by `GetExitCodeProcess`. The default
`restart: forbid` rejects restart requests; `receipt-only` permits an
observed `3010` and waits for Wine quiescence. `wine-reboot` additionally
requires a `restartProof: {path, sha256}` for a previously absent C: marker.
It waits for the owned server, runs bounded `wineboot --restart`, waits
again and requires the newly generated proof in order to continue. A failed
restart leaves the build non-runnable and recovery starts from a new prefix.
Neither mode accepts `1641` or claims to reboot the underlying host.
A replacement of an MSI dependency
must remove the exact active product before a new install. Prerequisite
file checks run again at the point of use; definitions can also declare
prefix `preflight` hash or absence checks. A dependency construction receipt
binds successful operation evidence to the lock after the bundle passes.

For cleared native desktop inputs, compile with `cage dependency lock
--target flatpak` or `--target appimage`, omitting the OCI config hash, and
build using the same target. Each lock binds the existing desktop target and
its exact Flatpak commits. The refs must already be installed; the build uses
the native sandbox and the existing export adapters. This path admits
files, registry, checks, EXE/MSI servicing, and explicit DLL operations on the
pinned x86-64 Wine desktop. It does not admit CAB/Linux-output or Chocolatey
mutations of prepared foundations.

Inputs must have an explicit policy and SHA-256. Only locked input bytes enter
the build workspace. For a bring-your-own policy, `--dependency-authorization`
accepts a local `cage.dependency-use-authorization/v1` document with
`lockSha256`, `operation: install-and-run-on-linux-wine`, and an independent
`reviewReference`. This documents the operator's authorization; it is not a
signature or a grant to transfer or redistribute the result.

`cage analyze app.exe` (or a directory) reads bounded PE import and delay-import
tables, CLR hints and adjacent runtime configuration without executing the
target. It reports container-only observations for MSI/archives. Optionally
pass `--runner-inventory FILE --runner-inventory-sha256 SHA256` with an exact
`cage.analysis-runtime-inventory/v1` inventory. Its `identity` includes `image`
and `configSha256`; `libraries` maps architecture to DLL basename and each DLL
to `from` (`wine`, `foundation`, or `prior-operation`) and `sha256`. The caller
supplies these observations; a hash pins the inventory bytes but does not
attest that its contents are accurate. Import presence is evidence of a
reference, not a missing dependency. Runtime configuration declarations
distinguish framework-dependent and included-framework deployments without
assuming that included bytes are usable. CLR metadata is a hint for testing
Wine Mono or native Framework. Reports cannot edit a recipe or confer a
verified construction receipt.

`cage analyze --catalog FILE --catalog-sha256 SHA256 TARGET` may propose
exact-architecture entries whose reviewed definitions declare the relevant
DLL in `provides`. If a runner inventory declares `exportsComplete: true`
and provides its `exports` list, the report distinguishes missing imported
exports from a missing or ambiguous provider. To accept proposals, pass the
saved report using `--proposal FILE --proposal-sha256 SHA256`, explicitly
repeat `--accept NAME@VERSION/ARCH`, and supply a zero-based `--before-module`
when invoking `cage dependency lock`. A reviewed proposal for a different
runner or catalog is refused. No recipe file is edited.

To generate a usable initial local catalog and recipe from cleared sources,
run `python scripts/test-ordered-dependencies.py --prepare NEW_DIRECTORY`.
Use the recorded Stable config from the qualification below when locking the
sample. `cage dependency import-bottles` is a local translator for simple
EXE/MSI stages and DLL overrides. Its hash-pinned
`cage.bottles-import-review/v1` input binds `manifestSha256`, exact `ref`,
`installerBindings` by zero-based step index (`source`, structured `args`,
and `timeout`), and independent `verify` checks. It does not fetch URLs or
use legacy checksums as SHA-256. It rejects dependencies, conflicts,
architecture modifiers, unrecognized actions, and implicit removal,
Windows-version and installer servicing behavior.

## Qualification status

The installed CLI built and verified a locked fixture on Stable manifest
`768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f` and config
`ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48`.
The input lock was `a41c10d435514c48c4b20b84f50c257c11c50cb91d873b55cceda638927ae72b`.
PE32 initial and replacement, AMD64, and interleaved application outputs passed
independent hash checks, and the headless task exited zero. The hosted parity
fixture rebuilds clean PE32/AMD64 executables from Cage source; it checks
interleaving with predecessor reads and retains only compact evidence.
The extended local installed-wheel run used the same carrier and a generated
MSI, PE32/AMD64 nested cabinets and DLLs, scoped Win7 EXE, and DejaVu font.
Lock `8c1e817c4f6376d11c630c2a5b59c8a952eee9ec2797e98ff76863fabdaa9c3a`
passed verification and headless launch. The MSI product moved from
unknown (`-1`) to installed (`5`) and back to unknown (`-1`) on removal.
Both COM registration calls returned zero with independent marker checks.
The EXE reported `3010`; a second launch independently observed the prior
Windows version. The font file hash and persisted registry value passed.
See [protected qualification](protected-dependency-qualification.md) for
the separate production dependency gates.

| Family | Evidence required before admitting a representative dependency |
| --- | --- |
| Wine Mono | Exact approved producer/runner, managed probes in each admitted architecture, and an exported consumer for any new binding. Existing receipts stay scoped to their original seals. |
| Framework 2.0–3.5, 4.0, 4.8 | Pin original installers and prerequisites, approve protected use, test clean install and each admitted transition with independently executed managed probes. Confirm native activation separately from registry and file evidence. |
| Modern .NET and Desktop | Clear exact runtime packages; test a framework-dependent console and Desktop workload and a separate self-contained case. Record architecture, framework, host resolution and actual launch. |
| VC++ 2010, 2012, 2013, 2015–2022 | Clear each exact payload, then load representative dependent binaries for both supported architectures and capture the loaded provider. Qualify in-family servicing separately. |
| DirectX, MSXML, COM, DLL and fonts | Clear exact component inputs; test representative DLL loading, activation and removal, rendering/font enumeration and pre/post-servicing behavior. A registry write alone is insufficient. |

Keep restricted Windows and exact private Mono inputs, prefixes and private
application archives in a protected route with owner-approved transfer/use.
Hosted Ubuntu lanes are for cleared workloads.

## Soda and Eagle

The exact retained `443ac519…` and current `0a0145f4…` Soda runner layers point
to Soda 11.0-10 and contain neither `bin/eagle` nor `share/eagle/providers.json`.
The current Experimental carrier `f63db8e8…` points to Soda
11.0-39-experimental and contains both. The inspected runner layers and their
later layers were verified by compressed blob digest. The Experimental
provider manifest SHA-256 is
`b8304a1fa71671399630326d8a31b3c885333ae21287c26989959a4eb08ae09d`;
it declares both architectures for WinRT, DirectWrite, COM and waits, and the
inspected provider DLL hashes match its pins. Both debug helper files and
their architecture were observed. The upstream archive also passed `eagle
capabilities` and bounded `eagle analyze` on an exact PE fixture. Trace
probes then ran those upstream archive bytes on the pinned Stable Linux
substrate with network disabled, using a fresh Wine prefix. This qualifies
the following observations for that combination; it is not a whole-carrier
Experimental qualification:

| Profile | PE32 | AMD64 |
| --- | --- | --- |
| COM | Five events, including `CoGetClassObject` → `0x80040111` | Same |
| Wait | Five events, including `WaitBegin`, `WaitEnd` and `MutexRelease` | Same |
| WinRT | `winrt.activation` → `0x80040154` for a nonexistent class | Same |
| DirectWrite | `dwrite.alpha_texture` → `0x8007007a` for the undersized buffer | Same |

All observed probe tasks exited zero. The first WinRT and DirectWrite probes
only initialized WinRT and created the factory; they produced zero events.
The upstream `eagle/tests/provider.c` probe exercised the actual instrumented
paths in the second pass. The upstream archive SHA-256 is
`2183f6b5789c3c19b8aa6d843b7fdcf427261ac2973f1a012c9eb9502162b120`.
See [rights review](licensing/bottles-eagle-rights.md).

`cage eagle --image IMAGE --config-sha256 CONFIG --eagle-sha256 LAUNCHER
--providers-sha256 PROVIDERS` checks a local rootless Podman carrier, including
the pinned Wine provider bytes. Add `--target FILE --target-sha256 SHA256
--profile PROFILE` to execute one diagnostic in a disposable, networkless
prefix. The report distinguishes provider events from a command that
completed without any. Cage's static analyzer remains independent of this
optional path. The adapter has not yet been qualified on the complete
Experimental carrier; the provider observations above use its upstream runner
payload on the separately pinned Stable substrate.

## Standalone PowerShell

Use `{"type":"dependency","ref":"powershell@7.6.5/amd64"}` before the
first consumer in an offline win64 recipe. Select a reviewed Wine image by
digest. No Chocolatey, Mono, Framework, SDK or execution-time download is
required. The AMD64 engine includes its own runtime. Both Synchro entry
points require a WoW64-capable runner. No sandbox permission is inferred.

```sh
python -m builder.powershell work --inputs /path/to/verified-originals --offline
cage dependency lock app.json --catalog work/catalog.json --catalog-sha256 "$catalog_sha" \
  --runner-config-sha256 "$image_config_sha" --workspace work/dependencies >lock.json
cage build lock.json --dependency-lock-sha256 "$lock_sha" --workspace work/dependencies \
  --dependency-authorization approval.json
```

Use a fresh staging directory. Omitting both input options allows the producer
to fetch the [pinned originals](../foundations/synchro.py) via the existing
sibling vendor cache. Review the printed catalog hash and the resulting
lock independently before authorizing the exact lock. The default restricted
source policy requires the existing local use approval. Native locks require
separate clearance of **every** input before explicitly selecting
`--policy redistributable`. No distribution approval is implied here.

The lock expands into an empty-directory ZIP extraction, two checked file
copies, machine environment registration of `PWSH_PATH`, and three executable
hash checks. Point scripts needing profile suppression at
`C:/Program Files/PowerShell/7/pwsh.exe` directly. Synchro strips
`-NoProfile` and joins trailing `-File` arguments. Pass script arguments directly to pwsh. The prepared Mono and native Framework paths share wrapper
placement while retaining their own ZIP and MSI policies respectively.
The shared Flatpak portable consumer does not accept arbitrary dependency
locks. [Management qualification](windows-management.md) describes the
separate isolated Windows API experiment.
