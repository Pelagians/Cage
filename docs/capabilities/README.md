# Managed desktop capabilities

Cage uses `cage.app/v1` capability requests for managed local desktops. Required
capabilities must be granted for export and launch. See the
[recipe schema](recipe-extension.schema.json), [examples](examples/), and
[signed release guide](../trusted-releases.md).

## Capability and state contracts

- Strict v1 parsing and semantic normalization, preserving v0 parsing and launch
  paths. The supported subset is local desktop, filesystem folders, shared
  networking, X11, startup GPU access, Flatpak audio
  and All Devices.
  Known advanced capabilities report
  unsupported; malformed/unknown/removed fields reject. Required unsupported or
  denied capabilities block export/launch.
- `cage permissions plan RECIPE --format FORMAT`, `inspect APP --format FORMAT`,
  `bind APP REQUEST --format FORMAT --base BASE --path PATH`, and explicit
  `accept APP --format FORMAT --contract SHA256`. Binding replaces the request's
  location. Flatpak previews a native delta and adopts only a verified receipt,
  under the installation/state/authority locks. It never writes native
  overrides. Independent remaining grants and descendant holes are inspected;
  a conflicting union refuses exact replacement. Native folder unions outside
  the reviewed resolved requests refuse qualified launch; they remain untouched
  and must first be represented by a recipe request/binding.
- Canonical per-user/app-ID publisher authority in the existing release ledger,
  independent of `--cache-dir`, shared across formats. Native Flatpak ref and
  user installation identity are pinned. Publisher takeover, alternate cache
  registration, user/system conflicts and unverified retained data refuse.
  `--adopt-existing` verifies an exact v2 deployment/state; it cannot convert a
  v0/v1 prefix to a v2 identity. Use a fresh ID until such a transition qualifies.
- Signed `cage.release/v2` bindings and `cage.desktop-state/v2` compatibility.
  Exact active/previous release digests select packages, even when several
  permission-only releases share a prefix identity. Compatibility includes the
  app ID, seed, runtime closure/ABI, materializer ABI, launch/compatibility inputs
  and lifecycle profile. Publisher identity scopes these records through the
  mandatory canonical authority and signed release binding. Policy decisions,
  bindings, implementation hashes and temporary paths do not select a prefix.
  State-affecting transitions refuse pending a qualified migration. Existing
  v1 signed releases and records retain their original interpretation.

## Runtime boundaries

| Adapter | Implementation | Still needs native qualification |
| --- | --- | --- |
| OCI | Existing build/image resolution and generation lifecycle; emitted v1 capability contract; rootless Podman/crun, keep-id, dropped capabilities, no-new-privileges, explicit host-generated seccomp, private process/IPC namespaces and read-only image. No privileged fallback, SELinux disabling or mount relabeling. | Supplementary device group/LSM behavior, real USB enumeration/reconnect, and vendor application behavior. Generic Wine window/child, folder, network and isolation probes passed below. |
| Flatpak | Native finish metadata, private IPC, effective native permission inspection, pinned app/runtime commits. Host Cage's guard runs through pinned runtime Python before `/app` code and checks actual policy, runtime, app commit and host folder identities. Ordinary Cage launch never rewrites overrides. Direct raw v1 payload launch refuses; the installed host desktop entry routes through Cage. | Flatseal UI, native concurrent-edit integration, real Wine USB enumeration/reconnect, and managed desktop entry behavior. Native permission denial/rebinding and generic probes passed below. |
| AppImage | Cage verifies the package and inventory and uses SquashFS extraction or a managed read-only FUSE mount. The private ELF materializer verifies transforms and Bubblewrap mounts the runtime trees read-only at `/app` and `/run/cage/native` before execution. | Physical device group/LSM behavior and real USB enumeration/reconnect. The exact extraction and isolation results are below; see the [AppImage guide](../appimage-exports.md) for launch modes. |

All Devices exposes a live host device directory while shared memory remains
separate. OCI and AppImage add read-only sysfs and udev metadata. Flatpak uses its native All Devices surface; CI exposed USB sysfs but no `/run/udev/data`. Real Wine USB enumeration remains unqualified across all three formats. Shared
networking supplies the host event namespace for the first required-hotplug
combination. Host ACL/group/LSM authorization remains necessary. The existing
Harmony uaccess rules are reused by an explicit administrative helper with
modified-file preservation, shared owners and retained recovery copies. No
selected-device broker, portal bridge or world-writable device rule was added.

The initial managed launch gate requires Ubuntu 24.04, native x86_64, a regular
user, enabled AppArmor and local X11. Namespace authorization must be scoped to
host tools; `packaging/apparmor/cage-v1-userns.profile.in` is an administrative
example, not a policy automatically applied by Cage. The retained qualification
results below identify the format, compositor, and host policy actually tested.

Host desktop integration uses a canonical owned entry invoking host Cage. It
preserves modified/untracked desktop files and keeps the first installed format
as the desktop default when other formats are added. Other formats remain
available through `cage release run --format …`. Trust/desktop stores and host
Cage's installed code are protected from recipe filesystem grants.

## Mesa OpenGL on X11 and XWayland

For new local desktop v1 recipes, add `renderer: auto` under `execution` and
include this optional request alongside a required X11 display under
`permissions.requests`.

```yaml
- id: render
  kind: device-class
  class: gpu
  hotplug: startup-only
  required: false
  reason: Accelerate OpenGL drawing
```

Without an explicit renderer, legacy GPU requests stay unsupported. Changing
the contract requires fresh review. A mode alone never grants access. Avoid
combining GPU and All Devices. A required missing grant blocks launch.

- For a v0 bundle with local desktop mode, use
  `cage run BUNDLE --engine podman --graphics desktop --allow-gpu`.
  On x86-64 this requires Wine with XWayland and a
  [desktop update profile](../export-updates.md). ARM64EC already declares desktop mode.
  Add `--renderer hardware` to require acceleration or `--renderer software`
  to force LLVMpipe. Without the grant, explicit auto uses software. Legacy
  launches without either option keep their original behavior.
- For a new standalone v0 Flatpak, add `--allow-gpu` to `cage export flatpak`.
  For desktop packages set `CAGE_RENDERER=auto|hardware|software` for one
  launch. The override takes precedence over an opted-in recipe, subject to
  the effective grants. Standalone AppImages require existing explicit host
  access and opt into verification via this variable.
- Rootless local Podman maps readable and writable DRM render nodes only.
  Managed bubblewrap binds those nodes individually. Both omit the nodes
  in software mode unless the recipe independently requires the device.
  Host ACLs, supplementary groups and security policy
  still apply. Flatpak uses native DRI, which may expose more devices.
  Software selection leaves that permission intact. Test native denial with
  `flatpak run --nodevice=dri APP_ID`. Cage never edits native overrides.
- Auto tries native selection first when allowed. On failed initialization
  or software selection it verifies LLVMpipe before starting Wine. Hardware
  requires a direct accelerated Mesa GLX context. Each attempt has a
  10-second timeout. A failed application is never retried. Check DISPLAY,
  render-node permissions and matching Mesa drivers. Inspect the CLI result
  or set `CAGE_GRAPHICS_DIAGNOSTICS=1` for packaged launches. The observation
  covers GLX initialization. For application evidence also check WGL, e.g.
  with [the MinGW pixel test](../../tests/probes/graphics.c).

Physical evidence is limited to Asahi M1 and ARM64EC Wine with XWayland.
Managed desktop gates still apply. AppImages depend on compatible userspace
visible to their private loader. Managed AppImages lack a qualified driver
closure. Native Wayland and proprietary NVIDIA remain unqualified.

### Vulkan, DXVK and VKD3D-Proton

Add either module or both after installing the application. Omit `version`
to use the latest release qualified by your installed version of Cage.
GPU permissions and renderer selection remain separate.

```yaml
modules:
  - type: dxvk
  - type: vkd3d-proton
```

Resolution is offline. Cage records exact versions and checksums in the
build plan. Upgrading Cage can change the defaults for the next build.
Existing builds keep their installed DLLs. To pin either module, add a
quoted `version` to its entry. The [release catalog](../../core/modules/direct3d.json)
lists accepted pins for each module in order of qualification. Cage selects the
last entry by default. The [daily update workflow](../runtime-qualification.md#direct3d-releases)
proposes new defaults for review. An unsupported version fails validation.
If you specify only VKD3D-Proton, its DXGI comes from the default DXVK.
To lock both, include both modules with exact versions.

Run `cage components check PATH_TO_BUNDLE` to compare the exact components
in a build with the installed catalog. Use [app revisions and update
checks](../export-updates.md#app-revisions-and-component-checks) to inspect
installed packages or check for newly qualified releases online.

| Module | What Cage installs in the prefix |
| --- | --- |
| [DXVK](https://github.com/doitsujin/dxvk/releases) | Direct3D 8–11 via `d3d8`, `d3d9`, `d3d10core`, `d3d11` and `dxgi` |
| [VKD3D-Proton](https://github.com/HansKristian-Work/vkd3d-proton/releases) | Direct3D 12 via `d3d12` and `d3d12core`, plus DXVK's `dxgi` even when used alone |

The first module installs DXGI once per
architecture. A win64 prefix gets x64 DLLs in `system32` and x86 DLLs in
`syswow64`. A win32 prefix on an accepting Wine runtime gets only x86 DLLs
in `system32`. Desktop and ARM64EC targets require win64. Cage generates
native Wine overrides at launch. Remove competing `dll` operations, app-local
copies and raw `WINEDLLOVERRIDES`. Unrelated `compatibility.dllPolicy`
entries are preserved. Cage disables Wine’s Mono and Gecko setup prompts
and menu builder unless the recipe sets those DLL policies explicitly.

During a real build the host fetches the pinned upstream archives over HTTPS
on cache misses, even when the build sandbox has no network. VKD3D-Proton
requires `zstd` on the build host. Cage checks archive sizes and SHA-256,
then verifies the selected DLLs' hashes and PE architecture. Only those DLLs
are staged. The final prefix is checked before sealing. No upstream installer
runs and no launch-time download is needed. The build plan records the pins.
Use `--module-cache-dir DIR` to reuse `DIR/direct3d/<archive-sha256>` across
builds. The default is `$XDG_CACHE_HOME/cage/direct3d` or
`~/.cache/cage/direct3d`. A corrupt entry fails the build. Remove that
entry to fetch it again.

Use ordinary Wine OCI builds or eager `--target flatpak` and
`--target appimage` builds. Deferred desktop construction, dependency locks
and Chocolatey foundations do not support these modules. Rebuild the app
to change translators. No third-party DLLs ship in Cage itself. Review the
licenses before distributing a built app. See the
[probe recipe](../../tests/probes/direct3d_recipe.py) for a complete example.

New Wine OCI builds request the Vulkan loader and Mesa drivers. Existing
images retain their original contents. Rebuild the runtime and app bundle
to pick up missing drivers. Flatpak uses its GL extension and standalone
AppImages use a compatible host Vulkan stack. With a
[loader supporting driver filters](https://github.com/KhronosGroup/Vulkan-Loader/blob/main/docs/LoaderDriverInterface.md#driver-filtering),
software mode and software fallback select Mesa's Lavapipe manifests
(`lvp_icd*`). Hardware mode excludes those manifests. Successful native auto
keeps the loader's selection. These filters apply only to the launch.
They do not grant access or verify that the app's Vulkan requirements
are met. A missing or incompatible driver can still fail at device creation.
The GLX diagnostic covers OpenGL only.

Use `bash tests/smoke-direct3d.sh [runtime-image]` from an X11 session
with rootless Podman, i686 and x86_64 MinGW GCC and zstd. The test builds
a private bundle and runs without a GPU grant. Use its printed work directory
to repeat with `cage run dist/vulkanproof-1.0 --engine podman --graphics desktop
--network none --allow-gpu --renderer hardware` or build the same `proof.json`
for desktop export. [The Windows probe](../../tests/probes/direct3d.c) checks
the loaded D3D9 paths, PE machines and hashes in an x64 parent and x86
child. Each presents a blue pixel after readback. The parent also checks
red D3D11 and green D3D12 frames. Check the Vulkan device actually selected
by DXVK for each process, since D3D9 can mask the adapter name. Lavapipe
reports `llvmpipe`.

The AMD64 Flatpak mixed-width proof explicitly requests `flatpakMultiarchFor`
on its v0 AMD64 row. The publisher must independently pass `--multiarch-for`
with the same desktop ID at export. The signed shared publisher uses
`multiarch_for`. The grant affects the entire deployment. Neither a PE32
file nor a missing child launch can enable it automatically.
This covers device creation, clears, readback and presentation on the tested
drivers. It does not establish application compatibility or shader performance.

For a v1 recipe targeting only shared Flatpak with an approved UMU tool,
put `flatpakMultiarchFor` on the AMD64 row of `execution.runtimeTargets`.
Its value must match the application ID and the publisher's approval.
Omit it on ARM64. Both targets keep the same recipe and application revision.
This permission does not allow a portable payload to mix PE architectures.

## Tests and evidence

`tests/test_capability_contract.py`, `test_capability_delivery.py`,
`test_capability_exports.py` and `test_harmony_rules.py` exercise normalization,
authority/cache/native identity conflicts, native binding races, state reuse,
exact release pointers, signed version boundaries, permitted interpreter
rewrites, adapter construction and host-rule preservation. Synthetic payloads
and mocked host tools test source contracts; they do not qualify a runtime.

Run the reference projection and **production v1 parser** together with:

```sh
python scripts/check-capability-contract.py
```

The test-only checker needs `jsonschema`; production parsing uses the shared
stdlib normalizer and existing application validators. It retains the v0
application comparison and checks the removed fields and semantic negatives.

`tests/probes/capability_probe.py` and `capability_probe.c` provide shared Linux
and Windows filesystem/network/device observations. Host controls must prove
the denied canaries/endpoints exist. Use disposable folders and a dedicated
recoverable device. Linux synthetic null-device tests are not Wine USB tests;
Windows HID counts alone cannot prove a particular Harmony model works. Supply
controlled-device/reconnect evidence separately. Run the shared assertions with:

```sh
python scripts/check-capability-parity-evidence.py \
  docs/capabilities/examples/probe-devices.cage.yaml EVIDENCE_DIRECTORY --output parity.json
```

The directory contains `host.json` plus each format's `.linux.json` and
`.windows.json` probe reports. Host `controls` records independent readable
canaries, writable fixture, TCP/abstract endpoint and dedicated-device control
observations. Missing controls/probes/hardware yield **blocked**. A failed
observed assertion yields **failed**. This report qualifies neither the actual
application workflow nor synchronization.

The `capability-parity.yml` workflow runs source tests, reference validation,
Windows probe compilation and an opt-in native Bubblewrap component probe, then
an independent actual-runtime job. Both jobs keep AppArmor and its global
namespace restriction enabled and load scoped permission only for a disposable
test executable. Missing runtime observations and hardware gates remain blocked.
A component test alone does not qualify an adapter.

`scripts/test-capability-runtimes.py` builds one pinned Wine 11 desktop bundle,
exports real Flatpak and AppImage packages, and separately builds and exports a
digest-pinned OCI image. These local producer candidates run through the actual
host-managed adapters, including native Flatpak inspection/guard and AppImage
import/materialization. They bootstrap runtime evidence without inventing a
prequalified signed release. They do not test release installation authority.

For each format, a Windows x86_64 application creates an X11 window, runs the
Linux probe as a native child through Wine, and persists a counter in its active
prefix. Three launches cover shared networking/All Devices, denied optional
networking/devices, and replacement of a writable folder. The Linux and Windows
probes check read-only/read-write scope, unrelated and protected canaries,
network endpoints and the current Wine drive alias. Native observations also
check read-only package/runtime mounts, privilege/syscall boundaries, private
process/shared-memory views and synthetic device removal/reappearance.

Every run uses a fresh app ID, isolated XDG/Flatpak/container stores and disposable
folders. The first prefix is copied to a retained recovery fixture; later launches
must preserve its inventory hash and exact generation record while the active
counter advances. Only the test's owned synthetic null device, shared-memory
canary and sentinel process are cleaned up. No existing user prefix, native
override or recovery data is touched. The synthetic device is an owned alias of
`/dev/null`; it neither sends USB commands nor qualifies Harmony protocols,
physical reconnect or synchronization. The shared report deliberately keeps
those hardware cases blocked.

V2 release signing additionally requires successful, artifact-bound capability
cases and recorded native OS, tool, Wine and security-policy identities.
Container-userland, HTTP 403, blocked hardware and source-only results cannot
satisfy that gate. An application that requires physical synchronization
needs its own normal-window, login, device-detection, reconnect and end-to-end
hardware evidence. Broad USB permissions alone do not establish compatibility.

## Actual runtime CI result, 25 October 2026

The [complete x86_64 workflow passed](https://github.com/Pelagians/Cage/actions/runs/40181626183)
on exact source `a8104abb1268fcbf37d44e1ea7f9777abe0062f6`. The
[runtime CI receipt](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/capabilities/runtime-ci-evidence.json) binds source, package/image and
native ref identities, host/tools/policy, artifacts and retained evidence hashes.
It preserves the earlier source/component receipt as history.

| Adapter | Shared network/All Devices | Network/devices denied | Writable folder rebound | State/recovery |
| --- | --- | --- | --- | --- |
| OCI, rootless Podman/crun | Passed | Passed | Passed | Counter 1 → 2 → 3; same prefix and generation record; recovery hash preserved |
| Flatpak | Passed | Passed | Passed | Counter 1 → 2 → 3; same prefix and generation record; recovery hash preserved |
| AppImage, host Cage/Bubblewrap | Passed | Passed | Passed | Counter 1 → 2 → 3; same prefix and generation record; recovery hash preserved |

All nine scenarios executed a Windows x86_64 probe under Wine 11.0, observed its
normal X11 window, and ran its native Linux child in the same boundary. Positive
and negative observations cover read-only/read-write folders with Unicode/spaced
paths, Wine drive aliases, old-folder removal after rebinding, unrelated/protected
canaries, host TCP/abstract endpoints, immutable package/runtime mounts, dropped
capabilities, no-new-privileges, seccomp, and hidden host process/shared-memory
canaries. Owned synthetic null nodes exercised live removal and reappearance.

The tuple was Ubuntu 24.04.5 x86_64, kernel 6.17.0-1022-azure, X11/Xvfb,
Wine 11.0, Podman 4.9.3/crun 1.14.1, Flatpak 1.14.6 and Bubblewrap 0.9.0.
AppArmor stayed enabled and its global unprivileged namespace restriction stayed
at `1`. Source validation passed **689 tests and 265 subtests**, with one opt-in
component skipped in that suite; the dedicated namespace component passed
separately.

**Physical USB synchronization remains unqualified.** The shared observation
report passes baseline/filesystem/network for each format and keeps controlled
physical-device detection/reconnect blocked. No real Harmony hardware was used.
Flatpak's absent udev database is a recorded enumeration-surface difference whose
adequacy for actual Wine/Harmony detection still needs hardware evidence. HID
counts and synthetic node tests cannot qualify USB protocols, target selection,
login, synchronization or every Harmony model. These producer-candidate launches
also do not qualify signed release installation/adoption or every acceptance
specification. No vendor application release was issued.

## Other retained evidence

- [Source and component run 40171367024](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/capabilities/ci-evidence.json): parser, Windows
  probe compilation, and the namespace component passed; all runtime adapter
  cases were blocked in that report.
- [Local ARM evidence](https://github.com/Pelagians/Cage/blob/f00405ef0aa05f4abeea6fe7631bf5af909d4bb8/docs/capabilities/local-evidence.json): the native Bubblewrap component
  passed. Python 3.14.8/zlib-ng recompression differed for the Chocolatey
  smoke fixture while decompressed members matched the baseline.
- [Installed release qualification](installed-release-qualification.md): exact
  signed install, policy updates, rollback, recovery, and adoption are tested
  separately. The signed fixture does not qualify physical USB devices.

## Flatpak audio

Request `{"id":"sound","kind":"audio","access":"playback-and-capture","required":false,"reason":"Game sound. The socket also allows microphone access."}`.
Flatpak exposes both capabilities through `--socket=pulseaudio`. A playback-only
or capture-only request cannot grant this socket. A standalone v0 export needs
explicit `--allow-audio`. Old grants do not opt in. Rebuild old ARM64EC
bundles with the matching Wine drivers before enabling audio.

Shared Wine builds run setup in the restricted installer sandbox. UMU needs
the spawn portal during setup, so it omits optional audio and rejects required
audio. No host sound device grant is needed.

Managed v2 releases granting this socket require a passed `cases.audio`
with evidence for both playback and capture. The parity checker reads
`audio.playback` and `audio.capture` from Linux and Windows observations
and from independent host controls. Run both standalone capability probes
with the optional final argument `--audio` only on an isolated test server
with a synthetic sink and monitor source. Bound each invocation with a
timeout and repeat outside the sandbox for the host controls. Linux uses
libpulse-simple and Windows uses WinMM. Each transfers 20 ms of stereo
PCM and discards the captured samples. Neither probe opens audio by default.
Missing observations block qualification. A denied or unsupported request
supplies no grant. Legacy approvals for inert requests remain inert.

## XWayland display defaults

An eager desktop recipe can supply `desktop.dpi` (96–384) and one optional
resolution target. Choose the target the application reads at startup.

- `desktop.resolutionRegistry` writes width and height DWORDs under a Software
  `key` with distinct `width` and `height` value names.
- `desktop.resolutionArgs` adds arguments after static `launch.args` and
  before documents. Use both literal placeholders `{width}` and `{height}`.
  Each list item stays one argument. Cage never expands ordinary launch
  arguments or passes the list through a shell.
- `desktop.resolutionIni` updates two existing decimal values in one section
  of a private C: drive INI file. Supply the file with the application or a
  `files` module. Use ASCII section and key names and ASCII-compatible text
  up to 1 MiB. Matching ignores case. Cage preserves other bytes and skips
  unchanged writes. Missing or duplicate settings and links stop launch.

These are alternative fragments for the `desktop` block.

```yaml
resolutionArgs:
  args: ["-screen-width", "{width}", "-screen-height", "{height}"]
  modes: [[1280, 720], [1600, 900], [1280, 960]]
```

```yaml
resolutionIni:
  path: C:/Game/game.ini
  section: Video
  width: ResX
  height: ResY
  modes: [[1280, 720], [1600, 900], [1280, 960]]
```

Each target accepts the same optional `modes` list. Each pair contains a width
and height in pixels (integers from 1 to 65535). On every launch Cage excludes
sizes larger than the primary monitor in either dimension, chooses the closest
width-to-height ratio and breaks ties by pixel count, largest first. If nothing
fits, launch stops before changing display values. Omitting the list uses the
monitor's reported size. The application or Wine handles fullscreen scaling.

Use `--cage-display-info` to see `monitorSize` and `resolution` for a configured
target and compare the recipe, host, active prefix and effective DPI. An
explicit `--cage-dpi auto` selects host scaling on restart, even with a recipe
default. `preserve` leaves the prefix DPI in place. An existing custom Wine
value takes precedence over defaults.
