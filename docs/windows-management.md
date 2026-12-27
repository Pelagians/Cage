# Windows management qualification

## Production boundary

[Standalone PowerShell](ordered-compatibility.md#standalone-powershell) uses
the dependency lock. Mono and Framework use the same Synchro pins and
installer. Mono copies the PowerShell ZIP and sets machine PWSH_PATH.
Framework keeps its MSI, PATH registration and executable-specific CLR
policy. Chocolatey retains external hosting, source-XDT and Scoop. Existing
receipts are checked by their original seals. A new construction requires
the current producer identity.

## Reproduce

Use the Tests workflow's optional management input on a disposable amd64
Linux worker with rootless Podman. For a local run, install the checkout in
a temporary virtual environment. Run
`python scripts/qualify-management.py wine powershell` from the checkout.
Repeat for `wine-staging` and `soda`.

The optional matrix runs `python scripts/qualify-management.py wine mono`
for OCI and `xvfb-run -a python scripts/qualify-management.py wine native-mono`
for the pinned Flatpak SDK. Each builds the source-XDT package and the
Stable Mono producer from public originals in an empty directory. Acquisition ends before the offline
producer runs. Its own probes cover PE32 and AMD64, Chocolatey install,
upgrade and uninstall, failed scripts, external PowerShell, shim cleanup,
source XDT and Wine shutdown. The job exports no prefix or vendor inputs.
Neither run transfers a private seed or exercises a graphical software
center. Protected builds, retained seals and native Framework media stay
separate. Keep the four Chocolatey template files byte-stable. Their hashes
are part of signed desktop operations even when the rendered shell matches.

The [third-party acknowledgements](../THIRD_PARTY_ACKNOWLEDGEMENTS.md) and
[distribution review](licensing/foundation-distribution-readiness.md) apply.
No public redistribution or upstream submission follows from this test.

## Measured scope

[Hosted run at 7243e3d](https://github.com/Pelagians/Cage/actions/runs/51864130037)
used separate disposable amd64 workers. One sample per cell, rounded.

| Probe | Stable | Staging | Soda |
| --- | ---: | ---: | ---: |
| Offline locked PowerShell build, s | 26.52 | 25.31 | 11.96 |
| PowerShell prefix, KiB | 1712612 | 1888460 | 634232 |


The producer can reuse one verified ZIP and two wrappers (104176 KiB
allocated locally). Each measured prefix includes a 251996 KiB PowerShell
tree before filesystem deduplication. Both wrappers and direct PowerShell
passed profile, argument and exit checks. Re-run protected foundation
lifecycles with approved inputs before promoting changed construction identities.

### Local ARM64 qualification

On Fedora Asahi M1 (16 KiB pages, enforcing SELinux, Wine Staging 11.20,
FEX 2610, Flatpak 1.18.6, Xvfb), the corrected export launched Notepad++
x64 with producer umask `077`, which previously blocked first launch.
Both it and the `022` baseline reopened a Unicode path and retained settings.
AppImage extraction, relocation and uninstall with retained data passed.
These direct desktop-entry checks establish neither store coverage nor a speedup.

In an isolated local producer, direct PowerShell and both Synchro binaries
passed the profile, argument and exit probes under FEX. This used explicit
wrapper paths. The x86-64 lock installer still requires AMD64 System32.
