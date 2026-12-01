# Automated runtime qualification

`Build Cage Runtime Containers` uses its existing scheduled discovery job to
observe upstream Git tag objects and revisions. The scheduled release pipeline
selects the newest Wine Development and Soda observations independently. No
catalog edit is required for an observed release or for using a qualified
release by digest. `qualify_upstream: true` runs the same pipeline manually;
registry and release publication are available only from Cage `main`.
The core consolidation and the automation can be reviewed separately in
[Cage #27](https://github.com/Pelagians/Cage/pull/27) and
[Cage #28](https://github.com/Pelagians/Cage/pull/28); the producer-owned
changes from [CFW #10](https://github.com/noahgiroux/CFW/pull/10) are on
CFW `main`. The pinned producer revision is an ancestor of that merge.

## First qualification

The [first hosted run](https://github.com/Pelagians/Cage/actions/runs/46359656347)
qualified the plain Wine Development 11.23 and Soda 11.0-10 carriers. Each
passed clean-store transport, the public core fixtures and normal offline
Mono initialization and execution. The negative control returned Cage/task/
container codes `37/37/0` with a valid receipt on both carriers.

The [Wine Development 11.23](https://github.com/Pelagians/Cage/releases/tag/wine-validation-11.23-2a0131408f94)
and [Soda 11.0-10](https://github.com/Pelagians/Cage/releases/tag/soda-validation-11.0-10-6c9eed4d8d6b)
validation releases publish the input locks, OCI identities and
machine-readable results.
These GitHub Releases records do not move the GHCR qualified channels.
The local registry upload was denied package-write scope; the main-only
publication job is pending integration in Cage.

Wine Development's fresh CFW build proved PowerShell 7.6.5, Synchro 4.2.0
on both architectures and Chocolatey 2.7.4, including package install and
uninstall. Packaging initially rejected a Shell-provided `/config/Desktop`
symlink inherited by Wine's `Default` profile. CFW now excludes the two
known aliases and still rejects other absolute symlinks. Cage also checks
the explicit Development version against the foundation during sealing.
The [follow-up hosted run](https://github.com/Pelagians/Cage/actions/runs/46471681070)
uses both fixes.
An independent local packaging retry and fresh Cage build passed the real
`7zip.install` 26.6.0 workload on the same Wine 11.23 manifest. Cage, task
and container each exited `0`, with the expected archive-integrity receipt.

The earlier direct 7-Zip File Manager timeout on the pinned Wine 11.0
foundation occurred during `wine reg add` in graphics setup, before
`7zFM.exe` started. On Wine 11.23 the direct probe reached the File Manager
process, which was still running when the headless deadline expired. GUI
startup and clean exit are separate from the bounded `7z.exe` archive
creation and integrity test.

## Provider and graphics assessment

See the [family assessment](runtime-family-assessment.json) for observed
upstream revisions, available asset hashes and gaps against this contract.
Soda Experimental can enter the common runner pipeline via
`qualify_upstream: true` and `include_experimental: true`; it does not
replace stable Soda or count as a newer Wine Development release.
The `soda-11.0-39-experimental` release passed the local clean-store core
and offline Mono checks after selection from authoritative upstream
metadata. The opt-in [hosted run](https://github.com/Pelagians/Cage/actions/runs/46484836016)
also selected it without editing the runtime catalog.
The [Experimental validation release](https://github.com/Pelagians/Cage/releases/tag/soda-experimental-validation-11.0-39-97ff0f5b55c0)
publishes this candidate's lock and compatibility results.
Its `local-registry-acquisition.json` records that an installed Cage build
pulled the exact image from a disposable OCI registry into a second empty
store and executed the core fixtures. It does not claim a GHCR pull.

All 15 existing catalog aliases resolved to the same versions, image
references and runner identities before and after the integration changes.
The Wine and Soda validation releases contain the compared alias inventory.
Existing application recipes and the pinned CFW 11.0 environment were unchanged.

The candidate reports separate hosted startup (Shell sockets and decoded
viewer frames), readiness (a live Notepad window and its geometry),
interaction (streamed Ctrl+O and Escape opened and dismissed the Windows
file dialog), and controlled container shutdown. All four passed on the
published Soda 11.0-10 OCI manifest. The validation release has separate
graphics evidence. Native Wayland, browser rendering and other
applications are outside this probe.

The first Soda CFW producer experiment reached prefix initialization but
stopped before installation. Its `winepath` returned a path and successful
statuses, alongside a wineserver synchronization banner on stderr.
[CFW #11](https://github.com/noahgiroux/CFW/pull/11) is merged and the
workflow pins its merge commit. It separates those streams without
relaxing the stdout or exit-status checks. The retry installed
CFW and reached PowerShell but the managed probe never entered its
script; no Synchro or Chocolatey result was inferred. CFW owns diagnosis
of that startup failure before a Soda producer target can be enabled.

## Inputs and build

- **Wine Development:** Cage verifies WineHQ's Debian `InRelease` signature
  against the pinned WineHQ key, then verifies both architecture indexes and
  the four Development package hashes from those indexes. The lock records
  the authoritative Wine Git tag object and revision. This is a carrier made
  from WineHQ's published binaries; Wine is not recompiled by Cage.
- **Soda:** Cage binds Bottles' release revision, release ID, asset ID and
  published x86_64 archive checksum. It inventories the bundled Mono MSI,
  checks archive boundaries, and uses the same carrier builder and tests.
- The base Pelagian Shell OCI manifest and config, Debian snapshot and signed
  index, package names/versions/architectures/hashes, Winetricks and Mono
  content are locked. The snapshot may need updating when upstream increases
  a Linux dependency; a failed resolution is recorded instead of substituting
  another dependency source. Package archives are staged before the carrier
  build, which has networking disabled. `candidate.json` records the build
  revision, input identity, platform and all resolved files.

The qualification worker starts with a separate empty rootless Podman store.
It verifies the OCI archive and compares the installed config, manifest and
uncompressed layer identities. The core fixture covers two genuine PE
architectures, Windows ordinal path resolution, persisted registry state,
individual read-only grants, receipt bytes, independent task/container exit
codes, and clean build and launch completion. The Mono fixture runs on a
fresh offline prefix with Gecko suppressed. It relies on normal Wineboot
addon behavior and executes a compiled .NET Framework probe under Mono.

Wine Development's CFW job executes CFW's separately pinned, producer-owned
build against the exact OCI manifest. Cage verifies the prepared foundation
manifest, archive and evidence; records PowerShell, both Synchro architectures
and Chocolatey separately; and adopts the foundation to run the existing
public 7-Zip archive workload. Its CFW result cannot veto a plain runtime
release. Soda's CFW target is unsupported by the current CFW producer.

## Reports and publication

Workflow artifacts contain `candidate.json`, `oci.json` and
`qualification.json`, plus the build, import and test evidence. Capability
records distinguish `PASS`, `FAIL`, `INFRASTRUCTURE FAILURE`, `UNSUPPORTED`
and `NOT TESTED`. A failed grouped core fixture does not give its other
capabilities an inferred pass. Browser rendering, native graphics, ARM64,
desktop exports and migrations need their own qualification.

Only the publication and promotion jobs have registry and repository write
privileges. Publication verifies the same OCI bytes again without loading
or executing the image. It
publishes the content-locked candidate tag and a GitHub release record keyed
by OCI manifest digest. A separate read-only worker pulls via an installed
Cage build in an empty Podman store and compares the manifest, config and
ordered layer content identities. Promotion requires that receipt and the
previous qualified channel comparison. A channel never moves backwards or
promotes a required runtime regression. The release includes both JSON and
Markdown reports.
CFW regressions are reported independently. Discovery deduplicates against
the source and qualification-input identities of completed releases. A
lock or test change can produce a new candidate for the same upstream tag.

Use the `recipeRuntime` block of a published report to opt in. For example:

```json
{
  "provider": "wine",
  "version": "11.23",
  "channel": "development",
  "image": "ghcr.io/pelagians/cage-wine@sha256:<manifest-digest>"
}
```

Use `channel: "soda"` for a matching Soda version and digest. Existing
bundles and production runtime aliases do not follow either qualified
channel.

For a validation release distributed as an OCI archive, download its
`runtime.oci.tar` and `oci.json`. Verify and import it by config ID:

```sh
config=$(jq -r .configId oci.json)
checksum=$(jq -r .archiveSha256 oci.json)
cage container import-oci runtime.oci.tar --architecture amd64 --config "$config" --archive-sha256 "$checksum"
manifest=$(jq -r .transportManifest oci.json)
podman tag "$config" ghcr.io/pelagians/cage-wine:local-validation
podman image inspect "ghcr.io/pelagians/cage-wine@$manifest" --format '{{.Digest}}'
```

After import, use `ghcr.io/pelagians/cage-wine@$manifest` as the recipe's
immutable `image`. The `local-validation` tag establishes the repository name
in the local store, so the recipe can still use the verified manifest digest.

## Reproduction

Use a disposable AMD64 Linux worker with rootless Podman, `jq`, GnuPG, an
installed Cage wheel, and `mcs`. Set `CAGE_CLI` for an alternate Cage
executable. Have enough local storage for a build graph, a separate clean
graph, staging archives and Windows prefixes.

```sh
cage runners discover > discovery.json
python3 -m runtime.release_candidate prepare discovery.json ./candidate wine-development "$(git rev-parse HEAD)"
bash container/runtimes/candidate/build.sh ./candidate
bash container/runtimes/candidate/qualify.sh ./candidate
bash container/runtimes/candidate/qualify-cfw.sh ./candidate /path/to/pinned/CFW
```

Replace `wine-development` with `soda` in the preparation command, then run
the same build and qualification commands to exercise Soda.
The CFW step requires the pinned producer checkout and the AMD64 MinGW
compiler. Keep candidate workers separate from registry credentials and
unrelated application state.
## Runner-bound CFW candidates

CFW's opt-in `cfw.compatibility-contract/v4` adds an exact runner target and
executable identities to its prepared foundation. Cage accepts that format
through an explicit `runtimeArtifact` carrying the pinned manifest and runner
binding digests. The recipe must select the same runner family, release and
image. During adoption, Cage verifies the archived prefix, producer evidence,
and executable identities against the selected image. That profile cannot use
the legacy image requalification override.

The candidate workflow passes a freshly discovered Wine Development, Soda or
Soda Experimental target to the pinned CFW producer. Independent PE32, AMD64,
native .NET Framework, modern .NET
and PowerShell receipts gate the prepared foundation before the public 7-Zip
build and run. That run verifies both filesystem and registry state survived
seeding, package installation and bundling. The built-in Wine 11.0 foundation
keeps its exact release pin. CFW results are independent of plain runner
qualification.

[CFW's five-runner matrix](https://github.com/noahgiroux/CFW/actions/runs/46584461367)
produced candidate foundations for Wine 11.0, Wine Development 11.23, Soda
11.0-10, Soda Experimental 11.0-39 and Wine Staging 11.10. These artifacts
passed the producer and independent managed startup gates. The public-package
and application receipt is a separate Cage result for each exact image.
Use `qualify_cfw_staging: true` in a manual `containers.yml` run to exercise the
pinned Staging image through Cage. This reports CFW evidence without
publishing a plain Staging image or applying automatic release tags.
The workflow retains candidate archives as `cfw-consumer-verified-foundation-*`
only after Cage's adoption and public-package receipt pass.
## Durable CFW foundations

An ordinary Chocolatey recipe can discover a published runner-bound CFW
foundation after Cage resolves its runtime. For candidate channels, specify
the candidate's immutable `runtime.image`, `runtime.version` and
`runtime.channel`. For catalog runtimes Cage can pin the selected GHCR tag's
Linux AMD64 manifest before discovery. The default Wine 11.0 foundation
remains pinned to the existing built-in profile. Advanced builds can continue
to specify `install.runtimeArtifact` explicitly.

Cage reads immutable `cfw-foundation-v1-*` releases from
[the CFW producer](https://github.com/noahgiroux/CFW/releases). It selects a
matching family, release and exact OCI manifest, then records the selected
profile in the application bundle. Build verification still checks the
manifest, prefix archive, runtime evidence, runner executable and loader
hashes, and producer environment. A missing match is an error: a carrier
promoted to `qualified-*` for plain Cage does not provide a CFW foundation.

The independent `qualify-cfw-foundation.yml` workflow reuses the exact public
carrier and deduplicates by runner, producer revision, compatibility contract,
dependency lock and Cage qualification inputs. It does not rebuild or promote
plain carriers. Soda Experimental remains opt-in. The
`publish-cfw-carrier.yml` recovery workflow preserves the exact historical
manifest from the passing qualification run without moving a channel tag.
`acquire-cfw-foundation.yml` checks publicly acquired archives with installed
Cage, including persistence and incorrect-image, manifest, archive and loader
controls.
