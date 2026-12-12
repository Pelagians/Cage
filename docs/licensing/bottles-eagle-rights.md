# Bottles and Eagle reuse review

Bottles: `bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8`.
Catalog: `bottlesdevs/dependencies@272b61ccdbf049128f5600f0fa5c1ecf176bc8ca`.
Native reference: `bottlesdevs/wine@dcb4e370d61aa17887903fcf61cad1a9859dd09d`
(`soda-11.0-39-experimental`).

| Bottles path | Grant evidence | Cage disposition |
| --- | --- | --- |
| `bottles/backend/managers/dependency.py` | Copyright 2025 Mirko Brombin; GPL-3.0-only header | Font install/register adapted in `builder/bottles_fonts.py`; no bottle configuration, fallback fetching, or installation state imported. |
| `bottles/backend/managers/component.py` | Same 2025 header | Existing Cage pinning and runtime contracts own component selection; no copy. |
| `bottles/backend/managers/installer.py` | Same 2025 header | Review installer schemes as a future importer; no bottle creation or execution engine. |
| `bottles/backend/managers/versioning.py` | Same 2025 header | Recovery and state selection reference; Cage has no verified checkpoint receipts from this compiler. |
| `bottles/backend/managers/template.py` | Same 2025 header | Template defaults are tied to bottles; no copy. |
| `bottles/backend/cabextract.py` | Same 2025 header | Adapted exact-member extraction in `core/bottles_cab.py`; streamed into a private directory with caps and nested hashes. |
| `bottles/backend/wine/executor.py` | Consult repository grant; no reviewed file header | Cage owns execution, arguments and timeout. |
| `bottles/backend/wine/regkeys.py` | Consult repository grant; no reviewed file header | Use Cage’s registry module. |
| `bottles/backend/wine/regsvr32.py` | Consult repository grant; no reviewed file header | Potential COM registration adapter after protected qualification. |
| `bottles/backend/wine/uninstaller.py` | Consult repository grant; no reviewed file header | Do not infer uninstall from `replaces`; use a verified removal operation when supported. |
| `bottles/backend/wine/winedbg.py` | Consult repository grant; no reviewed file header | No debugger machinery in the static analyzer. |
| `bottles/backend/managers/eagle.py` | Copyright 2026 Mirko Brombin; GPL-3.0-only header | Selected import hints adapted in `compat/eagle_hints.py`. |
| `bottles/backend/managers/eagle.yar` | Copyright 2026; explicit `GPL-3.0-only` header | Four engine rules translated in `compat/eagle_hints.py`, with bounded scanning and no YARA library dependency. |
| `bottles/backend/managers/eaglenative.py` | Copyright 2026; GPL-3.0-only header | Candidate external integration once native and data closure are approved. |
| `bottles/backend/managers/eagletracing.py` | Copyright 2025; GPL-3.0-only header | Candidate for optional adapter; manifest compatibility and event evidence are separate checks. |
| `bottles/backend/managers/intel.py` | Copyright 2026; GPL-3.0-only header | Python grant does not clear the Intel database or extracted content. |
| `bottles/tests/backend/manager/test_dependency_extraction.py`, `test_dependency_install.py`, `test_dependency_removal.py` | Test files in GPL repository; exact file grants required for copied tests | Use extraction, installation failure and removal scenarios for review; no copied tests. |
| `bottles/tests/backend/manager/test_versioning.py` | Same repository boundary | No reuse of mutable bottle history. |
| `bottles/tests/backend/manager/test_eagle_discovery.py`, `test_eagle_installer.py`, `test_eagle_manifest.py` | Same repository boundary; review fixture grants separately | Compare classification and evidence boundaries. |
| `bottles/tests/backend/manager/test_eagle_native.py`, `test_eagle_tracing.py`, `test_intel.py` | Same repository boundary | Compare integration contracts; mocks do not qualify provider events. |
| `data/eagle-intel.sqlite`, `data/eagle-intel-data-license.txt` | ProtonDB ODbL 1.0/DbCL 1.0, Winetricks LGPL-2.1-or-later and Bottles mappings | Hold database and extracted mappings. Notice calls for ProtonDB attribution and ODbL identification for public use; identify raw input revisions, generator, transform provenance and exact mappings grant. |
| `dependencies/README.md` and catalog definitions | Repository tree and README do not establish a repository-wide grant | Inspect independently; no redistribution of definitions, mappings, normalized exports or referenced installers. |

The lock compiler and Windows helper otherwise use Cage's existing execution
contract and documented Windows APIs. MSI ProductCode lookup, per-EXE version
restoration, COM exports and native DWORD receipts do not reuse the unheaded
Wine-wrapper files. The local manifest importer requires a separate reviewed
input and has no bundled catalog.

## Native and historical closures

The inspected upstream Experimental archive includes a shell/Python launcher,
statically linked x86-64 analysis components, PE32 and PE32+ debug helpers,
PEFILE/YARA notices, a provider manifest, and a copy of the mixed-rights Intel
database. `eagle/COPYING.md` supplies GPLv3 text, but the archive’s build
inventory records `dirty: true` at the tagged revision. Before redistributing,
verify the exact source differences, build scripts, Wine provider patches,
embedded static dependencies and terms, and source availability for that
binary closure. `share/eagle/sources.json` and `build.json` are useful leads.
At the tagged source, `eagle/build-analysis.sh` builds Intel separately against
SQLite, while `eagle/build-native.sh` copies the database unconditionally.
Removing only the data from an existing archive leaves a modified package
and does not establish provenance. A distributable data-free variant needs an
explicit build mode that omits the database **and** Intel packaging, supplies
an empty enrichment object to the analyzer or disables that interface, and
runs capabilities, static-only and provider probes against that exact variant.

Historical CFW fragments require separate origin checks. Trace these added
paths and their replacements to exact original CFW paths and grants:

| Cage commit | Historical file under `core/chocolatey/assets/` |
| --- | --- |
| `572a9c7` | `profile-20-chocolatey.ps1` |
| `86268e3` | `profile-30-cfw-winetricks.ps1` |
| `95feee3` | `profile-40-cfw-command-adapters.ps1` |
| `af077b1` | `install-profile-fragments.sh` |

For the currently packaged `seed-foundation.sh`,
`cfw-runtime-v1.0.7-wine-11.0.json`, and `foundations/` inputs, distinguish
original code, authorizations and source for the pinned carrier, and the right
to use or redistribute individual files from its prefix. Continue the
[historical CFW inventory](foundation-distribution-readiness.md#standalone-prepared-runtime-provenance).
The four historical profile paths are gone from the current archive source
inventory. The detached seed consumer still maps to archived producer outputs;
the producer source and independently licensed payloads remain subject to
their own authorization and corresponding-source reviews.

At the audited CFW head `20ca3d27e4ac7f0bb033492acd49ee3127ec0c3c`, the only
identified `COPYING` was under `EXTRAS/wget2/`. The review compared all 530
tracked text members at `784b8d2` against 56 CFW text blobs at that revision
and 21 in the original upstream default and old release snapshots
(`9e722a12b5181519fb24df96c5a00fce72db20a4` and
`aa843df9ad99b7e7d637f20a17a948062b89ad14`). It verified the downloaded
Git blob IDs and inspected the matching normalized spans; those spans
were only standard-library imports. This does not establish that translated
or renamed code could never be a derivative.

Review of the historically imported profiles confirmed substantially
matching implementations under CFW `compat/profile.d`. Those profiles, the
old bootstrap, finalizers, unpacking helpers and the assembly-inventory
binary were removed at `4596a54`. No specific surviving derivative needing
a new CFW grant was identified in the current source package. Today's
`seed-foundation.sh` began at `df82db9` as a Cage hash-checked
detached-archive consumer; `runtime_artifact.py` validates that detached
interface and does not embed the old scripts. The separately written
producer and the interface facts are listed in `foundations/framework/provenance.json`.
The former implementation, exact runtime bindings, and evidence remain in
history. Owner approval of the source inventory does not cover CFW `EXTRAS`,
its native installer, or detached prepared prefixes.

Candidate upstream contributions after owner approval: bounded exact CAB
selection and duplicate/path rejection tests; per-architecture WinRT/DWrite
probe assertions with zero-event failures; a reproducible, Intel-free Eagle
build mode. No request has been sent.

## Clarification drafts — unsent

- **Bottles catalog:** Which grant covers definitions at the pinned revision?
  Does it cover adaptation, normalized redistribution and dependency-name
  mappings? Are there per-entry exceptions, source/notice obligations, or
  contributions for which you cannot grant redistribution?
- **Intel:** What generator and exact source snapshots reproduce the shipped
  SQLite database? Which records come from Winetricks and the Bottles catalog?
  What permissions cover the mappings and which attribution and source
  deliverables accompany redistributed or publicly used results?
- **Native Eagle/Soda:** Where are the exact source changes and build input
  snapshots for the dirty-tag package, including the provider patches and
  static libraries? Which terms cover each native and Python component, and
  can the analyzer be built without shipping Intel data?
