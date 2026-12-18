# Notepad++ Chocolatey Recipe

[`recipes/notepadplusplus.cage.yaml`](../recipes/notepadplusplus.cage.yaml)
uses the reviewed source-XDT foundation on Wine Stable 11.0. See
[local foundation inputs and offline use](mono-chocolatey.md#build-inputs-and-reproducibility).

## Inspect

```bash
cage inspect recipes/notepadplusplus.cage.yaml
```

## Build

```bash
cage build recipes/notepadplusplus.cage.yaml \
  --output dist \
  --module-cache-dir .cage-module-cache
```

## Verify

```bash
cage bundle verify dist/notepadplusplus-0.1.0
```

## Run with Selkies

```bash
cage run dist/notepadplusplus-0.1.0 \
  --graphics selkies \
  --network bridge
```

Then open:

```text
https://127.0.0.1:3001
```

If the actual Chocolatey package installs Notepad++ somewhere other than `C:/Program Files/Notepad++/notepad++.exe`, update `launch.entrypoint` after collecting the install result.

For exact target evidence, see [beta readiness](beta-readiness.md). Package
installation and a launch plan are separate from observing a working window.
The Selkies XWayland path is also separate from native Wine Wayland.
