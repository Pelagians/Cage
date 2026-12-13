# GPL-3.0-only licensing for Cage 1.0.0-beta.1

The owner confirmed authority to relicense Cage's original code, approved
the audited source inventory, and approved `GPL-3.0-only` as Cage's sole
project license. The source package carries [COPYING](../../COPYING) and
applicable third-party notices. The reviewed Bottles adaptations are
GPL-3.0-only; other included components retain their original terms and
obligations. See the [upstream rights ledger](bottles-eagle-rights.md).
Beta publication and independent binary redistribution require separate approval.

## Source package verification

`pyproject.toml` declares `GPL-3.0-only` via PEP 639 and lists the GPL text,
attribution, and bundled third-party notices. Rebuild the wheel from the sdist
and verify `License-Expression`, `License-File`, and archive contents before
publication. Preserve applicable upstream copyright notices, SPDX identifiers,
modification notices, and source and build inputs needed to meet corresponding-
source obligations. No unresolved surviving CFW derivative was identified.

License headers on Cage's original Mono shim adapter and probes are part of
the source fingerprint for new foundation builds. Existing published
identities, receipts, and qualification records remain bound to the sources
that produced them.

## Third-party boundaries

- Keep Cage's [Wine](../../runtime/vendor/wine-11.20-exit1/NOTICE.txt),
  [FEX](../../runtime/vendor/fex-2610-cage1/LICENSES.txt) notices and source
  references. The [archived SumatraPDF source and notices](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/recipes/assets/sumatrapdf-notices/SOURCE.txt)
  still apply to any retained package that incorporates those components.
  Review runtime packaging separately from Cage code.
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

See [the consolidation ledger](foundation-distribution-readiness.md) for current decisions.

## Approved source-package scope

The source-only beta package contains Cage source, its attributed [Bottles
adaptations](../../THIRD_PARTY_ACKNOWLEDGEMENTS.md), the Cage Windows service
helper **source**, reviewed patches and notices, and Cage foundation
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

The beta sdist does not satisfy a separately distributed runtime's
corresponding-source obligations. Review the exact binary's source, build,
and notices closure before redistributing it.
