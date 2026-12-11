# Chocolatey-for-wine contribution proposal

The proposed fork would start at
[PietJankbal main `9e722a1`](https://github.com/PietJankbal/Chocolatey-for-wine/tree/9e722a12b5181519fb24df96c5a00fce72db20a4),
reviewed with latest GitHub release `v0.5a.769`. Its tree has no
repository-wide license file and GitHub reports no detected license.
`EXTRAS/wget2/COPYING` applies to its own material. A fork, patch or
release is subject to the actual grants and provenance of touched files,
including embedded binaries and vendor installers. Resolve any missing
grant with the relevant rights holders before redistribution. Creating
the fork, contacting maintainers and submitting patches are separate
owner decisions. Cage should consume reviewed upstream releases only if
needed; this contribution fork should never be a required Cage input.

After approval, start small topic branches from current upstream, record
the source commit, independently authored changes and per-file notices,
and submit each change separately after its tests pass. Do not carry
over the old CFW patch stack, installer DLL collection or Cage-specific
manifest, sandbox or state machinery.

| Upstream and relevant implementation | Proposed patch or research packet | Reproducer and boundary |
| --- | --- | --- |
| Chocolatey-for-wine `choc_install.ps1` already disables `powershellHost`, configures machine PATH, uses the wrapper executables and stages a PowerShell ZIP. `installer.c` owns native bootstrap/UI. | Isolate a deterministic external PowerShell ZIP provisioning step, with architecture and required-file checks. A separate Mono provisioning proposal would be an explicit profile; keep the existing native path. | Both Synchro PE variants invoke the same approved `pwsh`, forward arguments and return the observed exit status; installation proceeds from original pinned bytes with package scripts still functional. Existing shell choices and native installers are not copied into Cage. |
| Chocolatey `src/chocolatey/infrastructure.app/services/PowershellService.cs`, console host, project and resource manifests | An explicit external-host-only build/runtime contract; remove references to the legacy host from the external-only closure and fail clearly when in-process hosting is requested. Split feature policy from dependency removal. | Use the offline package lifecycle fixture (`foundations/mono/fixture.py`) plus the Wine Mono producer receipts. Check external install/uninstall, in-process refusal, loader log and assembly references. Keep normal upstream Windows hosting unchanged. |
| Chocolatey resource `helpers/functions/Install-BinFile.ps1` and automatic shim generation, and Scoop shim source/licenses | Propose a provider-neutral shim interface and behavior tests first. Submit a Scoop-specific change only if a problem belongs to that shim implementation. | Exact startup, quoted/Unicode arguments, working directory, native exit, upgrade/replacement and uninstall cleanup. Run automatic and explicit-helper cases in both architectures. Retain Scoop/Zig notices and do not contribute the legacy vendor Stub/ShimGen. |
| Wine Mono `dotnetfakedlls.inf`, `msi-tables`, `csc-wrapper.cs` and upstream `COPYING` | Minimal report for matching Framework reference assemblies needed by a managed compile; separate actual loader compatibility from reference assembly layout. | Start from exact Mono MSI, compile the tiny PE32/AMD64 test with the observed compiler and reference layout, then run on builtin `mscoree` with assembly/CLR receipts. Do not install unmatched facades or claim native Framework servicing from the result. |
| Wine `programs/wineconsole`, builtin `mscoree`, Wine server and process interfaces | Submit a minimal console/exit/argument reproduction only after proving a Wine bug without Chocolatey, wrappers or Cage. | Compare a synthetic Windows executable run through `wine` and `wineconsole`, preserving the raw Windows exit value separately from the libc/Unix exit byte. Compare loader identity and retain environment and regression range. |
| Synchro `powershell-wrapper-for-wine` pinned v4.2.0 wrappers | Review launcher argument forwarding, particularly the observed `-NoProfile` filtering, with upstream before changing compatibility behavior. | Invoke both wrappers and `pwsh.exe` directly with a controlled profile and distinguish all three results; independently verify quoting, return code and process path using the existing Mono probes. |
| Chocolatey/NuGet and [dotnet/xdt](https://github.com/dotnet/xdt) (Apache-2.0 at the pinned revision) | Propose an explicitly source-built XDT dependency option in a separate patch. Keep the intermediary and test minimal; do not copy Cage's carrier producer. | Use #41's locked graph, the independent PE inspection, and four real `.install.xdt` packages. Exercise preserved XML for invalid/malformed transforms and absent target. Use the real unsigned source identity in the proof; never present it as the signed Microsoft assembly. Offer an XDT patch only for a defect isolated to XDT itself. |

These are patch proposals and test contracts. Confirm the actual license
and contribution rules for each project and file before sharing a diff;
GitHub's `NOASSERTION` detection for Wine or Chocolatey is not a
substitute for the repository notices. Cage's license and private research
receipts do not authorize redistribution of third-party source trees,
binary closures, or prepared prefixes.

## Local patch staging

- **Chocolatey:** review `foundations/mono/ExternalPowerShellOnly.patch` and
  `Install-BinFile.open.ps1` separately. Strip Cage-specific packaging from
  any upstream submission. Review the XDT source lock and build recipe
  independently of the external host and shim changes.
- **Wine Mono and Wine:** use `foundations/mono/MonoReceipt.cs` for the
  PE32/AMD64 runtime control. Isolate a Mono reference or Wine console defect
  before proposing a fix; retain the negative and bare-Wine controls.
- **Scoop and Synchro:** separate generator contract behavior from upstream
  launcher adaptations. Use the existing shim probes and the direct
  `pwsh`/wrapper comparison for arguments, working directory and native exit.
- **Fresh Chocolatey-for-Wine fork:** stage only after rights review of the
  pinned upstream tree and owner approval. No inherited patch stack,
  opaque binaries or Cage production dependency belongs in the fork.
