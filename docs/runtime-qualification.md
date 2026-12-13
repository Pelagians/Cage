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
