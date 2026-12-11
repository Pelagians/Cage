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
retain Microsoft Framework. Historical `runtimeArtifact` and implicit
legacy bindings keep their original semantics. A recipe without a
prepared foundation can explicitly construct its own prefix through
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
support. CAB/nested extraction, scoped Windows-version restoration, COM
registration and dedicated uninstall operations are not lock features yet.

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

## Qualification status

The installed CLI built and verified a locked fixture on Stable manifest
`768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f` and config
`ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48`.
The input lock was `a41c10d435514c48c4b20b84f50c257c11c50cb91d873b55cceda638927ae72b`.
PE32 initial and replacement, AMD64, and interleaved application outputs passed
independent hash checks, and the headless task exited zero. The hosted parity
fixture rebuilds clean PE32/AMD64 executables from Cage source; it checks
interleaving with predecessor reads and retains only compact evidence.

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
