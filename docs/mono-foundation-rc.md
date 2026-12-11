# Wine Mono foundation: release-candidate evidence

**Local qualification: PASS on five exact runner identities.** This is an
opt-in RC for [Cage #32](https://github.com/Pelagians/Cage/pull/32).
Hosted foundation qualification is unrun. Distribution of prepared
foundations and exported app bundles remains uncleared; production promotion
is not authorized.

## Why this was built

Cage365 research exposed general Cage problems: a prepared Wine prefix is
not portable across arbitrary runner digests; host and application exit
status can diverge; and neither a completed install nor a package URL
identifies the bytes that actually ran. The old standalone CFW producer
combines native Framework, legacy PowerShell, installer-specific behavior
and Windows overrides with publication of prepared prefixes. Those
requirements and unclear redistribution rights made it the wrong foundation
for this opt-in path. The shared versioned prepared-runtime contract stays.

The local producer uses `net48` targeting references at build time, builtin
Wine Mono at runtime, PowerShell 7.6.5 ZIP via the separately executed Synchro
4.2.0 wrappers, and the optional external-host-only Chocolatey 2.7.4 source
build. Its MIT Scoop-based native launchers embed the shim configuration.
The new path does not use native Microsoft Framework, the legacy Windows
PowerShell host or proprietary ShimGen. The historical and explicitly
authorized paths remain separate.

## Exact local matrix

The qualified code tree is `2497d5d5ca6394859f47a1577cd532fca7575753`.
The integration retains the publication and native-execution holds merged
in [Cage #33](https://github.com/Pelagians/Cage/pull/33). Desktop proofs keep
their generated packages job-local on every event. Public runner
qualification does not invoke the standalone CFW producer.
These are Linux/amd64 split-Unix carriers with a win64 prefix and
PE32/AMD64 execution. Config and manifest columns contain full SHA-256
digests, without the `sha256:` prefix.

| Runner | Wine Mono | OCI manifest SHA-256 | OCI config SHA-256 | Construction SHA-256 |
| --- | --- | --- | --- | --- |
| Wine 11.0 | 10.4.1 standalone MSI | `5515773f552f8f5a1f5d897c0f4caa9c4a1add745818eb26133d7c52c61dee18` | `1faefc01c14ad08e30a3e5b2a1a3db68df96ee78bd226b09646ab71cca63651e` | `80beee88830531d721c1aab798345dafde6cefeafb4fa5a587fda5333eadc7d4` |
| Wine Development 11.23 | 11.3.0 carrier add-on | `a6dbacb9e9833b0bcce702696536bf7cb9786022fe913c1f3be52c0b999c5882` | `6bf22ab8ad6d2130dd8f939f516860e15d02b52a40a624796529ae9275b18b55` | `77a5b9bde47a5920cd695c19e9e127a547f0df9350691c2e35832eec0000788d` |
| Wine Staging 11.10 | 10.4.1 standalone MSI | `26440bf05a15dfbbf4898bbf522d7daf6a51e103e9e8c05bd34df9206792256d` | `d975d3c3e78286a21932671a30c4846ec99761fb478785981d80ca5a06739e83` | `1734744f74783c8f30ad8cb3a7d73f8f6743e648ee85a093ba1a3a1dd1088a9f` |
| Soda 11.0-10 | 10.4.1 standalone MSI | `cec15a850f8e3242d3418f6a2c7c8af8a9efaa3cbe554fab59e6e1ccf87243c5` | `2b56c2f9a94fbfcccb80f05d72c1c9dc2eab9494f573cb33c42fe671be37d6a5` | `88946f0f2c9e6033c0f0ad55a5a9b7237ff529e8d786564088c61f1f9e10a0f9` |
| Soda Experimental 11.0-39 (explicit opt-in) | 10.4.1 standalone MSI | `4faca737bac7b46c22ef309a6b2b4934597c5f7475c40921abede0ae3e3edff2` | `da82eae934042115ec3e44da5c5fd6bb16e76b3dba55d986982b6bb56ca83094` | `b2ee6ee7079bfa914100fddb1fae7d87ea757cea8da8783ec8e41753ac66ad22` |

The image repository is `ghcr.io/pelagians/cage-wine`, except Staging
(`ghcr.io/pelagians/cage-wine-staging`). Only Staging matched its currently
promoted plain amd64 carrier by both manifest and config in the registry
comparison. The other four promoted manifests need independent Mono
foundation qualification. A plain carrier can remain eligible under its
existing independent qualification criteria.

All rows use dependency lock
`67ea06f997db8358158260375e053c9e7555af45dd860f7c6fc35f36f070aa70`.
The standalone Mono MSI SHA-256 is
`071f4b2887e1c97a11d791ff3d65be9429eed6dec4c2708888bfd546ba358e23`;
Development's carrier Mono payload SHA-256 is
`df2dfc1665c2511882e7cabd56eafd0c0a3d94e5a7e86f969277f6c189d418d3`.
See [`runners.json`](../foundations/cfw/runners.json) for exact loader and
runner bindings, [`inputs.json`](../foundations/mono/inputs.json) and
[`open-inputs.json`](../foundations/mono/open-inputs.json) for the complete
input locks, [`nuget-lock.json`](../foundations/mono/nuget-lock.json) for
restore closure, and [`workloads.json`](../foundations/mono/workloads.json)
for the exact 7-Zip 26.6.0, extension 1.3.3, and jq 1.8.1 SHA-512 pins.

## What passed

- The installed RC wheel built and sealed all five cold foundations from
  verified local vendor inputs, reused them offline, and verified PE32 and
  AMD64 managed execution. An earlier installed predecessor wheel proved
  cold vendor acquisition (287,776,304 bytes); the final runs used supplied
  verified inputs and transferred zero bytes for construction.
- Each lane built 7-Zip and jq, and two independent launches of each returned
  the expected output: 20 verified runs total. Warm reuse, application and
  state isolation, clone uninstalls, public jq 1.7.1 → 1.8.1 and shim cleanup
  passed. On Wine 11.0, CMake 4.2.0 MSI / Ninja 1.13.1 and the Notepad++ 8.8.7
  graphical workload passed, as did jq OCI export, empty-state startup and
  restart, and a disposable open-shim 7-Zip rollback rehearsal.
- Valid unchanged-input maintenance skipped rebuilding. Missing or altered
  app, lifecycle and producer receipts and mismatched inputs rejected reuse.
  The private workflow's shell step was replayed locally: deleting an app
  receipt from a copy caused both apps and lifecycle checks to rerun, with a
  new passing proof selected in 582.36 s. The previous proof and damaged copy
  were preserved. This was not a hosted run.
- Live controls rejected a wrong requested hash, changed nupkg bytes, a
  nuspec ID mismatch even when bytes matched the pinned hash, and an omitted
  dependency before starting an application container. The normal validator
  remains in charge of dependency ranges and package checks against the
  read-only verified feed. A package archive and its embedded payloads are
  distinct from installer-script downloads, such as jq's independently
  checksummed executable. This does not authenticate arbitrary external
  payloads or prohibit scripts from making network requests.
- Full local source regression: **831 tests and 282 subtests passed, no
  skips**, including the separate native namespace and AppImage ELF fixture
  component tests. Those tests do not qualify the desktop Mono foundation.

Earlier Soda PE32 runs failed with exit 137 on disk and tmpfs, including a
trace that captured the correct managed marker. The available OOM data did
not establish the source of the kill. The earlier Experimental second jq
launch lacked a receipt despite engine exit zero; a rerun from the same
sealed bundle produced it. Both final-key lanes passed without recurrence.
Neither result establishes a root cause for the historical failures.
The predecessor keys, retries, exact carriers, staged proofs and output
digests remain indexed privately.

## Review and reproduction

Use a private rootless Podman store with the exact preloaded carriers and
SDK. Three recovered branch carriers may require maintainer-provided access;
never substitute `qualified-*` tags. Obtain locked vendor inputs from their
origins or from an authorized verified local copy.

```sh
# Run from the checkout; keep the wheel, cache and proofs private.
repo="$PWD"
lab="$(mktemp -d)"
python3 -m venv "$lab/venv"
"$lab/venv/bin/pip" wheel --no-deps --wheel-dir "$lab/wheel" "$repo"
"$lab/venv/bin/pip" install "$lab"/wheel/cage-*.whl
export PATH="$lab/venv/bin:$PATH"
cd "$lab"
cage foundations --mono-foundation --include-experimental > constructions.json
# For a cold run, set VENDOR to the directory of verified locked originals.
# See mono-chocolatey.md for preparing the source and filtered helper inputs.
bash "$repo/foundations/mono/qualify-apps.sh" wine "$lab/wine" "$lab/cache" "$VENDOR"
bash "$repo/tests/qualify-mono-lifecycle.sh" "$lab/wine"
bash "$repo/tests/qualify-mono-lifecycle.sh" "$lab/wine" check
```

The harness defaults to offline foundation construction and uses the public
HTTPS package feed for app verification. Installer or lifecycle downloads
are separate. Start with one lane at a time on a dedicated worker; see
[the build and worker instructions](mono-chocolatey.md). Experimental needs
`CAGE_INCLUDE_EXPERIMENTAL=true` as well as its exact definition. Preserve
each producer, application and lifecycle result under its original key.

Review the opt-in/default and historical authorization selectors, archive
and receipt validation, external-host patch and upstream notices, package
source substitution, and the workflow upload allowlists. Changes to
construction inputs or receipt contracts require targeted requalification.

## Distribution and transition

| Scope | Review disposition |
| --- | --- |
| Cage source | The earlier RC was reviewed under Cage's historical MIT declaration. The source review includes the separate [Chocolatey and Scoop notices](licensing/mono-source-notices/README.md), source patches, input facts and synthetic fixtures. No original CFW installer source or proprietary assets were imported by this RC. |
| Cage wheel | Local test artifact only. Review the packaged sources and their notices separately before distributing the wheel. |
| Acquired inputs | Per-input acquisition and use, pinned by hashes. A vendor download does not authorize mirroring it. |
| Wine carrier images | Separate per digest, including the OS/fork components, notices and applicable corresponding-source terms. |
| Prepared foundation | Uncleared. Review the packaged XDT 3.0.0 binary terms, vendor notices, and the applicable source and distribution obligations for Wine/Mono and Synchro, among others. |
| Exported applications | Uncleared. Include package scripts, installed vendor payloads and any separate downloads in the review. |

The later [Cage beta transition](licensing/cage-gpl-migration.md) uses
GPL-3.0-only and preserves the earlier MIT grants. XDT's archived
Apache-2.0 source was compiled separately. Its version and signing identity
do not match the binary referenced by Chocolatey. The experiment is not a
replacement in the qualified lock.

The open profile replaces the local foundation producer/package path for
the exact Mono fixtures. It does not replace native Framework, legacy
PowerShell, registry and DLL overrides, Winetricks, interactive CFW
installer capabilities, or the historical pins. Retain all native and
explicit `runtimeArtifact` bindings and their authorization requirements.
Before any consumer cutover, record the old carrier, bundle seal and state
backup. Export application data with its supported interface, import it into
a separately built and verified bundle, and test both. Roll back to the
original bundle, exact digest and backup state; never rewrite sealed prefixes.
The 7-Zip fixture rollback used disposable state, not production user data.
Native migration requires consumer approval and applicable authorization.

Flatpak and AppImage still reject this OCI-bound foundation and retain
their own native Wine target and seal. Hosted qualification, clearance
for the intended distribution, and per-consumer migration approvals remain
gates. **Mono remains opt-in; there is no production promotion or CFW
retirement in this PR.**

The remote prefix delivery proposals [Cage #30](https://github.com/Pelagians/Cage/pull/30)
and [CFW #13](https://github.com/noahgiroux/CFW/pull/13) are superseded for
new Mono adoption and remain historical records. [CFW #14](https://github.com/noahgiroux/CFW/pull/14)
is the separate legacy publication hold. The earlier standalone cutover
proposal (`deefbc6b784f4b29912ddc543eb86ba25be8faca`) remains historical;
Cage #33 independently removed native producer calls from public CI.
The upstream drafts for the external
PowerShell host, shim provider, Synchro argument handling, Wine Mono and
Wineconsole remain in the privately retained research record.
