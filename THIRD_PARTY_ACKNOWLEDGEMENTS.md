# Third-party acknowledgements and license scope

The Cage 1.0 beta target for the combined work is GPL-3.0-only. This draft
contains separately identified GPL source adaptations and historically MIT
Cage code. Earlier MIT grants remain in force. The transition branch and
its packages remain under the publication hold while the inherited CFW
and corresponding-source audits are open.

| Project | Source and scope |
| --- | --- |
| Bottles | `bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8`. `core/bottles_cab.py` adapts CAB member selection from `bottles/backend/cabextract.py`; `builder/bottles_fonts.py` adapts installation and registration from `bottles/backend/managers/dependency.py`; `compat/eagle_hints.py` adapts import hints and four rules from `bottles/backend/managers/eagle.py` and `eagle.yar`. Copyright Mirko Brombin (2025–2026 as stated in the files), GPL-3.0-only. The files identify the changes. See [COPYING](COPYING). |
| Eagle and Soda | The Bottles team's native Eagle and Wine provider work informed the diagnostic interface and was tested using original Soda bytes. No native Eagle binary, separately maintained Bottles catalog, or Intel database ships in this source change. |
| Wine, Wine Mono, FEX | Independent grants and build inputs remain applicable. See `runtime/vendor/`, `foundations/mono/` and the distribution review under `docs/licensing/`. |
| Chocolatey and Scoop | Upstream notices for the source adaptations are in `docs/licensing/mono-source-notices/`. The historic CFW prepared-runtime binding preserves its original identity and its rights remain separately reviewed. |

Historical MIT declaration: “Open source — available under the MIT License.”
It first appears in the WinForge README at `7538ce4`; it was also used in Cage
package metadata. This record preserves the declaration without assigning it
to unresolved imported files or inventing copyright notices.

**Future release acknowledgement (draft):** Thank you to the Bottles
developers for your compatibility engineering, especially the CAB
installation work, Eagle’s analysis, and Soda’s Wine tracing providers.
