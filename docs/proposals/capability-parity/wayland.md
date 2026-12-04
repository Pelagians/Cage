# Native Wine Wayland candidate

The v1 recipe can explicitly select native Wayland for the pinned native x86_64
Wine 11.0 candidate. X11/XWayland remains the existing default. The legacy v0
Flatpak/AppImage desktop adapters also accept the exact pinned native aarch64
Wine ARM64EC 11.20/FEX candidate. This does not enable ARM v1 capability parity
or ARM OCI Wayland. Other Wine providers and versions report the request as
unsupported. Desktop packaging and payload startup inspect the actual selected
Wine driver modules before prefix setup.

Use both existing fields together:

```yaml
runtime:
  provider: wine
  version: '11.0'
  wineGraphics: wayland
permissions:
  requests:
    - id: window
      kind: display
      backend: wayland
      required: true
      reason: Open a native Wayland window
```

The other required application/permission fields are unchanged. An incompatible
or unavailable backend refuses rather than automatically granting X11 access.
Existing X11 defaults and runtime identities remain unchanged.

Flatpak emits `--socket=wayland`; Flatseal sees the native permission. Effective
native X11 or other unexpected socket grants refuse managed launch and remain
untouched. OCI and AppImage bind only the selected owned compositor socket into
a private runtime directory, never the whole host `XDG_RUNTIME_DIR`. Socket
identity is rechecked before launching. Inherited X11 variables and the
inherited-socket descriptor mechanism are excluded from native Wayland execution.
AppImage includes the Wayland/xkb libraries in its immutable private closure.

Wayland has its own graphics/runtime identity. Changing an existing X11
installation to Wayland is a state-affecting transition: existing prefixes and
recovery runtimes are retained, and an unqualified transition refuses. Initially
use a fresh application ID/state. There is no implicit prefix migration or
native permission rewrite.

For the legacy state manager only, a producer may propose an exact
`runtimeMigrations` edge with `displayBackend: wayland`. It binds the original
complete identity and the candidate runtime digest, retains the application
version, architecture, adapter and data selections, and imports settings and
documents into a fresh candidate seed. It retains the original generation and
runtime. Ordinary launch still refuses the switch; v2 state transitions remain
unqualified. Signing requires matching native driver/window evidence in
addition to migration, relaunch and rollback evidence. A local unsigned trial
does not qualify a signed installed release.

## Evidence boundaries

The current ARM hosted workflow, `arm-wayland-desktop.yml`, prepares a
job-local store and tests the pinned Notepad++ 8.8.8 x64 archive on the pinned
Wine ARM64EC 11.20/FEX target. It uses a software-rendered Weston compositor
nested inside the worker's Xvfb display for scripted editor interaction.
Only Weston and the test controller use that outer display during native
Wayland sessions. The Flatpak is sandboxed; the v0 AppImage intentionally uses
the existing explicit host-access contract. The session records include actual
driver load traces, compositor-side title and buffer operations, document
hashes, launch/exit results, exact export receipts, migration and rollback
identities, and warm-cache/tamper results. An absent, failed or incomplete job
does not qualify any of those behaviors or replace physical Asahi evidence.

The `runtime-wayland` x86_64 CI job builds real OCI, Flatpak and AppImage exports,
then runs the existing filesystem/network/device-denial/rebinding and prefix
preservation probes using headless Weston with its software renderer. Build-time
Wine setup retains its disposable Xvfb path; application execution gets no X11
filesystem socket binding, cookie or display environment. A separately accepted
shared-network grant retains its documented IP/abstract-socket scope; display
selection does not narrow that independent permission. The Windows process must report that
`winewayland.drv` is loaded and `winex11.drv` is absent. Its protocol log must show
the named Wayland surface and buffer attachment; a native child separately
checks that X11 sockets/environment are absent and the granted runtime directory
is owned by the application user with mode 0700. OCI uses Podman's tmpfs-specific
ownership handling; it does not change ownership of any bound host path. All existing normal-exit,
isolation, state-counter and retained-recovery assertions remain mandatory.

Adding the job is not a qualification pass. Read the exact commit's
`v1-actual-wayland-parity-*` artifact. Source tests, native compositor behavior,
signed installed-release lifecycle and real application compatibility are
separate gates. The signed installed-release harness remains X11-only in this
stage; Wayland release signing additionally requires matching host/display
evidence and cannot consume the earlier X11 proof. Input/clipboard, GPU/3D,
physical compositor/monitor behavior, ARM/Asahi, MyHarmony login and physical USB
synchronization remain unqualified by this probe.

### Local Asahi evidence

On October 26, 2026, the Notepad++ 8.8.9 candidate ran on aarch64 Fedora Asahi
Remix (16 KiB pages, GNOME Wayland). Two AppImage launches saved edits and
relaunched the same generation. An installed Flatpak candidate completed an
update and relaunch against cloned state, with separate GUI save probes in the
same namespace and generation. Both recorded the native Wayland driver, a named
surface and buffer attachment, and no loaded X11 driver. The prior generations
were retained. The tested AppImage's SHA-256 was
`c0f168a5df4af9bb7cb1da13e9c81e6d779b7132872a3ffd3a2ae325e1a37c30`.

The live AppImage migration trial was interrupted before launch, and the live
Flatpak trial did not identify the exact running instance. These local trials
leave signed installed release qualification open. The original intermittent
ARM AppImage shutdown failure remains unresolved.
