# Mono production qualification snapshot

Historical readiness assessment. See [beta readiness](beta-readiness.md)
for current selection and release gates.

Baseline: Cage `23231de` includes #37 and the #38 distribution-readiness record, native
x86_64 Wayland integration and the #36 ARM desktop follow-through. CFW
`20ca3d27e4ac7f0bb033492acd49ee3127ec0c3c` retains the native construction
and publication holds. Neither plain carrier promotion nor historical
native CFW resolution depends on passing a Mono compatibility proof.

## Promoted carriers

This is a point-in-time Linux amd64 inventory. The OCI manifest column is
the runnable manifest, not a multi-platform tag's index. Digests omit the
common `sha256:` prefix. The three rolling releases have plain qualification
records tied to their exact manifest and configuration, plus independent
local Mono Chocolatey qualification. These receipts confer neither hosted
qualification nor eligibility to distribute prepared outputs.

| Runner and promoted alias | Upstream version or revision | Manifest | Configuration | Mono status |
| --- | --- | --- | --- | --- |
| Stable, `cage-wine:stable` | WineHQ `11.0.0.0~trixie-1` | `768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f` | `ad8f7516d97a393a7bbfe86289db3c2713d502f0be80f37362560b9c38d76e48` | Explicit exact candidate `3276881554b0b8ccc9036c731f990e0b5ebecdbc201ad887a5ee68da8c9a5fde`; local proof passed |
| Development, `cage-wine:qualified-development` | Wine `11.23`, `6a4bd25bb98dd0a840bef4a5ee8e8f4e07f3a987` | `d63eafe6a221a748b2ee77a272b39dfb46a61ac489683ec4a232ee4e6eacfa9a` | `4c95313cc0a970f1ca1b4c70f11eb5127edbaea6b957c5e80b82dc1374e8f71a` | Explicit exact candidate `2558e91168e96bb410ad8d23f9348ca69bf36c18dcd0161be7549a02886e66ca`; local proof passed |
| Staging, `cage-wine-staging:staging-latest` | WineHQ `11.10~trixie-1` | `26440bf05a15dfbbf4898bbf522d7daf6a51e103e9e8c05bd34df9206792256d` | `d975d3c3e78286a21932671a30c4846ec99761fb478785981d80ca5a06739e83` | Matches RC key `1734744f74783c8f30ad8cb3a7d73f8f6743e648ee85a093ba1a3a1dd1088a9f` |
| Soda, `cage-wine:qualified-soda` | Bottles `11.0-10`, `75ceacbc281484a46704131ed3c338fbd08d3d3c` | `342658ffc33dc9bb61f0b9e65912c6dce1b63903300c3e50f82c0306b3335541` | `d772a14ed089eeebeeb6d9d2a1b609bdd0488b98643ba81c08dcb8f4b9f38528` | Exact candidate `a8da429aec05e8a7bde248e3ef80478071bb0fb321aecf99d7c043696624a2da`; local proof passed |
| Experimental, `cage-wine:qualified-soda-experimental` | Bottles `11.0-39`, `dcb4e370d61aa17887903fcf61cad1a9859dd09d` | `f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f` | `449256499284be67fbf0c084fed0e8c5efb2049c093a089b35364abd2bd5c5d4` | Exact opt-in candidate `a3752053c6dc1cd0d55226382b8ac6ac02f28d6d67844d51426b0e69f0ea09c7`; local proof passed |

All five rows now have local producer, app and lifecycle evidence. Staging
reused independently reverified exact RC evidence; each other row passed
fresh workload qualification with installed Cage at its new key. The
Stable initial cold PE32 probe returned 137, and Soda's initial second
7-Zip run returned task 1, container 0, without a verified receipt. The
retries passed (Soda reused its verified sealed producer). Both failed
attempts remain evidence, and neither cause was established.

The four mismatches are more than an alias or tag-index change: their
configs differ. The promoted Stable Wine/Wineserver and both PE/Unix ntdll
pairs match the RC byte-for-byte. All five exact rootless carrier
observations match their corresponding old split-Unix loader inventories. Development
also contains the exact pinned 11.3.0 Mono MSI addon; its file SHA-256
matches the lock. Each different manifest/config pair has its own local
producer and workload proof.
Inspect the exact loaded image and observe loader/PE modules before creating a
new definition. A matching upstream tag or reference Mono profile is
insufficient. All five carry the `cage.selkies-wayland/v1` session label.
The historical RC uses standalone Wine Mono 10.4.1 on Stable, Staging, Soda
and Experimental; its Development carrier uses the pinned Wine Mono 11.3.0
addon. The new Soda and Experimental constructions also passed the locked
standalone-MSI provisioning profile.

Run `scripts/audit-promoted-mono.py` with installed Cage, `skopeo` and `gh`.
Pass `--include-experimental` deliberately. It matches the full immutable
image, config, version, family and session to an existing definition; it does
not adopt proofs or modify runner bindings. `cage foundations --mono-foundation
--exact-image IMAGE@sha256:DIGEST` shows one definition. The additional
promoted definitions are reachable only with an explicit digest/image and
`--mono-foundation`; the historical alias-based selection is unchanged.
New definitions must record the
observed Wine, Wineboot, Winepath, Wineserver, Wineconsole and PE/Unix loader
inventory, exact source, reviewed provisioning contract, and dependency
closure, then run the cold producer and application/lifecycle matrix. Keep
historical bindings addressable. Selection of a new plain digest must not
input a mutable alias into a sealed foundation or infer a native profile
from version alone.

## Worker and maintenance

The private GitHub job remains disabled. The repository currently reports
zero self-hosted runners, zero Actions variables, and zero environments.
The owner must authorize a dedicated x86_64 Linux worker, restrict runner
group `cage-mono-qualification` to this repository and the trusted workflow,
create protected environment `mono-authorized-qualification` for `main`, and
set `CAGE_MONO_QUALIFICATION_STATE` to a private canonical worker-owned
0700 path. Set `CAGE_MONO_QUALIFICATION_ENABLED=true` only after those
controls and the rights for the exact inputs have been approved. Native CFW
authorization and proprietary ShimGen authorization remain separate.

Prepare immutable carrier and SDK images in an owned rootless Podman graph,
the pinned private `vendor` inputs, and an offline `wheelhouse`. The producer
uses private executable container scratch; the app lanes also require adequate
disk-backed container scratch. Reproduce the qualified rootless ownership and
verify writable binds, exec and container shutdown under the worker's existing
security policy. Do not relax confinement or reuse a consumer's graph.
Package acquisition reaches only the approved publisher feeds and declared
installer sources; the authorized worker's egress must accommodate that.
The run keeps sealed cache and proof directories private, uses one capacity
slot, and retains unique attempts. Cleanup of an interrupted producer must
honor the exact workdir label and retain ambiguous state for review.

The admission check requires four available CPUs, 16 GiB available RAM, and
32/12/4 GiB free for qualification state, Podman graph and runner scratch,
respectively. Shared filesystems must meet the summed reservation. These are
admission floors, not performance guarantees. Verify actual capacity before
dispatch and keep persistent headroom for retained attempts.

| Maintenance case | Evidence |
| --- | --- |
| No prior proof; cold construction | Five prior local RC lanes completed with exact old inputs |
| Unchanged | Verified local no-op required producer, workload and lifecycle evidence |
| Missing or damaged | Missing producer receipt rebuilt and requalified in a disposable cache; changed app/producer receipts rejected |
| Changed identity or input | Controlled changed-key and lock checks reject old evidence; the four promoted mismatches passed independent local proofs at their own keys |
| Failure or interruption | Cache regressions retain prior state, refuse unsealed work, release a killed writer's lock and recover only its owned stage |
| Recovery | Retained RC maintenance rebuild produced independent workload and lifecycle receipts and preserved the prior attempt |

The 26 local admission, receipt and cache controls passed at the review
head. They exercised stale, missing and damaged evidence, an interrupted
writer, locked state, and recovery of an owned staging directory.
No unattended upstream Mono event or hosted maintenance execution has been
observed. Historic local timings were 324–334 seconds for the producer,
110–131 seconds for the first 7-Zip build and 105–132 seconds for the warm jq
build. Peak provisioning memory was 1.70–4.34 GB; preloaded inputs meant zero
producer downloads in that cohort. Sealed archives ranged from 427 to
883 MB. One retained OCI jq export took 151 seconds after its 137-second
application build; the export context occupied 2.11 GB. The Stable warm
jq build's cache verification took 2.9 seconds. The live missing-receipt reconstruction
and independent lifecycle replay took 582.36 seconds. These different
applications are two observations, not a controlled cold/warm speedup.

Before authorized dispatch, run `bash scripts/check-mono-worker.sh
STATE JOB_SCRATCH` as the dedicated account. Verify that an offline wheel
build and installed import work outside the checkout, that the exact SDK and
runner digests are present in the worker's private graph, and that only this
trusted workflow is allowed to target the group. Restrict the environment
to `main`, separate worker enrollment from environment approval, and retain
attempt logs, capacity records and the selected proof pointer privately.
Stage the expressly approved `vendor` and `wheelhouse` directories before
setting the enable variable. Scheduled maintenance checks the current
amd64 promoted manifest/config with `skopeo` and `gh`, then requires
exact equality with a reviewed definition and its installed construction
key. A moved alias or mismatched lock blocks maintenance until reviewed.
Prior proofs are retained and checked independently. Historical-index
maintenance is an explicit manual option, never a fallback. Experimental
still requires its explicit dispatch input.

The [private worker runbook](mono-worker-runbook.md) separates the first
authorized manual dispatch from automatic scheduling. It covers provisioning,
capacity, exact private inputs and recovery with the existing admission check.

The December 10 registry replay found that Development and Soda had
since been promoted to new exact manifest/config pairs:

| Family | Current manifest | Current config | Maintenance result |
| --- | --- | --- | --- |
| Development | `ac3b442dd8e73e1356448f9b3f80098cc9e1962aeb8e9ab27db719e1feed550a` | `d5e57710af2e53731525672edc1755414ea1429ac1cfc1af20c4d66505a62244` | Exact candidate `bfd6a5a80a2b31732d20f9fd67242a292e7058b4784386de02e583e9fd30363f`; local proof passed |
| Soda | `443ac5192d4911ff675d3fbcd3cde67b24fedc61d22cc1ace698b8fbc0072570` | `0a0208f9dafd071230c47cd82be66ac8fdc68916c397248994b2131331328715` | Exact candidate `a007aec0080c42b49060ea9132779555116cda6cbee088d9113c7eab10cf95b2`; local proof passed |

Stable, Staging and explicitly enabled Experimental still matched. The
first replay blocked both new digests. Subsequent read-only observation of
the exact rootless carriers established the same split-Unix loader
inventories (`b4ebc761d200c325e828ccc5decd0ebfd4f44374d9b2760560cb4b8b1433197a`
for Development, `ccf99a5193754ac36dff0349fe7af18e8e84acf33fa826ce6417381aed1772a4`
for Soda) and the same pinned Development Wine Mono 11.3.0 carrier addon.
Soda retains the standalone MSI contract. Installed-wheel selection now
matches both new candidates. The prior qualification remains scoped to
the digests in the original inventory above.

For the new Development key, a private installed-wheel cold producer
passed the PE32/AMD64 and foundation probes. Verified public 7-Zip and jq
passed two clean launches each and stayed isolated. Both clone uninstalls
passed. The initial jq upgrade clone hit its scratch filesystem's quota
before execution; a repeat of the lifecycle harness with adequately
separated scratch passed both uninstalls, jq upgrade, payload and shim
checks, and original seed checks. The installed-wheel receipt check and
exact unchanged-input no-op passed with the retained successful proof.
The new Soda key independently passed the same cold producer, application,
restart, isolation, clone-uninstall and jq-upgrade checks, with verified
existing receipts on its unchanged-input recheck.

The installed qualification job uses rootless Podman and
requires private X11 tools inside the exact carrier. A successful
admission probe shows capacity and access for the worker; its first
approved manual dispatch must still produce the full producer, app and
lifecycle receipts before enabling unattended maintenance.

### Rolling carrier lifecycle

1. Discovery records the upstream tag/source. Plain carrier qualification
   and promotion proceed independently of Mono.
2. The read-only audit compares the currently promoted immutable manifest
   and config against reviewed definitions. An unmatched carrier blocks only
   its Mono maintenance. Existing consumers stay on their exact binding.
3. Review a new exact definition after observing its loader/PE inventory,
   session and source revision. Reuse the provisioning contract only when
   the carrier still satisfies its platform, prefix, loader mode, PE32/AMD64
   and Mono payload method/version/hash assumptions. An addon change, ABI
   change, missing architecture, different session or changed inputs needs
   an explicit contract review.
4. Qualify only the affected key in a private cold build and both
   application/lifecycle lanes. A local pass makes it a locally qualified
   candidate. The separately protected installed-wheel run supplies hosted
   qualification; equal immutable inputs reuse verified receipts.
5. A production compatibility binding requires separate owner approval.
   Preserve old definitions, receipts and recovery generations as exact
   historical bindings. Neither a local pass nor a hosted pass repins a
   consumer, publishes a foundation or changes plain carrier publication.

## Ordinary Chocolatey CI transition

The existing `chocolatey-smoke.yml` and
`chocolatey-public-package-proof.yml` public jobs consume released CFW bindings and publish
evidence only. They remain active pending the private comparison.
`replay_ordinary_chocolatey` adds an opt-in replay on the protected
promoted Stable worker: the original two-module local smoke, verified
public package installation, package receipts, launch plans, and a 7-Zip
headless execution. The Notepad++ comparison pins `notepadplusplus.install`
and its helper rather than treating the floating `notepadplusplus`
metapackage as interchangeable. Its exact public inputs or a separately
pinned matching metapackage must be reviewed before replacing public jobs.

Native Framework-specific behavior and historical CFW exact-binding
validation remain distinct. A passing Mono replay does not replace
that coverage or authorize changing defaults, migrating installed
applications, or rebuilding native CFW in public CI.

## Native desktop boundary

The initial target is native x86_64 Wine 11.0: Wine base
`2b7feee9cd37329c1fecd0c45960b0634cd0e684a3f1fd895df8771612ed2865`,
Freedesktop platform `92659297ffdb4f9f14dd1562bd919b48160b0dc42c99653dcfc0688096af41df`
and SDK `b2da32d6f352e92514b58f9c57076dbd1a28b94d0d87c13d030f74fbba7aa9e1`.
This is a separate construction target. The desktop build validates its own
Wine runtime and refuses OCI `runtimeArtifact` substitution. The OCI producer expects
an OCI mount layout, Wine loader observation and `/work` provisioning scripts.
Its archive and session contract cannot be used to seed a desktop build.

A native producer should share the locked host-side Chocolatey source build,
PowerShell ZIP, Synchro, Scoop adapter, nuspec/SHA-512 dependency validation,
read-only feed staging and independent receipt formats. The native Wine
execution adapter must qualify exact loaders, Mono method, executable/library
closure, platform/SDK and prefix seal independently. Route verified package
acquisition through the host before execution and bind the read-only feed to
the builder, without opening the installed application's network. Package
scripts can still acquire separate installers; an nupkg hash does not freeze
that payload. Record the installer hashes where independently available.

The independent [native implementation review #39](https://github.com/Pelagians/Cage/pull/39)
records native producer, offline application, and local export evidence.
Managed consumer qualification remains outstanding. Require
7-Zip archive/restart and clone uninstall, jq shim/upgrade cleanup, CMake and
Ninja compilation and uninstall, and Notepad++ save/relaunch and close.
Keep X11/XWayland default and explicit native Wayland distinct. Flatpak must
retain its sandbox and AppImage its explicit host-access contract; neither
consumer may depend on Podman. Require fresh graphics, state isolation,
tamper, update and rollback proofs for both exported formats before
declaring native support. The existing ordinary desktop and ARM paths are
separate and unchanged.
