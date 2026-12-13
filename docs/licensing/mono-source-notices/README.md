# Wine Mono foundation source notices

These notices accompany the GPL-3.0-only Cage source package and preserve
the independent terms of the affected components.

| Source in Cage | Upstream and terms |
| --- | --- |
| `foundations/mono/ExternalPowerShellOnly.patch`, including its unchanged context, and the `Install-BinFile` adaptation in `foundations/mono/Install-BinFile.open.ps1` | Chocolatey CLI [37541d3](https://github.com/chocolatey/choco/tree/37541d3b7e7b3079d69e70a0bfd70f302b808e4d), [Apache License 2.0](Chocolatey-LICENSE.txt) and [NOTICE](Chocolatey-NOTICE.txt). Cage changes the optional host build and the generator call; this is an unofficial build. |
| The launcher assembled through `foundations/mono/adapt-scoop.py` and `build-shim.sh` | ScoopInstaller/Shim [12e61a7](https://github.com/ScoopInstaller/Shim/tree/12e61a77fc9d869c536c29b6699b7bc6641c47b5). The fetched upstream launcher is adapted at build time; its [MIT license](Scoop-Shim-LICENSE.txt) and the repository's accompanying [Unlicense notice](Scoop-Shim-UNLICENSE.txt) are retained. The original Cage generator adapter and probes use GPL-3.0-only. |

The notice texts are from the exact locked source archives, with line endings
normalized for documentation. Vendor packages, launchers, Windows runtimes,
and generated binaries are not included here. This source notice record
does not clear distribution of a wheel, a vendor mirror, a carrier, or a
prepared foundation or application artifact. See the
[qualification and rights review](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/mono-qualification.md#retained-oci-wine-mono-matrix).
