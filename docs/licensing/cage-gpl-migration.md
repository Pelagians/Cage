# Proposed GPL-3.0-or-later licensing

The active Cage README and package metadata declare MIT. This draft does not
change that declaration. GPL-3.0-or-later is proposed for the maintainable
project once the contributor-rights and third-party review is complete.
Previously distributed MIT copies retain their terms. The
[full GPL version 3 text](GPL-3.0.txt) is provided here for review. Once
approved, add that verbatim at the project root
and apply `SPDX-License-Identifier: GPL-3.0-or-later` only to cleared files.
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

## Proposed contribution policy

Contributors should attest that they wrote the change or have the right to
submit it under the applicable project terms. For imported or adapted source,
provide its exact upstream revision, file path, license, notices and any
source obligations. Record assistance or external inputs relevant to
authorship review. Never include restricted binary inputs, generated Wine
prefixes, or upstream CFW source without documented permission. For
clean-room replacements, link the independently reviewed specification and
record how implementation authors were separated from restricted source.

See [the consolidation ledger](../cfw-consolidation.md) for current decisions.
