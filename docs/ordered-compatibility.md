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
