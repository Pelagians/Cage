# Notepad++ Chocolatey Recipe

[`recipes/notepadplusplus.cage.yaml`](../recipes/notepadplusplus.cage.yaml)
is a v0 Wine 11 recipe. Its eligible implicit build uses the reviewed
source-XDT construction. The public historical control pins CFW v1.0.7
explicitly and verifies its original carrier. See
[local foundation inputs and offline use](mono-chocolatey.md#build-inputs-and-reproducibility).

## Inspect

```bash
python3 -m cage inspect recipes/notepadplusplus.cage.yaml
```

## Build

The current CLI exposes build as top-level `build` rather than `bundle build`.

```bash
python3 -m cage build recipes/notepadplusplus.cage.yaml \
  --output dist \
  --module-cache-dir .cage-module-cache
```

## Verify

```bash
python3 -m cage bundle verify dist/notepadplusplus-0.1.0
```

## Run with Selkies

```bash
python3 -m cage run dist/notepadplusplus-0.1.0 \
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
