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

Declare one Chocolatey module with `install.runtimeArtifact: null` and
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

## Qualification status

The pinned runtime passed the native producer probes for PE32 and AMD64
Mono, PowerShell, Synchro, Chocolatey feature policy and local package
lifecycle, and Scoop shims. The first integrated application attempt found
that the shared smoke step needs a build-only Wine drive mapping to resolve
its generated feed; the seed remains clean and the app builder now creates
that mapping only inside the offline sandbox. The producer result is
separate from desktop application, export, launch, restart and rollback
qualification.
