# CFW consolidation and archival gates

Baseline: Cage `29a4175dd1f8d65acc8c9f0540d1599ee91e4a34`; standalone
[CFW `20ca3d2`](https://github.com/noahgiroux/CFW/tree/20ca3d27e4ac7f0bb033492acd49ee3127ec0c3c).
This is a disposition of active consumers and capabilities. The
[provenance ledger](cfw-consolidation.md) and
[distribution inventory](licensing/foundation-distribution-readiness.md)
retain the source and rights detail.

| Class | Source / consumer | Disposition |
| --- | --- | --- |
| A: independent | `foundations/mono`, `foundations/cfw`, `core/modules/chocolatey.py`, `core/chocolatey/assets`, `builder/chocolatey_inputs.py` | Cage builds Mono independently and implements an authorized local native candidate. It owns the package interface, acquisition/verification, host selection, Synchro integration, open shim, exact cache and application builds. Local native execution needs its own qualifying inputs and receipts. |
| B: historical | `core/chocolatey/assets/cfw-runtime-v1.0.7-wine-11.0.json`, `runtime/release_cfw.py`, `docs/licensing/cfw-released-prefixes.tsv`, retained bundles and manifests | Preserve the original prefix, manifest, proof and carrier binding. The v1.0.7 consumer resolves three CFW release assets. Do not silently substitute a plain Wine image or mirror restricted bytes to keep a URL alive. |
| C: active migration | `.github/workflows/chocolatey-smoke.yml`, `.github/workflows/chocolatey-public-package-proof.yml`, the 7-Zip and Notepad++ recipe consumers | Keep the public exact CFW control. Use the existing private Stable comparison before opening a cutover PR. The private pinned Notepad++ `.install` is a separate identity from the public floating metapackage. |
| D: native-only | CFW `compat/build-runtime.sh`, `compat/container-finalizer.c`, `compat/profiles`, `compat/diagnostics`, Framework repair/servicing and runtime overrides; Cage `tests/smoke-local-cfw.sh` and `local-cfw-qualification.yml` | Preserve authorized native Framework provision, both PE architectures, independent CoreCLR, native servicing and adapter/registry needs. Repeat on exact current inputs before replacing a consumer. Keep the native test lane after any ordinary Mono migration. |
| D: interactive and CLI | CFW `installer.c`, `mainv1.c`, `choc_install.ps1`, `winetricks.ps1`, interactive console/ConEmu, Windows PATH/registry setup, manual package/tool execution | Cage covers inspect/build/run, ordered headless installation and verified prepared state. Inventory any users of the interactive install/repair/uninstall path; replace needed behavior independently or document it as legacy-only. There is no promise that Cage replaces the interactive installer UI. |
| E: retirement candidate | CFW `.github/workflows/{build-container-runtime,layer-contract,release,runner-diagnostics,upstream-watch}.yml`, `.github/scripts/check-upstream-drift.sh`, `compat/package-runtime.sh`, release packaging and discovery | Stop active maintenance only after consumers and CI are cut over, maintenance coverage is mapped, and historical assets are accounted for. Keep source/PR history, exact proofs, existing release records and approved transport. |
| F: provenance | CFW inherited scripts, `compat/native-common.h`, `EXTRAS` patches/binaries, vendor Framework, Chocolatey dependencies and retired ShimGen inputs | Fork ownership does not grant redistribution or relicensing. Keep file-level notices/authorizations and inherited history. Do not import opaque bundles, mix old/new outputs, or lift publication holds automatically. |

No Cage application build or ordinary carrier-promotion job checks out the
external CFW tree. `foundations/mono` and `foundations/cfw` own construction;
the shared Chocolatey modules own the prefix interface, feature policy,
install evidence and executable shim lifecycle. Source-built Chocolatey/XDT,
Scoop shims and pinned external PowerShell/Synchro are producer inputs, not
services provided by standalone CFW. Registry and DLL operations remain in
Cage's ordered subsystem; they cannot mutate an admitted prepared foundation.

No ordinary Cage construction or maintenance job requires a **new** CFW
release. The active external dependency is the existing legacy detached release triple.
Explicit legacy Wine 11.0 Chocolatey bindings, the public lifecycle and
package workflows, and historical verification still use it. `runtime/release_cfw.py`
and `container/runtimes/candidate/qualify-cfw.sh` retain compatibility with
historical producer evidence; they are not gates on current carrier promotion.
Verify downstream users outside Cage before archival.

The v1.0.7 release metadata still lists all three pinned assets. Its
manifest digest matches Cage's `75d2e244…` pin; the metadata reports
prefix SHA-256 `af3b92812b918dff8a3dfa1c0134b1a8b73cb5fa04bd60cf62b5f0affd89577a`
and 962,050,186 bytes. Releases v1.0.1 through v1.0.6 also remain listed.
These are availability observations from the release API, not a current
redownload or an authorization to mirror the archives.

## Ordinary CI and beta recipe defaults

Follow the [private worker runbook](mono-worker-runbook.md). First pass
the protected manual Stable qualification; then dispatch with
`replay_ordinary_chocolatey=true`. The installed comparison harness,
`scripts/qualify-ordinary-mono.py`, writes producer, lifecycle,
bundle, public-package and launch receipts to private storage. Compare
each public assertion to a corresponding observed result. Keep any
unmatched public assertion (including untested package identities and
native-specific proofs) active. A cutover should modify the existing
verification lanes and impact map rather than duplicate them.

### Beta foundation selection

| Starting configuration | How to select it |
| --- | --- |
| Bare Wine | Use a normal recipe without Chocolatey or managed-runtime installation. No prepared prefix or mandatory PowerShell is added. |
| Wine Mono | A standalone application can install a reviewed, pinned Wine Mono input through Cage's ordered installer operations without Chocolatey. For apps that need Chocolatey, the beta default selects the open local producer on qualified Stable OCI and native targets. `runtime.foundation: mono-chocolatey` can select it explicitly; an explicit OCI request requires an exact reviewed image or digest. |
| Native Framework | Use an authorized ordered installer sequence for the application. `--local-foundation` remains the separate explicit native candidate for Chocolatey and still needs the exact Framework authorization. Neither path substitutes Mono. |
| Custom ordered | Compile a format-specific lock and use its SHA-256 with `cage build`. Preserve explicit order, inputs, architecture and servicing proofs. A lock cannot adopt or modify a prepared foundation. |

New Wine Stable 11.0 Chocolatey builds without a custom runner or an
explicit historical binding default to the exact promoted carrier
`768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f`.
Managed Wine 11.0 Flatpak and AppImage Chocolatey builds select their
qualified native construction and still require verified offline inputs.
The public historical verification jobs continue to select their legacy
carrier explicitly. Explicit `runtimeArtifact` bindings retain their
original meaning, and a failed Mono construction does not fall back to a
historical prefix.

The protected replay checks the declared recipe against the reviewed
construction key before it consumes any private inputs. Recompute the OCI
plans with `cage foundations --mono-foundation --exact-image IMAGE` for each
approved carrier and native plans with `cage build --dry-run --target FORMAT`
using the native offline/verified options. A fresh build and matching
producer, cold/warm consumer and restart receipts are required for each new
key. Published native v2 definitions from #39 and #43 remain verifiable by
their exact historical digests; they cannot seed a new construction.

Qualify the exact promoted Stable OCI carrier selected by the beta default
and the native desktop targets included in that transition. Other
available carriers remain explicit opt-ins; they require their own receipts
before a later promotion, independently of the Stable cutover.
Unavailable historical carrier recovery is separate. Historical bindings
retain their exact digests and fail closed when the original bytes are
unavailable.

The maintained open Mono producer uses the
[pinned source-XDT closure](licensing/source-xdt-qualification.md) on OCI
and native builds. The source lock, assembly hashes and transform probe
are part of the new construction. Prior source-XDT research does not
qualify the current exported apps or runners.
For restricted inputs, approve the exact acquisition, execution, transfer
and retention scope in the
[protected checklist](protected-dependency-qualification.md#owner-authorization-checklist).
Redistribution is a separate decision.

### Migration and rollback

1. Keep the existing bundle, release, state and receipts. Copy the recipe
   into a new workspace and give the candidate a distinct application ID
   (desktop) or bundle/state path (OCI).
2. For an approved Chocolatey recipe, add `runtime.foundation: mono-chocolatey`
   and remove the legacy artifact pin **only from the candidate**. For OCI,
   set the exact reviewed `runtime.image`; for desktop use the native target.
   Pin the package versions and hashes. Plan and verify the new construction
   key before building; changed source keys require a fresh producer receipt.
3. Verify the candidate bundle and exercise install, launch, restart,
   data access and isolation. Use app-level export/import for data if
   supported. Do not copy a Wine prefix into a different foundation.
4. For OCI, rehearse stopping the candidate and relaunching the retained
   verified bundle with its original state. For the native replacement,
   qualify a same-construction update and exact rollback per format. The
   predecessor and candidate must use the same foundation seal, and rollback
   must restore the original writable generation and its settings and
   documents while retaining the candidate's separate state.

The retained historical desktop packages are verification and refusal
controls. On admitted Ubuntu, the historical AppImage and resealed Flatpak
run 7-Zip and jq, but their existing launchers disable the Wine component
needed by their bundled PowerShell. The first historical Flatpak export also
has a serialized seed mode mismatch. Keep all three exact packages and
their existing verification contracts. Repairing those workloads is not a
cutover requirement, and a cross-foundation in-place transition is unsupported.

### Draft archival README (for owner review)

> Chocolatey-for-Wine is retained for historical releases and verification.
> Future integration work belongs in [Cage](https://github.com/Pelagians/Cage).
> Existing Cage bundles retain their original runtime and prefix bindings.
> Use Cage's migration procedure to build and verify a separate replacement
> before switching workloads. Historical artifacts retain their original
> licenses, notices, and redistribution constraints.

Do not apply this notice or archive CFW until the approved replacements,
their rollback evidence, the historical limitations, external consumers
and owner sign-off are accounted for.

## Archival checklist

- [ ] Identify outside consumers, interactive users and maintenance owners;
  provide supported migration instructions and exact rollback receipts.
- [ ] Independently reproduce public workload assertions on the protected
  worker and approve the existing-lane cutover.
- [ ] Qualify or explicitly disposition Framework servicing, native host,
  wrapper, registry/override and interactive capabilities.
- [ ] Audit availability of the originally pinned release triples and carriers,
  including owner-only restoration where public transport is not authorized.
- [ ] Preserve source history, PR and release records, checksums, notices,
  retained failures, and license/authorization decisions.
- [ ] Confirm no active development or provisioning dependency needs the
  standalone repository to remain writable and assign ongoing maintainers.
- [ ] Obtain explicit owner approval for archival. Do not delete or alter
  releases, rewrite history, repin historical artifacts or lift rights holds.
