# Cage

Cage is a free and open-source toolchain for building, packaging and distributing Windows applications beyond Windows.

Applications are defined through declarative recipes, constructed using verified sources and compatibility runtimes, and exported as portable, independently installable artifacts.

Cage aims to reduce platform lock-in, simplify application compatibility and support software preservation through open, reproducible infrastructure.

Cage currently supports Linux through OCI, Flatpak and AppImage. Standalone desktop exports do not require host Wine or Cage. Managed security and lifecycle profiles may require the Cage client.

See the [documentation](docs/README.md) for supported workflows and the [roadmap](docs/roadmap.md) for planned development.

## Install

From a checkout, with Python 3.11 or newer:

```sh
pipx install .
cage --help
```

Use `pipx install '.[releases]'` for signed release commands. The installed CLI
can build and verify application bundles. Runtime maintenance scripts,
qualification workflows, and producer build contexts belong to the checkout;
see [CI and runtime maintenance](docs/ci-verification.md).

## Build and verify

On an x86‑64 Linux host with rootless Podman, build a small headless package
that uses Wine's own `cmd.exe`. It needs no application download, vendor
installer, or Chocolatey.

```sh
cat > wine-hello.cage.yaml <<'YAML'
schemaVersion: cage.app/v0
name: wine-hello
version: 0.1.0
runtime:
  provider: wine
  version: '11.0'
  image: ghcr.io/pelagians/cage-wine@sha256:768cafe6424009b16dc1304db3f09e4f616966e7b803bc69a7ac1f561a0ddc9f
launch:
  entrypoint: C:/windows/system32/cmd.exe
  args: ['/c', 'echo Hello from Cage']
YAML

cage build wine-hello.cage.yaml --engine podman --timeout 120
cage bundle verify dist/wine-hello-0.1.0
cage run wine-hello --graphics headless
```

The verification result should show `"runnable": true`, and the run should
report `"success": true` and `"taskExitCode": 0`. Use `cage plan` to preview
a recipe without building it. For a graphical example, see the
[Notepad++ Chocolatey recipe](docs/notepadplusplus-chocolatey.md).

Flatpak and AppImage use the Windows application's artwork automatically.
[Choose a custom desktop icon or preview the available icons](docs/desktop-icons.md).

For builds on fresh GitHub runners, use the [official Cage Action](docs/export-updates.md#github-actions)
to share app revision numbers across OCI, Flatpak and AppImage builds.
[Shared Flatpak publishers](docs/shared-flatpak.md#rebuilding-the-same-version)
can apply the same plan when signing an update.

## Runtime and release scope

- **Bare Wine** needs no prepared prefix. **Wine Mono** and **native Framework**
  are separate constructions. Framework inputs can require explicit local
  authorization. [Ordered dependency locks](docs/ordered-compatibility.md)
  bind exact inputs, operations, and checks; Chocolatey is optional.
- Eligible Wine Stable 11.0 Chocolatey builds select the reviewed source-XDT
  foundation. Managed native builds require verified offline inputs and
  separate Flatpak and AppImage bindings. See the
  [foundation guide](docs/mono-chocolatey.md).
- On OCI, Selkies uses the pinned Pelagian Shell carrier. X11, XWayland, and
  native Wine Wayland are separate paths; use the
  [capability and display documentation](docs/desktop-exports.md) for per-target
  limits. Local X11 and XWayland v1 recipes can select `execution.renderer`
  independently of GPU permissions. See the [graphics guide](docs/capabilities/README.md#mesa-opengl-on-x11-and-xwayland)
  for Mesa selection and the optional DXVK and VKD3D-Proton modules.
- Kubernetes export uses one replica and `Recreate` when using persistent
  volumes. See [signed releases](docs/trusted-releases.md) for publisher
  verification, update, recovery, and rollback, and
  [beta readiness](docs/beta-readiness.md) for the exact support and release
  gates.

## Goals

- Make Windows applications independent of the Windows operating system.
- Make application construction declarative, reproducible and verifiable.
- Distribute applications independently of their construction tools.
- Reduce proprietary platform lock-in.
- Support software and game preservation.
- Build an open, community-maintained application ecosystem.

Cage builds on existing compatibility, packaging and distribution technologies rather than replacing them.

See the [roadmap](docs/roadmap.md) for planned development.

## License

Cage is GPL-3.0-only. See [COPYING](COPYING) and the
[third-party acknowledgements](THIRD_PARTY_ACKNOWLEDGEMENTS.md) for applicable
licenses, provenance, and credit.
