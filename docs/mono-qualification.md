# Local x86_64 desktop Mono qualification

`cage build --target flatpak` and `--target appimage` can opt into the
native Wine Mono/Scoop/Chocolatey foundation. The two formats have separate
construction identities. The native builder uses the pinned Flatpak Wine
11.0 base, SDK and platform for Wine and the dependency-locked SDK image
only to compile the managed Chocolatey tools. Desktop launch uses the
format's native Wine runtime and existing state manager.

## Inputs and build

Use a private Flatpak store populated with the exact commits in
`runtime/desktop-wine-11.0.json`, the pinned build SDK preloaded in
rootless Podman, and a disposable X11 display. The desktop app retains the
recipe's normal X11 default or explicit native Wayland selection; the
offline producer's private build display is X11.

Declare one Chocolatey module without an OCI foundation profile and
an exact version and SHA-512 for every dependency in the package closure.
Place those original packages in the supplied feed directory under
`<lowercase-id>.<version>.nupkg`. Packages requiring extra downloads cannot
install in the offline sandbox unless their installer payload is provided by
the package itself. A separately authored local nupkg has its own identity
and checksum.

```sh
cage build app.cage.yaml --target flatpak \
  --mono-foundation --foundation-offline --verified-chocolatey-inputs \
  --foundation-inputs "$private_vendor_inputs" \
  --chocolatey-feed-dir "$private_feed" \
  --flatpak-store "$private_flatpak_store"
```

Use `--target appimage` when building for the AppImage exporter. Both
builders verify the native Wine load path and binaries, execute the common
Wine Mono producer probes, and bind the seed and offline feed to the
application build receipt. The application builder mounts the seed and
feed read-only and executes the ordered Chocolatey consumer operations
offline. The exporter refuses a receipt for the other format. Managed v1
apps retain their format-specific capability enforcement and explicit
state transitions. Local proofs do not grant publication or authorize
migration of a consumer prefix.

## V2 trust and private cache

Use `--foundation-cache-dir "$private_cache"` to keep an expanded sealed
foundation between applications. The directory must be owned by the
builder and mode `0700`. Each exact key has an adjacent lock. A failed or
interrupted stage is retained under a distinct name before retry; a
damaged sealed entry is refused. The cache has no public archive or
restore path.

The verifier reconstructs the approved definition from the pinned
Flatpak commits, expected loader records, managed SDK, full component
and restore locks, implementation hashes, open shim contract, format,
and graphics profile. AppImage also binds the tools lock. Actual producer
observations are compared independently. Cache reads and application
staging rehash the full foundation seed; bundle verification checks the
producer receipt, feed, build script, installed package evidence and
installed application seed. These checks provide integrity under a
trusted local builder, not an external signature or publication approval.

The V1 exports below retain their original identities and can be inspected
with the previously installed Cage wheel. The tightened V2 verifier
does not promote V1 receipts or reuse their seeds as V2 cache entries.
The managed state, permissions and rollback boundaries are unchanged.

The V2 Flatpak cache constructed and sealed in 243.15 s and 4.97 s
respectively. A separate application rebuilt from it with 4.14 s cache
verification (137.23 s total). Its expanded seed held 948,488,932
logical bytes across 6,219 inventory entries; there is no native cache
archive. Tests on a disposable copy refused a missing seal, damaged
producer proof, changed seed and cross-format or cross-graphics use,
then reverified the original cache.

The V2 X11 Flatpak key is
`27495b34001195ac25a594e3a389e8389ceea5650192008b4cd692347050cda5`.
The separate X11 AppImage key is
`415278e913d7fe6fc158bd39bd9cc15e3c016c49386eb2bb3445a9cf889cc12e`.
After a killed lock holder left an incomplete stage, and an initial
retry hit the scratch quota, two concurrent AppImage requests produced
one construction (244.71 s, 5.04 s seal) and one verified cache hit
(4.20 s after the lock wait). The incomplete stage and original
quota failure remain recorded. The valid Flatpak seed survived both.

## Public package installer payloads

The original public `jq` 1.8.1 nupkg passed a separate offline probe
with both publisher EXEs obtained over bounded HTTPS and checked
against the package's SHA-256 values. Chocolatey's existing
`ChocolateyUrlOverride` and `ChocolateyUrl64bitOverride` resolved to
the read-only local copies. The unchanged package performed its own
checksum checks, installed the expected AMD64 EXE, and its shim
processed JSON. This does not change the local fixture's identity.

The overrides are process-wide, so the builder does not expose them
as generic recipe or environment options. Integration requires
verified package-scoped staging and one-operation overrides; packages
that do not use the supported Chocolatey helper still need an embedded
offline payload or a different package.

## V2 application, export and state evidence

Both X11 V2 applications passed private offline builds and repeated
7-Zip, jq, CMake/Ninja and Notepad++ workloads in the pinned Wine sandbox.
The V2 AppImage warm build verified its seed in 4.23 s. The 628,632,056-byte
AppImage (`00016e8380f24938ae9ea5dcc3d3303f14038a3bae21fee64e5eb9e28301cbb1`)
passed static trusted extraction and seed verification. Offline checks
verified all 740 entries in the private ELF transform manifest. Its
runtime closure is
`b036e9fe0cdf565af6d8cd6c3d1308e09fbc9cf4df12929a65942c01b7862388`.

The first V2 Flatpak (`e0385dfa1cdc1bb0ad9c02cbe28af7a874775150d0c2efed049f49ca7bb5abbe`,
OSTree `47d4577e6829d6d6e4a33e8464cd561209e6e1149e175fa7d7b3c5c373bfbc05`)
passed archive import and OSTree integrity but failed exact seed verification:
803 file and directory modes changed during serialization. Native Mono
Flatpak export now stages an inventory with Flatpak's serialized modes
and records its distinct seed digest alongside the source bundle seed digest.

The replacement Flatpak (`c98f9dcf6720d581ff31e1bdcc481a08aafe333772bca5fb2206e920156bf80c`,
483,844,432 bytes) passed independent archive import, embedded plan and
manifest verification, and OSTree integrity and checkout checks at commit
`a1cb8136d176cd831529c52ce0aaecfa2a5981b082764d9466ec95d13612c43c`.
All 15,307 checkout entries matched the serialized inventory
`c328cbe7071d282968a89fc0e75ccabfd790be0fe064a2c1ab16c7ed6491a6b8`,
derived from the source bundle seed
`9bbb96c2833077de5b35d155fcc9857848cb23ff2a34c4b2ee12cd90d71b5776`.
Native permission metadata was byte-identical to the first export.
The first corrected staging attempt hit a 480-second archive bundling
timeout; the longer retry completed from a separate export context.

Separate local state-manager controls using each verified application seed
materialized writable state, reopened the same state, retained a simulated
incomplete candidate and refused a mismatched foundation transition and
unqualified rollback. They independently reverified the unchanged seed.
The replacement Flatpak's exact checkout also passed separate writable-state
reuse, candidate retention, and fail-closed update and rollback controls.
These controls did not deploy or launch a managed consumer. Compatible
managed application updates, rollback, and Mono-specific Wayland launch
are still unqualified on this host.

The [managed qualification runbook](managed-mono-qualification.md) gives
the host and exact archive inputs required to exercise the real consumer.
The native implementation remains an explicit experimental selection;
source review can proceed independently of OCI maintenance and XDT.
Production promotion requires separate managed results.

## Retained V1 qualification

The pinned runtime passed the native producer probes for PE32 and AMD64
Mono, PowerShell, Synchro, Chocolatey feature policy and local package
lifecycle, and Scoop shims. The first integrated application attempt found
that the shared smoke step needs a build-only Wine drive mapping to resolve
its generated feed; the app builder creates that mapping only inside the
offline sandbox and strips it from the output.

Both format-specific application builds passed bundle verification after
the offline installation of the six-package closure. The public 7-Zip,
CMake, Ninja and Notepad++ packages retained their original checksums.
jq used a separate local nupkg with the checksum-verified upstream 1.8.1
executable because the public nupkg downloads that executable during
installation. No public package receipt was assigned to the local fixture.

| Format | Producer construction key | Result |
| --- | --- | --- |
| Flatpak | `3f62db8133906115e5e6a2161df869d351f45540adcc32e2293e8494d6b086b4` | Producer, offline package install, verified application bundle |
| AppImage | `8f1fa1222fc6d20c1bf3efae4f9e58492465fdd3ca79458e760c0a3843049128` | Producer, offline package install, verified application bundle |

Both target-specific bundles passed an initial run and restart of 7-Zip
archive creation and extraction, jq JSON transformation, CMake/Ninja
configure/build, and Notepad++ GUI edit/save/reopen in the pinned native
Wine sandbox. The probes launched the four applications separately and
regenerated the same receipt bytes. Both local exports completed:

| Export | SHA-256 |
| --- | --- |
| `.flatpak` | `5970cb0082dd257faeb764fbf73b08d637c21b796acf08b2d37ce8f0f4fbcb0a` |
| `.AppImage` | `d055a5e3eb3c095179ffb8ca40a71506f0ee073f25114b57ce31689cd7baa17a` |

The Flatpak export uses OSTree commit
`2e61b901a31840519a695ecc003c68da3fcda9d2ee1dbfd2e29707fc837b441f`.
The Flatpak archive checksum and the AppImage's checksum and embedded
desktop plan were verified. Both managed consumer checks refused the local
host before deployment or launching Wine.

The producer and application build results are separate from managed
application launch, restart and rollback qualification. The managed v1
consumer still requires its existing Ubuntu 24.04/AppArmor host. The
local Fedora host exercised that refusal; it does not qualify the
consumer, and a private builder-sandbox workload probe is recorded
separately. Explicit Wayland target selection and mismatched-display
refusal passed offline planning; a native Wayland launch using this
foundation still requires its own proof.

## Retained OCI Wine Mono matrix

Historical pre-source-XDT qualification from [Cage #32](https://github.com/Pelagians/Cage/pull/32),
exact tree `2497d5d5ca6394859f47a1577cd532fca7575753`. Five local lanes
passed; hosted qualification did not run for that candidate. For current
OCI construction and maintenance see the [Wine Mono guide](mono-chocolatey.md)
and [worker runbook](mono-worker-runbook.md).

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
(`ghcr.io/pelagians/cage-wine-staging`). Only Staging matched its then-promoted plain amd64 carrier by both manifest and config in the registry
comparison. The other four promoted manifests need independent Mono
foundation qualification.

All rows use dependency lock
`67ea06f997db8358158260375e053c9e7555af45dd860f7c6fc35f36f070aa70`.
The standalone Mono MSI SHA-256 is
`071f4b2887e1c97a11d791ff3d65be9429eed6dec4c2708888bfd546ba358e23`;
Development's carrier Mono payload SHA-256 is
`df2dfc1665c2511882e7cabd56eafd0c0a3d94e5a7e86f969277f6c189d418d3`.
See [`runners.json`](../foundations/runners.json) for exact loader and
runner bindings. The original [input pins](https://github.com/Pelagians/Cage/blob/67085149db8c9624662950c3859fbd1efe244d6d/foundations/mono/inputs.json),
[restore lock](https://github.com/Pelagians/Cage/blob/67085149db8c9624662950c3859fbd1efe244d6d/foundations/mono/nuget-lock.json)
and [historical contract](https://github.com/Pelagians/Cage/blob/67085149db8c9624662950c3859fbd1efe244d6d/foundations/mono/contract.json)
remain available by revision. See [`workloads.json`](../foundations/mono/workloads.json)
for the exact 7-Zip 26.6.0, extension 1.3.3, and jq 1.8.1 SHA-512 pins.

### Observed results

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

The retained matrix used a vendor XDT binary; its distribution terms were not
cleared. Current source-XDT constructions use a separate lock and require
their own exact qualification and [rights review](licensing/foundation-distribution-readiness.md).
