# Third-party acknowledgements and license scope

The Cage 1.0 beta combined work is GPL-3.0-only. The components below retain
their applicable original terms and corresponding-source obligations.

| Project | Source and scope |
| --- | --- |
| Bottles | `bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8`. `core/bottles_cab.py` adapts CAB member selection from `bottles/backend/cabextract.py`; `builder/bottles_fonts.py` adapts installation and registration from `bottles/backend/managers/dependency.py`; `compat/eagle_hints.py` adapts import hints and four rules from `bottles/backend/managers/eagle.py` and `eagle.yar`. Copyright Mirko Brombin (2025–2026 as stated in the files), GPL-3.0-only. The files identify the changes. See [COPYING](COPYING). |
| Eagle and Soda | The Bottles team's native Eagle and Wine provider work informed the diagnostic interface and was tested using original Soda bytes. No native Eagle binary, separately maintained Bottles catalog, or Intel database ships in this source change. |
| Wine, Wine Mono, FEX | Independent grants and build inputs remain applicable. Wine and Wine Mono runtimes are not included in the Cage source package. The prebuilt FEX guard is excluded from the beta wheel and sdist; its pins, notices, patch and rebuild instructions remain. See `runtime/vendor/`, `foundations/mono/` and `docs/licensing/`. |
| [Synchro](https://codeberg.org/Synchro/powershell-wrapper-for-wine) and [PowerShell](https://github.com/PowerShell/PowerShell) | Wrapper 4.2.0, revision `c4859ad13a822e13e4b95fd204780833518e464d`, GPLv2 text. PowerShell Core 7.6.5, MIT plus bundled runtime and third-party notices. Independent inputs, no wrapper relicensing or public seed approval. |
| [Rust WineBridge](https://github.com/bottlesdevs/next-winebridge) and [next-proto](https://github.com/bottlesdevs/next-proto) | Bottles contributors. [Workspace release](https://github.com/bottlesdevs/bottles-next/releases/tag/winebridge-v0.0.0) declares GPL-3.0. Qualification downloads the executable and matching protocol separately and generates temporary Python bindings with gRPC tools. Neither binaries, generated bindings nor upstream sources are shipped. |
| Chocolatey and Scoop | Upstream notices for the source adaptations are in `docs/licensing/mono-source-notices/`. See the [foundation distribution review](docs/licensing/foundation-distribution-readiness.md) for component and archived artifact terms. |

**Research credit:** Thank you to [PietJankbal](https://github.com/PietJankbal)
for the Chocolatey-for-Wine research that informed Cage's compatibility work.
This credit is separate from the file-level provenance and licenses of any
code or assets distributed by Cage.

**Future release acknowledgement (draft):** Thank you to the Bottles
developers for your compatibility engineering, especially the CAB
installation work, Eagle’s analysis, and Soda’s Wine tracing providers.
