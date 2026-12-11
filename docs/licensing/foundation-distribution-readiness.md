# Foundation provenance and distribution decisions

The maintainer approved the [GPL-3.0-only beta direction](cage-gpl-migration.md).
The beta transition draft preserves prior MIT grants and remains under the
publication hold. See [COPYING](../../COPYING) and the
[separate notices](../../THIRD_PARTY_ACKNOWLEDGEMENTS.md).
A runtime or application qualification does not grant distribution rights.

## Component review

| Component | Identified source and terms | Outstanding binary or provenance review |
| --- | --- | --- |
| Cage | Existing MIT declaration; reviewed first-party implementation and retained third-party notices | Confirm authority per contribution before relicensing. Keep prior MIT grants and copyright notices. Review wheel package data separately. |
| Historical CFW | Existing repository, donor sources, exact vendor bindings and [historical receipts](cfw-released-prefixes.tsv) | Repository ownership does not establish rights over each contributor or contained vendor binary. Keep inherited third-party code out of a relicensing commit without a grant. |
| Chocolatey | Official 2.7.4 distribution and pinned reviewed source adapted to the external host; Apache-2.0 project license and [LICENSE/NOTICE](mono-source-notices/) | Keep applicable modification notices, review bundled helpers and actual installed NuGet dependencies individually. An upstream archive checksum is not redistribution approval. |
| Scoop shim | MIT launcher at `12e61a77fc9d869c536c29b6699b7bc6641c47b5` plus separately noticed files; Cage adapter | Retain MIT and Unlicense texts with applicable files and the exact build source. The open shim does not reuse proprietary ShimGen authorization. |
| Wine and Mono | Carrier-specific Wine sources and patches; Wine LGPL obligations, Wine Mono component terms; Mono 10.4.1 standalone or exact carrier addon | Audit each runtime and package inventory, embedded DLLs, patches, component notices and corresponding source. Their terms do not inherit Cage's. |
| PowerShell / .NET | PowerShell ZIP 7.6.5 and bundled .NET notices; separate build-only .NET SDK and `net48` references | Review acquired binary and reference pack terms; preserve component acknowledgements. Build-time use is not permission to redistribute an offline mirror. |
| Synchro | v4.2.0 source `c4859ad13a822e13e4b95fd204780833518e464d`; GPLv2 text in the recovered source | No verified “or later” grant in the reviewed release materials. Keep wrapper source, lock and build closure available as required and review GPL compatibility for the actual distribution arrangement. |
| NuGet dependencies | Locked package data; AlphaFS 2.2.6 MIT and Rhino.Licensing 1.4.1 package acknowledgements retained | Determine each package's original grant, copy notices, review transitive DLLs and XDT separately. |
| Flatpak and AppImage | Pinned Freedesktop platform and SDK, Wine base and native dependency closure, appimagetool/launcher pins | Review included runtime libraries, exact package inventories and tools separately; a build-only SDK and a runtime copy have different distribution effects. |
| 7-Zip, jq, CMake/Ninja, Notepad++ | Reviewed upstream sources and separately pinned Chocolatey installs. 7-Zip includes LGPL and unRAR terms. CMake's BSD-style umbrella has component notices; jq, Ninja and Notepad++ have separate grants. | Installer scripts can fetch other binaries; verify actual embedded and script-acquired payload notices, corresponding source where applicable, and downstream redistribution scope. |

### XDT

The locked `Microsoft.Web.Xdt` 3.0.0 nupkg declares acceptance terms;
its original EULA link does not resolve to the applicable binary terms.
Keep the package pin and the binary distribution restriction. The isolated
Apache-2.0 `dotnet/xdt` source build at
`d4d088b6a9c793525b1a27a119cb66ba4587bb39` produced an unsigned `0.0.0.0`
assembly (`5d2f0f7d15d0c91c5f5af7b755260c8fdd390d23418f267ec4f0bfae716ca694`).
Chocolatey currently references `Microsoft.Web.XmlTransform` version
`3.0.0.34420`, token `b03f5f7f11d50a3a`. A separately compiled `net48`
caller referencing the source-built DLL passed `Match`, `SetAttributes`,
`Remove`, and `Insert` operations under the pinned SDK's managed runtime.
The same probe compiled against the locked vendor DLL passed with that DLL
and failed with `FileNotFoundException` when only the source-built DLL was
present in the SDK runtime. The pinned native Wine 11.0/Wine Mono 10.4.1
clone passed both reference controls and also loaded the unsigned DLL in the
vendor-referenced caller. The probe reported the loaded assembly identity
in each case. Earlier OCI Wine attempts crashed or timed out and did not
establish an OCI compatibility result. The different binding behavior
during substitution rules out a runtime-independent compatibility claim.
The unchanged Chocolatey CLI also installed private `.install.xdt` fixture
packages and wrote the expected XML using each DLL in the disposable
native Wine Mono clone. Those tests cover exact known XML operations on
one runtime; the source-built DLL remains a separate dependency. A
replacement must use a distinct package and authentic assembly identity,
rebuild Chocolatey against it, and rerun affected foundation qualification
with a new lock.
Compilation by itself establishes neither behavioral equivalence nor terms
for the original binary. No replacement is approved by this review.

The next isolated research build packaged upstream XDT as
`Cage.Source.Xdt` `3.0.0-source.d4d088b`. The deterministic build uses
the pinned .NET 10.0.403 SDK, the two locked offline `net48` reference
packages, the upstream Apache-2.0 notice, unsigned output and a source
path map. Package SHA-256:
`85f4ddeb2d0b9afe923c3850f47a899f4fe677d05640b5692d7f55a3277595c8`;
assembly SHA-256:
`1b7f3668874d2dbbea34b42b6544a45ab0a8f26db748ce0fe88952c8507ca189`.
The authentic assembly is `Microsoft.Web.XmlTransform`, version
`0.0.0.0`, with no public key token. See `scripts/build-source-xdt.py`.

`scripts/probe-chocolatey-source-xdt.py` rebuilt the reviewed external-host
Chocolatey research source tree against that assembly in the pinned
SDK. The generated research restore record is keyed
`cf2ed9fbd54cdad7829c8c5ab863a6edaa741a367cb1a265e972af776992aceb`.
PE metadata independently confirmed that `chocolatey.dll` references
the unsigned `0.0.0.0` assembly. In an isolated native Wine Mono clone,
the rebuilt CLI transformed two matching XML elements, removed and
inserted elements as expected, preserved the XML on an invalid
transformation, and left a missing target absent.

The first research variant was blocked by `Chocolatey.NuGet.PackageManagement`
3.5.0 (the nupkg records source revision
`d08e5cc246b384fd424e99371168d7cf4534723e`). Its dependency metadata
still requests the vendor XDT package at restore, and its compiled DLL
still references `3.0.0.34420` with token `b03f5f7f11d50a3a`. The
research variant suppresses vendor compile/runtime assets, but cannot
remove that compiled reference or claim a vendor-free restore.
The source-chain follow-up below replaces the intermediary for research.
The historical vendor-dependent foundations and distribution restrictions
remain in force.

### Offline source-chain rebuild

The separate [source-chain lock](../../scripts/source-xdt-chain-lock.json)
records 20 package archives by SHA-256 and NuGet content hash, 16 resolved
project lock identities, the pinned SDK, the filtered Chocolatey and Scoop
source archives, and the NuGet.Client revision and all three submodule
archives. `scripts/rebuild-source-xdt-chain.py` stages only those inputs.
It regenerates the project locks offline, compares all identities, then
restores again in locked mode. The feed contains neither `Microsoft.Web.Xdt`
nor the published Chocolatey NuGet packages.

The rebuild uses the actual Chocolatey `NuGet.PackageManagement` project
and its 12 sibling projects, retargeted together to `net48`. It retains the
upstream Framework API baselines at that target and uses an explicit
source-XDT package reference. Chocolatey uses a project reference to this
graph and explicitly references the Framework compression, HTTP and
security assemblies it consumes. The research assemblies are unsigned;
no publisher key is imitated. The build retains the external PowerShell
patch, the exact open shim and its Scoop notice. The private replay
successfully compiled the full chain in the pinned network-disabled SDK.
PE inspection found exactly one unsigned XDT assembly at `0.0.0.0`.
Both `chocolatey.dll` and `Chocolatey.NuGet.PackageManagement.dll`
reference that identity. The replacement intermediary's SHA-256 is
`02e2bb84b7a8e5735c778dc6c3ace969036f2947c5d45b3c2a95ab2ad4e53bc4`.

In a pinned native Wine Mono sandbox, real `.install.xdt` packages
matched the authorized vendor-dependent control: both matching
elements changed, the requested element was removed and another was
inserted, invalid and malformed transforms left the XML intact, and a
missing target stayed absent. Chocolatey passed exit code zero to the
caller in all four cases for both variants. The loader log confirms the
new CLI requested and loaded the source `0.0.0.0` assembly from its
private Chocolatey directory. Neither exit behavior nor that sandbox
comparison qualifies a complete new foundation or managed consumer.
The rebuilt CLI also refused enabling the in-process PowerShell host,
used the pinned external PowerShell 7.6.5 process for a package install,
ran the exact verified public jq AMD64 payload through a newly generated
open shim, and removed both the shim and package sentinel on uninstall.

```sh
# Run outside the checkout with installed Cage and a private, prepared rootless graph.
"$CAGE_VENV/bin/python" "$SOURCE/scripts/rebuild-source-xdt-chain.py" \
  "$LOCKED_INPUTS" "$REVIEWED_OPEN_SHIM" "$PRIVATE_OUTPUT/new-source-xdt-build"
```

Hash the produced assemblies and inspect references with
`scripts/inspect-source-xdt-closure.cs` as `Program.cs` in a `net10.0`
console project using the pinned SDK. Restore the inspector with an empty
local feed and use the installed SDK reference packs. Keep the
source/archive attestations, upstream licenses and notices, restored
project locks and CLI binary hashes. The new offline research lock does
not alter any historical foundation definition. The build emits an exact,
local-only Stable OCI construction candidate linked to the reproduced
CLI output and the reviewed Stable definition. It can be reviewed
independently of the existing compatibility bindings; a candidate record
is not an installed foundation. Do not apply its result
to an OCI or native construction without an explicit separately keyed
producer profile and actual workload, lifecycle and cache evidence.

XDT source licensing and binary provenance, removal of a vendor package
from a particular closure, and satisfaction of redistribution obligations
are separate determinations. The new lock does not clear notices or
unrelated third-party inputs for redistribution. Cage remains MIT and
the prepared-binary publication holds remain in force.

## Output eligibility

| Output | Local use | Public distribution decision |
| --- | --- | --- |
| Cage source | Supported | Existing MIT grants for cleared code; retain third-party notices. GPL transition requires approval. |
| Cage wheel | Supported for private qualification | Review exact wheel members and their grants before authorizing distribution; no new CI publication. |
| Plain OCI Wine carriers | Supported per exact identity | Existing independent eligible plain publication path; retain notices and corresponding source obligations for included components. |
| Vendor caches and wheelhouse | Private, according to input terms | No public mirror clearance; review binary rights per package. |
| Prepared Mono foundation | Supported for the qualified exact OCI targets | Held: requires complete component grants, notices, corresponding source and explicit owner authorization. |
| OCI application export | Qualified locally only for its tested exact inputs | Held: inherits the foundation and carrier obligations plus app and installer terms. |
| Flatpak and AppImage exports | Ordinary desktop proof paths retained; native Mono follow-up unqualified | Held: additionally requires exact desktop runtime/library closure review and applicable app terms. |
| Historical native CFW foundation | Existing authorized use under its exact scope | Held for new redistribution. Neither local validation nor open shim rights authorize native Framework or proprietary ShimGen. |

## CFW migration and retirement

`deefbc6b784f4b29912ddc543eb86ba25be8faca` is a historical proposal.
Its public standalone checkout/build removal is already satisfied by #33;
do not replay its obsolete Staging-dispatch assumptions. The current
reference classes are:

- Release pin `core/chocolatey/assets/cfw-runtime-v1.0.7-wine-11.0.json`,
  `install.runtimeArtifact`, `runtime/providers.py`, seeding and receipt
  validation: preserve for historical exact bindings.
- Chocolatey lifecycle and public-package proof workflows: existing
  consumers of the released CFW runtime; preserve until their recipe and
  workload replacements are independently qualified and approved.
- `foundations/cfw/`, its gated worker and native tests: retain authorized
  native Framework, CLR servicing, and override capabilities. Mono is not
  evidence for these paths. Shared cache, verification and owned-container
  routines are Cage implementation used by both producers.
- `runtime/release_cfw.py`, legacy candidate scripts and published manifests:
  historical validation and evidence. Public candidate CI no longer
  executes the standalone native producer. New Mono constructions are local
  and do not require remote prepared-prefix discovery.

For each authorized consumer, record the exact old manifest/config,
foundation and bundle seal, recipe and state layout. Back up documents and
state separately, and freeze the original install. On a disposable clone,
use application-native export where necessary, construct the reviewed Mono
foundation separately, reinstall exact approved packages into new state,
and verify actual application behavior, restart and document integrity.
Do not import arbitrary registry hives or native Framework state. Obtain
consumer opt-in before any deployment cutover. Rollback selects the original
bundle **and its exact runtime**, and restores the old untouched state or
verified backup, then verifies identity and runs the original functional check.
The existing open-shim rollback rehearsal is evidence for the procedure,
not for importing native Framework state or migrating a live consumer.

Retirement needs independently qualified replacements for supported
consumers; explicit disposition of native-only functions, including
standalone interactive tooling and overrides; verified backups and rollback;
preserved historical bindings and release metadata; rights-holder consent
where applicable; and repository owner approval. No archive, release
withdrawal, publication, or migration is authorized by this document.

Before GPL approval, produce a file-by-file rights ledger; confirm author or
rights-holder grants, identify separately licensed code and approved clean-room
implementations, and retain their notices. The proposed change would install
the verbatim GPL v3 text at the root, declare `GPL-3.0-or-later` in package
metadata and README, and apply that SPDX identifier only to cleared
Cage-owned files. Keep all independent component terms, source offers and any
corresponding-source requirements in the artifact-specific release review.
