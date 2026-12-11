# Cage 1.0.0-beta.1 readiness

The source release and prebuilt compatibility distributions have separate
gates. This review does not authorize either publication.

| Area | State | Evidence or next gate |
| --- | --- | --- |
| Ordered locked dependencies, catalog review, advisory proposal acceptance | Implemented and qualified on exact Stable for cleared fixtures | #43 records input/hash verification, typed operations, interleaving and post-state checks. Local Bottles manifest import is a deliberately limited translator. |
| MSI install/removal, PE32/AMD64 COM, capped nested CAB/DLL placement, scoped EXE version, font registration | Qualified on the exact Stable carrier | Installed-wheel servicing lock `8cf42476de950e678e915d96f865f06445a01f8f2b96b0674e29d499c0fca1b6`; earlier hosted runtime parity [48719722944](https://github.com/Pelagians/Cage/actions/runs/48719722944/job/149763703941). These are generated or cleared fixtures. |
| Restart and continuation | Qualified for the Stable Wine RunOnce fixture | The installed wheel observed `3010`, a new hashed RunOnce result, continuation and launch. Negative lock `854dac8e5bc174379fc7179ebd8609746ab7d5eb9ed26924c0bc9082e6377de2` rejected a bad proof hash, left a non-runnable bundle and wrote no dependency construction receipt. Recovery uses a new build. |
| Flatpak and AppImage locks | Implemented; format-specific qualification gate | Separate locks bind the existing native target and exact commits; cleared inputs only. The hosted native servicing case builds, exports and launches each natively. Existing signed V2, X11/Wayland, FUSE and extraction qualifications retain their existing identities. |
| Modern .NET side by side | Qualified for manual x64 runtime layout and managed activation on exact Stable | Official Windows ZIPs `8.0.22` and `10.0.11` were verified against vendor SHA-512 and installed together in a fresh `C:` layout. The host listed both; two no-roll-forward runs chose their exact versions and each reached the managed control's intentional exit `51` (non-Mono). An initial read-only `Z:` control failed and remains in the evidence. This is not a .NET Desktop Runtime or MS installer claim. |
| Framework 4.8, older → newer Framework, Mono → native Framework, VC++ x86/AMD64, exact private Mono and Chocolatey after transition | Authorization-blocked | [Protected qualification](protected-dependency-qualification.md) lists exact known installer inputs, intended use and evidence. Held current and historical foundation identities are explicit; public fixture success cannot transfer. |
| Native Eagle and provider tracing | Experimental | PE32 and AMD64 events were observed on the extracted upstream Experimental payload using the Stable substrate. The exact-carrier hosted case checks all eight expected events through the Cage adapter on OCI manifest `f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f`. Two local builds reproduced the standalone PE parser without Intel data; native tracing and full-package reproducibility remain separate. |
| Native Eagle binary/data redistribution and historical prepared prefixes | Redistribution-blocked | No native Eagle binary, Bottles catalog, Intel database, Wine runtime or historical CFW prefix in the source package. See [rights notes](licensing/bottles-eagle-rights.md) for the dirty source and data-free build gates. |
| Source licensing and package assembly | Implemented; publication held for review | GPL-3.0-only combined work, historical MIT declaration inventory, imported-file notices, and source-only packaging exclusion for the retained ARM64EC binary. Check the final wheel and sdist contents before authorizing publication. |

## Owner actions

**Mandatory source gates:** accept the source and historical MIT inventory,
including the documented CFW lineage and Bottles attribution; confirm
contributor authority; and sign off on the exact audited source archives.
No specific unresolved surviving CFW derivative was identified. Approval
to publish a specific revision is a separate decision.

**Mandatory technical gates:** require successful exact-head hosted native
Flatpak and AppImage construction, export and launch. Record the exact
Experimental carrier's diagnostic outcome; Eagle remains optional. Limit
beta claims to tested inputs and use the protected checklist for additional
exact Microsoft/Mono qualification.

**Optional prebuilt distributions:** authorize each exact Wine/FEX,
prepared-prefix, desktop artifact and/or externally supplied Eagle carrier
separately. Verify notices, source availability, exact patch/build scripts and
the complete redistributable closure for that artifact. The pinned FEX guard
is reproducible from `scripts/rebuild-fex-shutdown.py`; a source-package
producer supplies the exact rebuilt DLL with `CAGE_FEX_TERMINATION_GUARD`.
Existing sealed artifacts and checkout qualification identities stay intact.

**Post-beta research:** full Intel-free Eagle packaging and reproducibility,
broader dependency catalog coverage, and further compatibility research.
