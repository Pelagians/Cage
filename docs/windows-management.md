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
