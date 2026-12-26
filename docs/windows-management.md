# Windows management qualification

## Production boundary

[Standalone PowerShell](ordered-compatibility.md#standalone-powershell) uses
the dependency lock. Mono and Framework use the same Synchro pins and
installer. Mono copies the PowerShell ZIP and sets machine PWSH_PATH.
Framework keeps its MSI, PATH registration and executable-specific CLR
policy. Chocolatey retains external hosting, source-XDT and Scoop. Existing
receipts are checked by their original seals. A new construction requires
the current producer identity.

WineBridge remains a disposable **qualification experiment**. There is no
bridge in the application, foundation, launcher or runtime. A normal launch
adds no management process, listening port, sandbox grant or Python package.
The shared Flatpak guard, lifecycle lock, per-generation state, migration,
recovery, signed policy and bounded same-user activation socket are unchanged.

## Reproduce

Use the Tests workflow's optional management input on a disposable amd64
Linux worker with rootless Podman. For a local run install the checkout and
`grpcio-tools==1.78.0` in a temporary virtual environment. From the checkout
run `python scripts/qualify-management.py wine bridge` or replace `bridge`
with `powershell`. Repeat for `wine-staging` and `soda`. No protected worker
or user prefix is needed. Only run the outer script.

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

The bridge probe also writes different HKLM values through Wine's PE32 view
and the bridge's default AMD64 view. It checks both after Wine restarts.
The released API cannot request a specific view. The probe compares all
imported values, checks the remaining typed values after Wine restarts,
and confirms that killing a known job removes both cmd and its Notepad child.

The [Rust executable release](https://github.com/bottlesdevs/bottles-next/releases/tag/winebridge-v0.0.0)
belongs to workspace `809d65e854cd49e56b84a81e8098b06c4a305692`.
It pairs [bridge d99e331](https://github.com/bottlesdevs/next-winebridge/tree/d99e3316ff66664215591bd2cb03978a87677a9e)
with [protocol 93040d1](https://github.com/bottlesdevs/next-proto/blob/93040d1b298e224dd599e021349c9ca195ae4931/proto/winebridge.proto).
The producer verifies archive, executable and protocol SHA-256 pins and
generates the Python client in scratch. The separately inspected workspace
`156152b` points to bridge `152563a` and protocol `358e052`, which include
running group events. Do not attach those bindings to the release.

The bridge binds an unauthenticated ephemeral TCP listener on loopback.
Its mutex and port file coordinate discovery. They authenticate neither
peer. The test gives the client and server their own network and process
namespaces, temporary home, fresh prefix, private display and read-only
inputs. No user files, application workload, competing prefixes or host
ports are shared. The probe checks the network namespace, excludes an
adjacent directory, rejects stale discovery and bounds RPCs, process waits
and the container lifetime. All state dies with the container. Neither
this check nor the Windows registry hive separates mutually untrusted
processes **inside** one instance. Wine's drive mappings can expose the
whole sandbox. Do not run the bridge in a shared application session.

## Upstream requirements and retained code

| Operation | Decision |
| --- | --- |
| Transport | Require an inherited private channel or authenticated, instance-bound transport with bounded shutdown before production use. Keep runtime admission outside the bridge. |
| Registry | Keep one regedit import for a structured batch and preserve explicit file imports. The release exposes individual typed values without an explicit WOW64 registry view, batches or subkey enumeration. Offline state inspection must work before Wine may run. |
| Fonts, DPI, DLLs | Keep missing-only font repairs and DPI state checks. WineBridge writes literal disabled and its parser lacks Cage's loader shorthands. Preserve verified DLL files and architecture checks, per-app policy and transient WINEDLLOVERRIDES. |
| Processes and services | The release lists processes and services and controls job IDs. Launch joins argument strings, returns a PID without a completion result and supplies no parent PID. Request correct Windows argv quoting, parent identity, bounded event streams and synchronous full DWORD exit status. Do not replace launch supervision. |
| Servicing | Retain windows_service.c for exact process results, scoped Windows version restoration, MSI install/remove and product-state queries, and COM registration/unregistration. Generic service control supplies none of these guarantees. Keep source verification, receipts, restart policy and promotion in Cage. |

The [third-party acknowledgements](../THIRD_PARTY_ACKNOWLEDGEMENTS.md) and
[distribution review](licensing/foundation-distribution-readiness.md) apply.
No public redistribution or upstream submission follows from this test.

## Measured scope

[Hosted run at 7243e3d](https://github.com/Pelagians/Cage/actions/runs/51864130037)
used separate disposable amd64 workers. One sample per cell, rounded.
Times include Wine startup where cold. The regedit batch ran twice in
one prefix. Bridge reads and writes used individual RPCs after discovery.

| Probe | Stable | Staging | Soda |
| --- | ---: | ---: | ---: |
| Bare wineboot and shutdown, s | 10.91 | 12.70 | 6.39 |
| Offline locked PowerShell build, s | 26.52 | 25.31 | 11.96 |
| PowerShell prefix, KiB | 1712612 | 1888460 | 634232 |
| Cold cmd, ms | 314 | 465 | 565 |
| Cold / warm regedit, 100 writes, ms | 314 / 64 | 414 / 114 | 515 / 114 |
| Cold bridge to first list, ms | 376 | 479 | 585 |
| Warm bridge, 100 reads / 100 writes, ms | 45 / 82 | 35 / 74 | 46 / 85 |
| Idle / after writes / stopped, processes | 4 / 14 / 4 | 4 / 12 / 4 | 4 / 12 / 4 |
| Same snapshots, summed RSS, MiB | 119 / 331 / 122 | 119 / 241 / 121 | 120 / 237 / 122 |

RSS includes the probe and counts shared pages repeatedly. The bare and
locked builds perform different work. No application speedup is inferred.
The producer can reuse one verified ZIP and two wrappers (104176 KiB
allocated locally). Each measured prefix includes a 251996 KiB PowerShell
tree before filesystem deduplication. The bridge adds zero shipped bytes.

Both wrappers and direct PowerShell passed profile, argument and exit
checks. The bridge read the 100 imported values, exercised typed writes,
deletion, a DLL override, service and drive queries and a disposable job,
then stopped. Forced interruption left discovery data that the probe refused.
Re-run protected foundation lifecycles with approved inputs before promoting
changed construction identities.

### Local ARM64 comparison

Fedora Asahi on M1, 16 KiB pages, enforcing SELinux, Wine 11.20 Staging
with FEX 2610, Flatpak 1.18.6 and a private Xvfb desktop. Both builds used
the same pinned Notepad++ x64 ZIP, runtime and test ID. One observation
per build. The baseline used producer umask `022`. The corrected exporter
used `077` to exercise the mode mismatch that previously stopped first launch.

| Signed local Flatpak | Baseline 0eaac24 | Corrected export |
| --- | ---: | ---: |
| Build including Wine prefix, s | 44.40 | 39.40 |
| Desktop launch to editor focus including first copy, s | 28.25 | 30.76 |
| Relaunch to editor focus after shutdown, s | 2.70 | 2.19 |
| Seed / installed app data after two saves, KiB | 2384616 / 2387888 | 2384616 / 2387888 |

Both saved and reopened a Unicode path and retained settings. AppImage
extraction, relocation and uninstall with retained data also passed.
The samples use different masks and do not establish a speedup.
These were direct desktop-entry tests, outside the Current stores.

In an isolated local producer, direct PowerShell and both Synchro binaries
passed the profile, argument and exit probes under FEX. This used explicit
wrapper paths. The x86-64 lock installer still requires AMD64 System32.
A second network namespace could not reach the live Rust bridge. The first
client successfully listed processes before and after that attempt.
This leaves same-instance authentication unresolved.
