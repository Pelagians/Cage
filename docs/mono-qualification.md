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

Predecessor caches are verified at their original Cage revision. Current
builds require the current exact source and input identities, including the
format and display profile.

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

## Qualification records

The [archived native results](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/mono-qualification.md#v2-application-export-and-state-evidence)
record exact cache concurrency, incomplete-stage recovery, X11 and Wayland
workloads, and earlier package experiments. The [retained OCI matrix](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/mono-qualification.md#retained-oci-wine-mono-matrix)
contains the original carrier/lock identities and workload limitations.
Current private qualification exercises 7-Zip, jq and a real Notepad++
window. See [managed qualification](managed-mono-qualification.md) and the
[distribution ledger](licensing/foundation-distribution-readiness.md).
