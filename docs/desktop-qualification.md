# Desktop export qualification

## AppImage private runtime qualification — 2026-10-24

New exports bundle glibc **2.44** and its matching loader from the pinned
Freedesktop platform. The old host-glibc requirement below applies only to the
historical packages in that snapshot. New exports do not require host glibc 2.43.

[Desktop AppImage proof 40162107434](https://github.com/Pelagians/Cage/actions/runs/40162107434)
passed on both **x86_64 and aarch64**, using exporter implementation revision
`a4eb04c9f6e2e58fa4b544e41323f1e1610b143b`. Each architecture passed the full
Python suite: **609 passed, 29 skipped, 233 subtests passed**. Each actual
Notepad++ AppImage then passed save, close, relaunch, second save, persistent
state identity, and relocation to a filename containing spaces and Unicode in:

- Pinned Ubuntu 22.04 userland, explicitly asserting **host glibc 2.35**.
- The existing pinned contemporary Ubuntu consumer.
- Fedora 44.

All consumers lacked installed Wine and Python. Live process maps verified that
Wine, its native children, and wineserver loaded `usr/lib/cage-native/libc.so.6`.
The unchanged shared exporter handles these applications and architectures;
there is no Harmony-specific loader path. A native ELF regression additionally
checks a library canonicalizing its own path and re-executing a neighboring
binary after package relocation, including paths with spaces and Unicode.

[MyHarmony runtime proof 40162463198](https://github.com/Pelagians/Cage/actions/runs/40162463198)
rebuilt MyHarmony 1.0.308 at revision `f5deedeeebfa37deb9f97f5cd80d5b84563f4a4f`
using that same exporter. Native startup, private-libc process maps, relaunch,
package relocation, and retained user-file/state identity passed on Ubuntu
22.04/glibc 2.35 and Fedora 44. The rebuilt x86_64 package is **248,330,744 bytes**
with SHA-256
`1a240fd6525083c2aea6b734dd0af73d32106aaeda248302d4b9832c02267d97`. Logitech's discovery endpoint independently
returned **HTTP 403** from CI. The test records `runtime-passed-service-blocked`
and `onlineInterfaceRendered: false`; this is not an online login qualification.
Without an independently supplied HTTP 403 probe, a service-error dialog still
fails the test. Physical USB detection and synchronization remain unqualified.

These are clean consumer **userland** tests using the runner's kernel and X11
server, not booted Pop!_OS or physical-device qualification. Producer tools
include `patchelf`; consumers do not need it. See
[the shared runtime layout](appimage-exports.md) for the temporary native ELF tree,
matching libc/loader, source receipts, and host graphics boundary.

## Historical host-glibc snapshot


This qualifies pinned Notepad++ 8.8.8, using the existing x86 Wine 11.0 and ARM
Wine 11.20/FEX 2610 targets. It does not establish general Windows application,
GPU, CFW, or ARM hardware compatibility. The recipe files are shared with the
Flatpak and container builds; no AppImage-specific application recipe was added.

## Qualified artifacts and inputs

The local ARM package is `dist/notepadplusplus-8.8.8-aarch64.AppImage`:

- Bytes: `548604424`.
- SHA-256: `623c14a184cda362c6ab8b57cdb37ed5b911f8ac5ad909f90d6c41865f8e11a7`.
- Seed identity: `0608a39809ebae006b5200961b1aa07e1c9ccfafaf5e8b29ea90cc937658f4b9`.
- AppImage tools/profile identity: `a9802cab6aaa8aa24f956fbd18269a3d4f89bf64bc6b687b4cf4a6b5b61fd23e`.

The package includes the shared launcher, pinned standalone Python, native Wine
and FEX, selected native dependencies, pinned X11 keyboard/locale data, font data,
license notices, the application manifest and the sealed prefix seed. Platform
absolute data links are resolved inside the pinned platform, not on the producer
host. Wine's `/app` aliases become contained relative links. The AppImage-only
profile excludes the unqualified FFmpeg-backed Unix DMO module and records the
original bytes when present. Existing Flatpak/container payloads are unchanged.

Qualified implementation and GUI-driver revision:
`f544a9ebc532479df9c99e992ce330ae9ec7d0de`.

- [Native ARM and x86 AppImage proof](https://github.com/Pelagians/Cage/actions/runs/39403225349): both jobs passed.
- [Existing x86 Flatpak proof](https://github.com/Pelagians/Cage/actions/runs/39403225508): passed.
- [Existing ARM container and installed Flatpak proof](https://github.com/Pelagians/Cage/actions/runs/39403225427): passed.

Each native CI job passed the full Python suite (**466 tests and 173 subtests**).
The AppImage jobs exercised actual save/relaunch in clean Ubuntu and Fedora
consumers that have neither host-installed Wine nor Python. The packaged
interpreter and Wine run inside the consumer; the GUI driver remains outside it.

The delivered x86 package is `dist/notepadplusplus-8.8.8-x86_64.AppImage`,
`193747448` bytes, with SHA-256
`d6eef0aca077a04c764497d051dd13fa385baba811f2c46c825b3f3c2639b081`.
It was built on native x86 CI at the qualified revision. Downloaded native
artifacts and receipts are retained under `.cage/appimage-ci-qualified-{x86,arm}/`;
their hashes were checked against export receipts.

The local ARM package was assembled at `713d43ab54764650cd02192b11d42dda7b0edc40`.
All shipping exporter/runtime source files are byte-identical to the qualified
revision, which subsequently corrected only GUI test input. The local ARM
package was exercised with those corrected drivers. Native CI prefix builds
have their own seed identities, so its ARM artifact need not be byte-identical
to the local Asahi package.

A consolidated receipt and selected evidence are in ignored
`dist/appimage-qualified/qualification.json`. Source file hashes, delivered
package hashes, seeds, runtime targets and CI identities are recorded there.

## Real workflow coverage

| Architecture / kernel | Environment | Checked workflow |
| --- | --- | --- |
| ARM64 / 16 KB | Physical Fedora Asahi, private authenticated X11 desktop, FUSE | Menu installation, Unicode file, edit/save/close, zoom setting, package relocation, relaunch/second save, unchanged package, uninstall retaining state |
| ARM64 / 16 KB | Same host, extraction fallback with private disk-backed scratch | Same complete application and integration workflow |
| ARM64 / 16 KB | Clean Ubuntu 26.04 consumer on the Asahi kernel | No installed Wine/Python, actual saved text, close, reopen, second save, same prefix generation |
| ARM64 / 4 KB | Native ARM CI, Ubuntu 26.04 and Fedora 44 consumers | Native ARM package launch, actual saved text, close, reopen, second save, same prefix generation |
| x86_64 / 4 KB | Native x86 CI, Ubuntu 26.04 and Fedora 44 consumers | Native x86 package launch and the same save/relaunch workflow |

Consumer container tests qualify userspace dependency portability and actual
application behavior on the host kernel. They are **not booted Ubuntu/Fedora
hardware tests**. The physical Asahi result is recorded separately. The test
containers impose their own offline policy; that does not make the AppImage
itself a sandbox.

Local current-driver receipts, logs, selected screenshots and state are under
`dist/appimage-evidence/asahi-qualified-{fuse,extract}/` and
`dist/appimage-evidence/ubuntu-qualified/`. The source package hash was verified
after actual use, settings and prefix-generation records survived relaunch, and
menu removal retained the user state and saved documents.

## Regression and failure cases

The subsequent GUI driver revision explicitly focuses the loaded editor before
sending Ctrl+A. A retained x86 Flatpak failure screenshot showed that its first
select-all arrived before editor focus: the application correctly saved the new
line above the original document, instead of replacing the text as the test
intended. The assertion was not relaxed. The focus correction applies to all
Notepad++ GUI proofs; the updated x86 Flatpak and ARM container/Flatpak
workflows passed. The existing immutable ARM container also passed a local
Asahi save/relaunch/settings/seed-integrity check with the current Cage CLI.

The AppImage runtime's extraction fallback exceeded this machine's small tmpfs
in an early test, leaving a partial extraction. The working fallback uses a
private disk-backed directory. Upstream extraction caches can remain after
process exit; the test drivers clean only their own scratch directories. User
state, documents, receipts and screenshots are retained. FUSE avoids that
extraction overhead.

CFW was not modified; its existing **49 Python tests passed**. Existing container
and hosted contracts remain covered by Cage's regression suite. ARM hosted
Selkies/CFW support remains outside this AppImage milestone.

## Remaining limits

Both architectures require glibc **2.43 or newer**, X11/XWayland and either FUSE
or sufficient executable disk-backed scratch space. ARM qualifies 4 KB and
16 KB kernels only. AppImage export explicitly accepts ordinary user filesystem
and network access via `--allow-host-access`; it cannot enforce the recipe's
offline container/Flatpak policy.

Automatic application updates, state migration/rollback, MIME defaults, native
Wayland, broad audio/video/printing/IME/GPU support, CFW, arbitrary installers,
older glibc, ARM32 and macOS remain unqualified. Artifacts are unsigned local/CI
proofs; no public package or container release was performed. See
[usage and architecture](appimage-exports.md).

## Flatpak X11 proof — 2026-10-20

Phases 1 and 2 passed their first application workflow proof at source revision
`413f6977100c09c8974a0e67045fbf2f4ea8f8f5` on branch
`codex/flatpak-desktop-poc`.
[Successful CI run](https://github.com/Pelagians/Cage/actions/runs/39382878395).
Subsequent documentation-only changes do not change this tested source snapshot.

### Exact inputs and output

| Component | Identity |
| --- | --- |
| Application | Notepad++ 8.8.8 portable x64 |
| Source ZIP SHA-256 | `b8bc370b76653c194caf32450056030be580b9fa97348fb31b2e2e61ee8d2393` |
| Wine | `wine-11.0`, public `org.winehq.Wine` stable Flatpak base |
| Wine base commit | `2b7feee9cd37329c1fecd0c45960b0634cd0e684a3f1fd895df8771612ed2865` |
| Shared platform | `org.freedesktop.Platform/x86_64/26.08` |
| Installed platform commit | `92659297ffdb4f9f14dd1562bd919b48160b0dc42c99653dcfc0688096af41df` |
| Installed app commit | `31c9618efe6f6b43ca9ae107123b409b6363fdf42fcdcc3b27fe7d77743a518e` |
| Exported file SHA-256 | `f8bff55e6f38eeceaaf1e77c0aba31fb0a389d86bcb540292847d6ffcdfcc048` |
| Exported file size | 85,937,776 bytes |
| Seed inventory digest | `37aeeb4cf3e13290edb66b8a0e4abc6f90035a61e3248c54d3b0fbb0661e28c3` |
| Normalized manifest digest | `501fa6a835446d7123b032d7f60a5e65669b05713e51d3e3ccc23c347a9079be` |
| Test desktop | Ubuntu 24.04 x86_64 CI, Xvfb/Openbox, Flatpak 1.14.6 |

The build runtime lock also pins the SDK commit and links the Wine base's build
source, including dependency recipes. The package retains the base payload and
application notices; it records application sources and runtime source references
under `/app/share/cage/<app-id>/component-sources.json`. This is a local unsigned
POC, not a public release or a completed corresponding-source distribution.

### Observed acceptance results

- Full Cage suite: **447 tests and 173 subtests passed** on x86_64.
- A separate, initially empty consumer Flatpak store installed the `.flatpak`
  directly. Flatpak resolved the platform and its normal graphics/codec
  extensions automatically. No Wine application or SDK was installed in that
  store; neither host Wine nor the Cage CLI was available. No container engine
  was invoked by the desktop build, export or application.
- The installed desktop entry launched the real application with
  `Documents/Cage/Desktop proof café.txt`, covering spaces and a Unicode path.
- GUI input replaced the document and saved the exact expected contents. The
  test selected View → Zoom → Zoom In, closed the application and waited for
  the prefix's Wine services to stop.
- The same desktop entry relaunched the saved document. GUI input appended
  `Relaunch verified` and saved again; the complete file contained both the
  original edited text and the appended line.
- Zoom persisted as `1` through both closes in the active Windows user's
  `AppData/Roaming/Notepad++/config.xml`. The state receipt stayed identical;
  the prefix was not reinitialized.
- The installed package commit stayed identical, and the helper verified the
  complete immutable seed inventory after both launches.
- Recorded permissions grant X11, IPC and `xdg-documents/Cage:create`; no network
  or broad home/host filesystem permission is present.

Unit tests separately exercise tampered payloads, unsafe links/special files,
runtime mismatches, source archive binding, interrupted initialization and
receipt recovery, concurrent first use, a rejected second active launch and
rejection by container/OCI/Kubernetes paths. They do not substitute for the real
GUI proof above.

### Retained evidence and limits

The successful workflow artifact is
`desktop-flatpak-poc-413f6977100c09c8974a0e67045fbf2f4ea8f8f5`.
A downloaded copy is retained locally in ignored `dist/qualified-flatpak/`:
the package, export receipt, build metadata, logs, screenshots and
`desktop-evidence/functional-test.json`. Its package SHA-256 was checked against
the export receipt after download. GitHub's artifact retention is 14 days; the
local copy has no such workflow expiration.

This qualifies one offline, single-entrypoint application under automated X11.
The ARM64 development host did not run this x86_64 package. Cross-user identity
changes, physical GPUs, native Wayland, GNOME/KDE file choosers, host clipboard,
printing, audio and other distributions/applications need separate qualification.
The initial host clipboard probe could not read a Wine-owned selection; the
accepted proof uses a second real edit/save instead.
