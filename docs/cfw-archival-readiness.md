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

No Cage application-build checkout of the external CFW tree is required
for the independent producer. Exact historical runtime artifact retrieval
and the public CFW lanes are still active dependencies. Verify downstream
users outside this repository with maintainers; code search cannot prove
that there are none.

The v1.0.7 release metadata still lists all three pinned assets. Its
manifest digest matches Cage's `75d2e244…` pin; the metadata reports
prefix SHA-256 `af3b92812b918dff8a3dfa1c0134b1a8b73cb5fa04bd60cf62b5f0affd89577a`
and 962,050,186 bytes. Releases v1.0.1 through v1.0.6 also remain listed.
These are availability observations from the release API, not a current
redownload or an authorization to mirror the archives.

## Ordinary CI and future recipe defaults

Follow the [private worker runbook](mono-worker-runbook.md). First pass
the protected manual Stable qualification; then dispatch with
`replay_ordinary_chocolatey=true`. The installed comparison harness,
`scripts/qualify-ordinary-mono.py`, writes producer, lifecycle,
bundle, public-package and launch receipts to private storage. Compare
each public assertion to a corresponding observed result. Keep any
unmatched public assertion (including untested package identities and
native-specific proofs) active. A cutover should modify the existing
verification lanes and impact map rather than duplicate them.

Keep every existing serialized `cage.app/v0`/`v1` recipe's behavior.
A safer first default is to change a new-recipe template to emit an
explicit reviewed Mono construction request; serialized recipes then
carry the choice. If an implicit default is needed, require a new
versioned recipe contract and record the resolved image/config and
foundation at seal time. Native Framework stays explicit and authorized;
bare Wine and custom ordered construction remain selectable. Existing
bundles and writable state retain their recorded binding. A migration
creates a separately verified generation or new instance, preserving the
last known good release and its exact rollback data. There is no change
to defaults or consumers in this preparation.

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
