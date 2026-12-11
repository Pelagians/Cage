# GPL-3.0-only licensing for Cage 1.0.0-beta.1

The owner approved `GPL-3.0-only` for the Cage 1.0 beta combined work. The
reviewed Bottles source grants version 3 exactly. This branch prepares the
transition with separately marked adaptations, root `COPYING`, beta metadata,
and a publication hold. The combined-work package expression is
`GPL-3.0-only`. The source package excludes the precompiled FEX guard and
ships separately attributed source/notice material. Previously distributed MIT
copies retain their terms. Preserve existing MIT notices and grants for
identifiable MIT portions even if the covered combination is distributed under
GPLv3. See the [upstream rights ledger](bottles-eagle-rights.md).
The initial WinForge scaffold (`bbef385`) predates the README's explicit MIT
statement at `7538ce4`. The reviewed history shows no root first-party MIT
text or copyright line. The exact declarations and provenance are in
[`LICENSES/HISTORICAL-MIT.md`](../../LICENSES/HISTORICAL-MIT.md); commit
authorship alone does not supply a new copyright notice.

## Coordinated approval change

Review the combined-work declaration against the final package inventory:

1. Retain the [verbatim GPL version 3 text](../../COPYING) and retain
   the historical MIT grants and applicable copyright notices in a
   dedicated license file; record the revision and scope of each grant.
2. Add `SPDX-License-Identifier: GPL-3.0-only` to cleared Cage and GPL-derived
   files as applicable. Keep the exact original identifiers for separate
   third-party files. For modifications to GPL-derived source, identify the
   upstream file/revision, retain the notices and state the changes and dates.
3. In `pyproject.toml`, use `version = "1.0.0b1"`, a PEP 639
   `license = "GPL-3.0-only"` expression for the approved distribution, and
   `license-files` covering `COPYING`, historical MIT grants and all applicable
   bundled notices. Require a PEP 639-capable setuptools in the build system
   (`>=77`), update `uv.lock`, and update the README and contribution policy.
4. Rebuild the wheel **from the sdist**. Verify `License-Expression` and each
   `License-File` against the installed payload and re-audit the corresponding
   source for each release artifact. Confirm license text is accessible without
   running Cage. Preserve packaging, scripts and exact build inputs needed to
   reproduce the shipped binaries as required by their licenses.

Keep the original copyright and license notices when using MIT, BSD, Apache,
LGPL or other separately licensed contributions.

Review the full history of source retained on the migration branch, including
human-authored and automation-assisted contributions, generated fixtures, and
any externally sourced pieces. Git commit authorship is an audit lead, not
proof of authority to relicense. Preserve evidence of contributors' grant or
of the underlying compatible license; get written confirmation when unclear.
Unresolved files and inherited upstream CFW code stay outside the GPL project
until review or clean-room replacement.

## Third-party boundaries

- Keep Cage's [Wine](../../runtime/vendor/wine-11.20-exit1/NOTICE.txt),
  [FEX](../../runtime/vendor/fex-2610-cage1/LICENSES.txt), and
  [SumatraPDF](../../recipes/assets/sumatrapdf-notices/SOURCE.txt) notices
  and source references. Review runtime packaging separately from Cage code.
- PowerShell and modern .NET ship their own component terms and notices;
  Chocolatey CLI declares Apache-2.0 with additional bundled components.
  Treat the Windows Synchro executables as separate vendor programs (their
  [upstream distribution lists GPL version 2](https://codeberg.org/Synchro/powershell-wrapper-for-wine/src/tag/v4.2.0/LICENSE)).
  Do not combine their source with GPLv3 Cage without verifying the precise
  grant and compatibility.
- Microsoft's .NET Framework, Windows updates and other native Windows DLLs
  have independent install/use and redistribution terms. None become GPL.
- Cage's license does not authorize publication of an installed prefix or
  a Windows application bundle containing these dependencies.

## Contribution policy

See [`CONTRIBUTING.md`](../../CONTRIBUTING.md). Contributors should attest
that they wrote the change or have the right to
submit it under the applicable project terms. For imported or adapted source,
provide its exact upstream revision, file path, license, notices and any
source obligations. Record assistance or external inputs relevant to
authorship review. Never include restricted binary inputs, generated Wine
prefixes, or upstream CFW source without documented permission. For
clean-room replacements, link the independently reviewed specification and
record how implementation authors were separated from restricted source.

See [the consolidation ledger](../cfw-consolidation.md) for current decisions.

## Approved source-package scope

The source-only beta package contains Cage source, its attributed [Bottles
adaptations](../../THIRD_PARTY_ACKNOWLEDGEMENTS.md), the Cage Windows service
helper **source**, reviewed patches and notices, and the existing CFW/Mono
bindings and producer code. The audit inventories all tracked files and
checks both archives member by member. The only packaged non-text container
is the generated Cage Chocolatey smoke `.nupkg`; it contains the three
committed text source files. Its source and rebuild script accompany the
sdist. Keep independent Chocolatey, Scoop, Wine and FEX notices alongside
their respective material.

The wheel is rebuilt from the sdist. The FEX guard remains in the developer
checkout for qualification, but is excluded from the Git export archive,
sdist and wheel. The pinned source lock, local patch, upstream notices and
rebuild script remain. An installed-wheel ARM64EC producer may supply the
exact rebuilt guard via `CAGE_FEX_TERMINATION_GUARD`; existing runtime
identities are unchanged. No Wine, prepared prefix, restricted installer,
Bottles catalog, native Eagle or Intel database ships in the source package.

The earlier MIT archive contained the compressed FEX guard; it is not the
approved source inventory. Do not use the beta sdist as the corresponding
source offer for a later separately distributed runtime. Review that actual
binary's source, build and notices closure independently.
