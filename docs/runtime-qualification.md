# Qualify Wine runtime carriers

The [container workflow](../.github/workflows/containers.yml) discovers upstream
releases, builds locked OCI carriers, and qualifies them in a clean store.
Dispatch it with `qualify_upstream: true`; add `include_experimental: true`
for Soda Experimental. Publication and channel promotion run only from `main`.
Cage can use an exact qualified candidate without changing the default catalog.
Wine Mono and native .NET Framework have [separate qualification](ci-verification.md).

## Inputs and build

- **Wine Development:** Cage verifies WineHQ's Debian `InRelease` signature
  against the pinned WineHQ key, then verifies both architecture indexes and
  the four Development package hashes from those indexes. The lock records
  the authoritative Wine Git tag object and revision. This is a carrier made
  from WineHQ's published binaries; Wine is not recompiled by Cage.
- Stable Soda [11.0-10](https://github.com/bottlesdevs/wine/releases/tag/soda-11.0-10)
  has two reviewed assets in `runtime/catalog.json`. The read-only CI jobs
  verify the tag object, release, native archive size and digest, ELF and PE
  identities, bundled Mono and per-platform dependency inventory. The AMD64
  candidate uses Pelagian Shell. The ARM64 candidate uses a pinned native
  Debian base and Soda's own FEX DLLs, Unix modules and configuration.
  Neither candidate becomes a selectable default. No Wine 11.20 fixes apply
  to Soda. Test graphics on the actual host before claiming GPU support.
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

## Reports and publication

Workflow artifacts contain `candidate.json`, `oci.json` and
`qualification.json`, plus the build, import and test evidence. Capability
records distinguish `PASS`, `FAIL`, `INFRASTRUCTURE FAILURE`, `UNSUPPORTED`
and `NOT TESTED`. A failed grouped core fixture does not give its other
capabilities an inferred pass. Browser rendering, native graphics, ARM64,
desktop exports and migrations need their own qualification.

Only the publication and promotion jobs have registry and repository write
privileges. Publication verifies the same OCI bytes again without loading
or executing the image. It publishes the content-locked candidate tag and a GitHub release record keyed
by OCI manifest digest. A separate read-only worker pulls via an installed
Cage build in an empty Podman store and compares the manifest, config and
ordered layer content identities. Promotion requires that receipt and the
previous qualified channel comparison. A channel never moves backwards or
promotes a required runtime regression. The release includes both JSON and
Markdown reports.
Discovery deduplicates against the source and qualification-input identities of completed releases. A
lock or test change can produce a new candidate for the same upstream tag.

Runner repositories are selected by the [runtime catalog](../runtime/catalog.py):
`cage-wine`, `cage-wine-staging`, `cage-wine-development`, `cage-wine-arm64ec`,
`cage-soda`, and `cage-soda-experimental`. The digest-keyed release record
preserves the original qualification and publication reference. To opt in to
a copied image, use the family repository and the exact manifest digest
verified in that repository; foundation construction keys also bind that
repository. For example:

```json
{
  "provider": "wine",
  "version": "11.23",
  "channel": "development",
  "image": "ghcr.io/pelagians/cage-wine-development@sha256:<manifest-digest>"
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
family=$(jq -r .source.family qualification.json)
repository=$(python -m runtime.catalog --published-repository "$family")
podman tag "$config" "$repository:local-validation"
podman image inspect "$repository@$manifest" --format '{{.Digest}}'
```

After import, use `$repository@$manifest` as the recipe's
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
```

Select `soda` or the explicitly opt-in `soda-experimental` to qualify those carriers.
Keep candidate workers separate from registry credentials and
unrelated application state.

## Direct3D releases

The Wine schedule also checks DXVK and VKD3D-Proton daily at 05:47 UTC.
Like [Bottles’ component workflow](https://github.com/bottlesdevs/components/blob/main/.github/workflows/pull-components.yml),
Cage reads upstream GitHub releases and proposes a generated metadata change.
It uses each publisher's latest stable release. A numeric `vMAJOR.MINOR` or
`vMAJOR.MINOR.PATCH` tag, the exact uploaded archive, its size and GitHub
SHA-256 are required. Cage checks the tag object and peeled revision, then
hashes the expected 32-bit and 64-bit Windows DLLs after checking their PE
headers. Downgrades, same-version replacements and missing DLLs stop the run.

When either project changes, the [qualification workflow](../.github/workflows/direct3d.yml)
tests the new pair together. Read-only jobs build the version-free example
on x86-64 Wine and ARM64EC Wine with FEX. Each architecture gets its own
rootless OCI run, installed Flatpak and extracted AppImage. All six must
show the expected system DLLs, translator versions and software Vulkan
adapter, pass D3D9 in PE32 and PE32+, D3D11 and D3D12 readback and Present, and exit successfully.
Each job builds the same 1.0 app with the previous and proposed catalogs.
A no-change rehearsal uses the preceding DXVK release from history or a
checksummed test fixture. It checks revision and component reports, including
the exported OCI image labels or desktop package receipt. It verifies that
building revision 2 leaves revision 1's selected prefix and DLLs untouched,
then tests the explicit update and rollback. Each launch must pass the
graphics checks and match the expected DLL hashes.
The final job checks recipe resolution using the same release identity.
This covers the x64 probe on Lavapipe. Physical GPUs, other applications
and arbitrary combinations of older pins need separate testing.

Only the scheduled run on `Pelagians/Cage` main can open an update PR.
The writer checks the base revision and upstream metadata again and adds
rows to [one catalog](../core/modules/direct3d.json). It receives no built
binaries, credentials from probe jobs or modified checkout. Existing PRs
for the same pair, including closed ones, suppress duplicates. A changed
branch is never overwritten. Review the release links and checksums before
merging. Cage never automatically approves or merges these PRs. A merged
catalog reaches users when they update Cage and rebuild.

Dispatch **Direct3D qualification** for a read-only upstream rehearsal even
if both versions are current. PR verification tests the checked-in catalog.
To repeat a desktop lane locally, run `bash tests/smoke-direct3d.sh --target flatpak`
or `--target appimage` from a disposable X11 session with the workflow's
build tools. AppImage runs with host access. Both lanes use the pinned
desktop runtime and keep [proof evidence](qualification-lifecycle.md) under
`dist/qualification/` by default. Set `CAGE_TEST_KEEP=1` for one debug run.
A prepared `CAGE_TEST_STORE` can supply the builder and runtime. The Flatpak
application and its writable state belong to the fresh consumer.

The writer uses the built-in GitHub token with repository contents and
pull-request write permissions. Organization and repository settings must
allow Actions to create pull requests. If GitHub holds the generated PR's
own checks for approval, a maintainer can release those checks separately.
