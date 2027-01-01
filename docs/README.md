# Cage Documentation

## Getting started

- [Build and run an application](../README.md)
- [Project roadmap](roadmap.md)
- [Contributing to Cage](../CONTRIBUTING.md)
- [Current release readiness](beta-readiness.md)

## Application packaging

- [Write and qualify an application recipe](application-onboarding.md)
- [Recipe specification](spec-v0.md)
- [Ordered construction modules](ordered-modules.md)
- [Locked Windows dependencies](ordered-compatibility.md)
- [Wine Mono and Chocolatey](mono-chocolatey.md)

## Application distribution

- [Flatpak](desktop-exports.md): Linux desktop application distribution.
- [AppImage](appimage-exports.md): portable standalone applications.
- [OCI and Kubernetes](container-architecture.md): containerized and streamed applications.

## Runtime compatibility

- [Wine runtime qualification](runtime-qualification.md)
- [Wine Mono qualification](mono-qualification.md)
- [ARM64 Wine and FEX](arm64-wine-fex.md)
- [Desktop integration](desktop-integration.md)

## Security and application lifecycle

- [Managed desktop capabilities](capabilities/README.md)
- [Trusted releases](trusted-releases.md)
- [Application updates and rollback](export-updates.md)
- [Runtime migrations](runtime-migrations.md)
- [Storage management](storage-controls.md)
- [Qualification storage and recovery](qualification-lifecycle.md)
- [Security and execution contracts](core-hardening.md)

## Development

- [Architecture](architecture.md)
- [CI verification and runtime maintenance](ci-verification.md)
- [Licensing and distribution scope](licensing/cage-gpl-migration.md)

Cage is independent of any particular Linux distribution or commercial platform. Planned distribution capabilities are tracked in the [roadmap](roadmap.md).
