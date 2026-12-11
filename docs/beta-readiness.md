# Cage 1.0.0-beta.1 readiness

The source release and prebuilt compatibility distributions have separate
gates. This review does not authorize either publication.

| Area | State | Evidence or next gate |
| --- | --- | --- |
| Ordered locked dependencies, catalog review, advisory proposal acceptance | Implemented and qualified on exact Stable for cleared fixtures | #43 records input/hash verification, typed operations, interleaving and post-state checks. Local Bottles manifest import is a deliberately limited translator. |
| MSI install/removal, PE32/AMD64 COM, capped nested CAB/DLL placement, scoped EXE version, font registration | Qualified on the exact Stable carrier | Installed-wheel servicing lock `4dc4ab38ac9771b6386a41bb39ce104cade931e0cb006262d09fb502bf1fde42` and hosted runtime parity [48719722944](https://github.com/Pelagians/Cage/actions/runs/48719722944/job/149763703941). These are generated or cleared fixtures. |
| Restart and continuation | Qualified for the Stable Wine RunOnce fixture | Lock `53ea7b4c5ae1592ed8082d031d20c8ce6398a0cf3d9e9e123596d57943a02419` observed `3010`, a new hashed RunOnce result, continuation and launch. Unit tests cover malformed receipts, stale/missing/altered proofs and timeout cleanup. Recovery uses a new build; failed prefixes are not resumed. |
| Flatpak and AppImage locks | Implemented; format-specific qualification gate | Separate locks bind the existing native target and exact commits; cleared inputs only. The hosted native servicing case builds, exports and launches each natively. Existing signed V2, X11/Wayland, FUSE and extraction qualifications retain their existing identities. |
| Modern .NET side by side | Qualified for manual x64 runtime layout and managed activation on exact Stable | Official Windows ZIPs `8.0.22` and `10.0.11` were verified against vendor SHA-512 and installed together in a fresh `C:` layout. The host listed both; two no-roll-forward runs chose their exact versions and each reached the managed control's intentional exit `51` (non-Mono). An initial read-only `Z:` control failed and remains in the evidence. This is not a .NET Desktop Runtime or MS installer claim. |
| Framework 4.8, older → newer Framework, Mono → native Framework, VC++ x86/AMD64, exact private Mono and Chocolatey after transition | Authorization-blocked | [Protected qualification](protected-dependency-qualification.md) lists exact known installer inputs, intended use and evidence. Held current and historical foundation identities are explicit; public fixture success cannot transfer. |
| Native Eagle and provider tracing | Experimental | PE32 and AMD64 actual events previously qualified on the extracted upstream Experimental payload using the Stable substrate. The exact-carrier hosted case executes the Cage adapter on OCI manifest `f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f` and checks all eight expected event cases. Until this passes, the adapter and qualified provider evidence are separate claims. |
| Native Eagle binary/data redistribution and historical prepared prefixes | Redistribution-blocked | No native Eagle binary, Bottles catalog, Intel database, Wine runtime or historical CFW prefix in the source package. See [rights notes](licensing/bottles-eagle-rights.md) for the dirty source and data-free build gates. |
| Source licensing and package assembly | Implemented; publication held for review | GPL-3.0-only combined work, historical MIT declaration inventory, imported-file notices, and source-only packaging exclusion for the retained ARM64EC binary. Check the final wheel and sdist contents before authorizing publication. |

## Owner actions

**Mandatory for a GPL source release:** accept the source and historical MIT
inventory, confirm contributor authority and the independent replacement or
removal of any identified CFW derivative, approve the source-only archive
inventory, and authorize a specific revision and publication. The source
release must not contain uncleared binaries or proprietary inputs. The GPL
target approval alone does not lift the publication hold.

**Technical acceptance for the beta:** accept or require the remaining hosted
native-adapter receipts, and approve protected transfer/use for the exact
Microsoft/Mono input locks if those workloads must be part of the advertised
beta. Treat missing authorization as a limitation. Approve no default
runtime or foundation migration as part of this review.

**Optional prebuilt distributions:** authorize each exact Wine/FEX,
prepared-prefix, desktop artifact and/or externally supplied Eagle carrier
separately. Verify notices, source availability, exact patch/build scripts and
the complete redistributable closure for that artifact. The pinned FEX guard
is reproducible from `scripts/rebuild-fex-shutdown.py`; a source-package
producer supplies the exact rebuilt DLL with `CAGE_FEX_TERMINATION_GUARD`.
Existing sealed artifacts and checkout qualification identities stay intact.
