# Local Cage foundations: migration and qualification

Cage now has a local candidate producer in `foundations/cfw/`. It reuses the
existing `cfw.compatibility-contract/v4`, `cfw.prepared-runtime-manifest/v2`
and `cfw.runtime-build/v3` consumer boundary. It does not fetch or run the
old CFW installer, import a foreign Git tree, or publish the generated prefix.
The candidate implementation has not completed a native Windows workload
qualification. Historical producer/consumer results are not evidence that
the new installer path works.

## Installed use

An eligible Wine Stable 11.0 Chocolatey recipe with no explicit
`runtimeArtifact` selects the reviewed source-XDT construction. `cage plan` and `cage build
--dry-run` report the construction without contacting registries or executing
Windows commands. `cage foundations` lists the installed definitions;
`--include-experimental` also lists Soda Experimental. Exact out-of-catalog runners use the existing
`runtime.channel`, `runtime.version`, and `runtime.image` fields. A reviewed
Staging catalog definition can supply the immutable image when no digest was
specified. Eligible Wine Stable 11.0 Chocolatey recipes select the reviewed
source-XDT Mono construction by default; see the
[beta selection rules](cfw-archival-readiness.md#beta-foundation-selection).
Explicit historical pins remain valid, and `--local-foundation` selects the
separate authorized native Framework candidate.

On a cold build, the local Framework input requires an authorization record:

```json
{
  "schemaVersion": "cage.cfw-local-authorization/v1",
  "constructionSha256": "<SHA-256 from cage plan>",
  "operation": "install-and-run-on-linux-wine",
  "reviewReference": "<written authorization covering these inputs and this use>"
}
```

This records a decision made outside Cage; the JSON is not a license grant.
Put the authorized original Framework installer in `--foundation-inputs`
and pass the reviewed record with `--foundation-authorization`. Cage verifies
the hashes of all supplied originals. Other locked dependencies can come
from the listed vendor URLs; `--foundation-offline` requires local originals
on a cold build and a preloaded exact carrier. The authorization record
stays on the host and is not part of any application bundle.

Construction runs in a disposable rootless Podman container, with no
network and a private X11 display. Framework and PowerShell run their vendor
installers. The standalone modern .NET runtime follows the documented ZIP
deployment layout; it does not stand in for Framework servicing. Synchro
is a separate executable dependency, and Chocolatey runs its vendor `.nupkg`
bootstrap. Producer checks require real PE32/AMD64 execution, native Framework
and independent CoreCLR receipts, PowerShell and both wrappers returning
the exact expected marker and exit status, and an offline Chocolatey package
lifecycle. The consumer still checks the Chocolatey interface independently.

The cache defaults to `$XDG_CACHE_HOME/cage/foundations` (or
`~/.cache/cage/foundations`). The content key binds the observed runner files,
image/config, contract, source and dependency lock. The archive digest is
separate. A locked pending directory allows recovery after process interruption;
only passing records and a complete archive become visible at the cache key.
Corrupt entries fail rather than silently changing identity. Application
builds mount one entry read-only, verify it again and extract a separate
writable prefix. Existing artifacts retain their exact profile and manifest
and can run without the producer cache. Cache entries are deliberately retained;
this change does not add automated eviction or an unreferenced-entry claim.

## Provenance and migration ledger

Reviewed baselines: Cage main `fe8dab300f64b3b1dcaf7889b64c90d068312f1f`,
[Cage #30](https://github.com/Pelagians/Cage/pull/30) `43317fe`, CFW main
`4e06aa865420b4fb814fe9246c3796bddd212b23`,
[CFW #13](https://github.com/noahgiroux/CFW/pull/13) `9f2e91f`, and original
Chocolatey-for-Wine `9e722a12b5181519fb24df96c5a00fce72db20a4`. The upstream
release formerly used as an input, `v0.5c.765`, points to
`aa843df9ad99b7e7d637f20a17a948062b89ad14`. Neither project's CFW repository
has an identified repository-wide licensing grant. The active CFW checkout
was used; no `~/CFW` checkout was present.

| Component | Classification | Disposition |
| --- | --- | --- |
| Cage manifest, builder, artifact verifier and smoke package | Existing Cage implementation; existing notices apply | Reused. The application builder owns recipe, installation, execution and export. |
| `mainv1.c`, `linker.ld`, upstream `EXTRAS` | Original upstream/mixed; some files contain individual license notices | Excluded. No interactive installer, inherited registry dump, opaque DLL bundle or embedded installer bytes are needed by the local interface. |
| `installer.c`, `choc_install.ps1`, `winetricks.ps1` | Modified upstream. UI/bootstrap helpers, download helpers, Wine quirks and compatibility verbs share upstream ancestry. | Excluded wholesale. Selecting individual hunks or translating functions would not establish independent authorship. |
| `compat/native-common.h`, `container-finalizer.c`, profile fragments and Windows finalizer | Mixed or unresolved at the function level. `native-common.h` explicitly describes extraction from the prior installer. Profile/registry helpers are not presumed standalone. | No source migrated. Required behavior is specified below; uncertain Wine servicing and adapter behavior stays deferred pending separate review. |
| `compat/runner_identity.py`, `run-with-x11.sh`, `runtime_evidence.py`, diagnostics and test scaffolding | First-added developer work in `73e1e4d`, `c3bb146`, `c7a9fb6`, `18106c5` and related commits; authorship history is not a license grant. | No source migrated. The exact SHA-256 facts and interface expectations are taken from qualification records. Local observation and orchestration are new Cage code. |
| `compat/build-runtime.sh`, `qualify-cage-candidate.sh`, build tests | Developer orchestration around upstream installation and profile code | No source migrated. Candidate vendor setup, cache, contracts and probes were authored against documented interfaces. Retained historical scripts stay in CFW. |
| CFW #13 and Cage #30 | Publication, discovery and exact carrier research | Retained as evidence. Local construction replaces the remote prefix index as the default for new candidate builds. Carrier transport remains an independent Cage problem. |
| Upstream vendor dependencies | Separately licensed or proprietary packages | Fetch originals only with verified hashes and applicable authorization. No payload is included in `foundations/cfw/`. |

The new Windows candidate uses public installer documentation
([.NET Framework](https://learn.microsoft.com/en-us/dotnet/framework/deployment/deployment-guide-for-developers),
[PowerShell](https://learn.microsoft.com/en-us/powershell/scripting/install/install-powershell-on-windows),
[Chocolatey](https://docs.chocolatey.org/en-us/choco/setup/), and
[Synchro](https://codeberg.org/Synchro/powershell-wrapper-for-wine)).
It is not a verified clean-room replacement for the unresolved upstream Wine
workarounds. Maintainers exposed to those sources may specify expected
behavior (inputs, exit statuses, registry observations, runtime files and
negative controls) from the historical tests. A separate implementer with no
access to the upstream implementation should author any replacements that
need those workarounds. Reviewers should retain the dated specification,
implementer provenance statement, source comparisons and independent test
results before approving those replacements. Attribution alone is not clearance.

## Historical proof and artifact audit

- CFW's original five-target producer evidence:
  [46584461367](https://github.com/noahgiroux/CFW/actions/runs/46584461367).
  Legacy Wine 11.0 post-merge: [46591643073](https://github.com/noahgiroux/CFW/actions/runs/46591643073).
- Original Cage adoption: [three discovered runners](https://github.com/Pelagians/Cage/actions/runs/46625643730)
  and [Staging](https://github.com/Pelagians/Cage/actions/runs/46638598856).
  [Exact artifact identities](https://github.com/Pelagians/Cage/pull/29#issuecomment-7311548728).
- [Trusted plain Cage carriers](https://github.com/Pelagians/Cage/actions/runs/46632990995)
  use different carrier digests. Staging and Wine 11.0 exact targets are
  public; the three original branch carrier archives were recovered and
  verified privately. Do not substitute the plain `qualified-*` digests.
- The [scheduled `main` run](https://github.com/Pelagians/Cage/actions/runs/46778864035)
  discovered the same Wine Development 11.23 and Soda 11.0-10 sources and
  rebuilt them because Cage #29 changed their qualification keys. Both passed
  clean-store acquisition and moved their `qualified-*` aliases. Experimental
  was skipped. This is scheduled requalification of changed Cage inputs;
  it does not establish unattended qualification of a newly released runner.
- [CFW releases](https://github.com/noahgiroux/CFW/releases) `cfw-runtime-v1.0.1`
  through `v1.0.7` publish prepared Wine 11.0 archives and are potentially
  affected; review the exact prefix contents and terms before new distribution.
  The [historical release inventory](licensing/cfw-released-prefixes.tsv)
  records the source, lock and archive identities declared in their manifests.
  Six `v0.5c.755-noah.*` installer archives also merit source/license audit.
  Retained upstream candidate, CFW build, and Cage Chocolatey bundle CI
  archives must be reviewed with the same care. No historical artifact was
  deleted. This branch removes Cage's upload/cache steps that included full
  prefixes while retaining JSON and synthetic evidence. The companion
  [CFW publication-hold PR](https://github.com/noahgiroux/CFW/pull/14) stops new
  legacy binary uploads once merged, preserving the historical records.

The pinned Framework 4.8 installer license (`1033/eula.rtf`, installer SHA-256
`95889d6de3f2070c07790ad6cf2000d33d9a1bdfc6a381725ab82ab1c314fd53`)
requires a valid Windows license for use of the supplement and restricts
redistribution for a non-Windows platform. Separate permission for this
Linux/Wine use has not been verified. Local acquisition does not waive
those terms.

## Release and retirement gates

Public CI emits source-only construction records independently of plain
runner eligibility. The known five runner targets are an initial exact list,
not an automatic grant for upcoming runners. Reusable acceptance requires
local use clearance, original carrier availability and native installed-package
qualification on each target, including consumer restart and warm adoption.
`tests/smoke-local-cfw.sh` exercises those gates from installed Cage in a
new rootless store. It takes the family, directory of authorized originals,
exact construction authorization and a new short work directory. It records
the sealed archive size, allocated cache, bundle and OCI store sizes, vendor-input
download bytes, cold and warm timing, public 7-Zip package identity and receipt,
restart, application-state isolation and cleanup results.
Do not send its working directory or application outputs to public artifact storage.

The construction index records the recovered Wine Development, Soda and Soda
Experimental carrier archive hashes. For a private proof with one of those
carriers, set `CAGE_CFW_CARRIER_DIR` to a directory containing the verified
`<family>.oci.tar` from the historical Cage candidate output. The harness
checks the archive hash and platform/config identity using installed Cage
before loading it, then checks the exact manifest in the empty proof store.
The archive transport does not change the construction key.

The `Qualify Cage-owned CFW foundations` workflow can run the same harness
on a protected, dedicated rootless Podman worker. Restrict the
`cage-cfw-authorized` runner group to this workflow on Cage `main`, and
configure an environment limited to
`main`, before setting `CAGE_CFW_PRIVATE_WORKERS=true`. Set the worker-local
input and authorization directories via `CAGE_CFW_AUTHORIZED_INPUTS_PATH` and
`CAGE_CFW_AUTHORIZATION_RECORDS_PATH`. The authorization filename is the
construction SHA-256 plus `.json`. The job emits only the passing synthetic
receipt and measurements. Its deduplication key includes both the
construction key and the Cage consumer, workflow and harness source trees.
Set `CAGE_CFW_CARRIER_ARCHIVES_PATH` to the private carrier directory if
those exact carriers are unavailable in the registry. The worker needs
space in its temporary filesystem for the carrier and both application builds.
The worker remains disabled without those administrative prerequisites.

The public cross-repository native producer jobs were removed by
[Cage #33](https://github.com/Pelagians/Cage/pull/33). This does not
authorize native use, change the Wine 11.0 default, or retire historical
compatibility paths. Default changes require separate approval.
After verified migration, the CFW repository can say:

> Compatibility foundation development has moved to Pelagians/Cage. This
> repository retains historical source, releases and qualification references
> for existing Cage bindings. Open new foundation work in Cage.

Do not post that notice as current status before the migration gates pass.
