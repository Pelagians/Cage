# Native ARM64 Wine/FEX

Cage has an explicit experimental `wine-arm64ec` runtime for Linux ARM64 hosts,
including Fedora Asahi Remix with 16 KB pages. It combines native ARM64 Wine
11.20 with FEX 2610 Windows translation modules. The first qualified application
is the same pinned x64 Notepad++ 8.8.8 portable archive used by the x86_64 proof.
This does not qualify arbitrary Windows applications.

Wine implements Windows APIs; FEX translates the application's x86/x64 code.
The Linux Wine loader and shared libraries remain ARM64. No Linux x86 rootfs,
host FEX installation, binfmt registration, KVM or muvm is needed for this case.
Applications with incompatible page-size assumptions may still require a
different execution target; Cage does not silently launch a VM as a fallback.

## Runtime and recipe

`runtime/wine-arm64ec-11.20-fex-2610.json` pins the exact Wine/FEX RPMs by URL and
SHA-256, the extracted payload inventory digest, the packaging source revision,
the native Flatpak platform/SDK commits and the Fedora container base digest.
This Wine build includes the upstream packaging project's ARM64EC/Asahi patches;
an arbitrary Wine 11.20 binary is not an equivalent runtime.

The lock also binds the `fex-2610-cage1` termination guard, its exact replacement
ARM64EC DLL and resulting inventory. The same bytes are used by all ARM export
adapters. Its source, notices, rebuild procedure and state boundaries are documented
in [ARM64EC shutdown guard](arm64-shutdown.md).

[Notepad++ portable](../recipes/notepadplusplus-portable.cage.yaml) declares
Wine 11.0 on x86_64 and Wine Staging 11.20 with FEX on aarch64. Both build
the same checked x64 program in a win64 prefix. The build format selects the
adapter. The native host selects the declared runtime. Retained prefixes stay
bound to their original runtime.

The complete `execution.runtimeTargets` list contributes to one application
revision. Changing the row order or build host reuses that revision. A changed
declared pin or resolved graphics component changes the revision input.
A separately authorized runtime deployment can reuse the application revision.
Each artifact records its selected row and exact construction inputs separately.

## Flatpak

Build on Linux ARM64 with Flatpak and Python/PyYAML. Preparing a new runtime
base also requires `rpm2cpio` (Fedora package `rpm`, Ubuntu package `rpm2cpio`).
Reusing a verified base skips RPM acquisition and extraction. Installed
applications do not need these build tools.

```bash
python3 -m cage sources prepare recipes/notepadplusplus-portable.cage.yaml --stage-name notepadplusplus-portable
python3 -m cage build recipes/notepadplusplus-portable.cage.yaml \
  --target flatpak --flatpak-store .cage/flatpak-arm64 --output dist/arm-desktop
python3 -m cage export flatpak dist/arm-desktop/notepadplusplus-portable-8.8.8 \
  --flatpak-store .cage/flatpak-arm64 --timeout 1800 \
  --output dist/notepadplusplus-8.8.8-aarch64.flatpak
flatpak install --user dist/notepadplusplus-8.8.8-aarch64.flatpak
flatpak run io.github.Pelagians.Cage.NotepadPlusPlus
```

Application files and all Wine/FEX components are inside the aarch64 application
package. Flatpak resolves the ARM64 Freedesktop platform as a normal dependency.
The end user does not install or configure Wine, FEX or Cage. The public
`org.winehq.Wine` Flatpak base is not used for this target because it publishes
only x86_64; the x86_64 export target continues to use it.

The producer verifies downloaded RPMs, extracts a bounded selection of runtime
files with a contained cpio reader, then checks the complete extracted inventory
against the pinned digest. Cached payload and inventory changes fail closed.
The existing ordered recipe pipeline runs inside the native Flatpak SDK and
produces a fresh target-compatible prefix. Build stores are independently
selected by `--flatpak-store`.

The package retains the existing permission policy: X11, IPC, an explicitly
named Documents subdirectory and private app storage, with no network or broad
home access. The shared helper verifies and copies the seed once, locks launches,
applies the Windows working directory and preserves the writable prefix under
`~/.var/app/<app-id>/data/<app-id>/prefix`.

The complete unstripped runtime is retained for this first proof. Allow several
GB for the installed package and persistent prefix. Bundle compression can take
several minutes on an M1; the export command above permits 30 minutes per step.

## Containers

Build the native runtime locally, then build the same recipe:

```bash
python3 -m cage container build wine-arm64ec 11.20 --engine podman
python3 -m cage build recipes/notepadplusplus-portable.cage.yaml \
  --engine podman --output dist/arm-container
```

The ARM catalog entry has no automatic release publication. Its explicit local
build produces `cage/wine-arm64ec:11.20-fex-2610-arm64`. Application builds freeze
the selected carrier to its immutable image identity and record it in the
bundle; later movement of the local tag does not rebind that bundle.

An interactive X11 example, with a dedicated document directory:

```bash
mkdir -p "$HOME/Documents/Cage"
printf 'Hello from ARM\n' > "$HOME/Documents/Cage/example.txt"
python3 -m cage run dist/arm-container/notepadplusplus-portable-8.8.8 \
  "$HOME/Documents/Cage/example.txt" --engine podman --graphics desktop \
  --state-dir "$HOME/.local/share/cage/notepadplusplus-arm64" --writable-files
```

`--state-dir` explicitly mounts persistent native-container state. Without it,
the container's state is temporary. `--writable-files` grants write access to the
**parent directories** of explicitly passed files, allowing applications to save
by atomic replacement. Passed files remain read-only by default. Planning with
`--dry-run` does not create a state directory.

Desktop mode passes the X11 socket and, when set, the host Xauthority file. For
Podman it disables container SELinux process labeling for this explicit X11
integration; it never relabels the host X socket. X11 access carries the usual
ability to interact with other clients on that display. Network isolation
remains the recipe's default `none`. GPU, audio and device access are not added.

The native image uses the additive `cage.native-wine/v1` lifecycle: root setup
creates a writable private home, then the Wine task runs as the requested
non-root UID/GID. Headless/build modes use a private Xvfb display. Desktop mode
uses the explicitly shared display. This image does not claim the existing
Selkies/Wayland contract. Existing Pelagian Shell containers are unchanged.

Native container launches and Flatpak exports use the same seed inventory,
initialization lock, atomic prefix promotion, generation receipt and application
launch helper. Container state also binds the immutable carrier image. A changed
seed or runtime refuses the old prefix while retaining its data; automatic
cross-runtime migration is not implemented.

Native container bundles can also be assembled by `cage export oci` in headless
or desktop mode. The exported app uses the same helper and persistent state
volume, rather than the legacy launcher. Supply Linux document paths as image
arguments. Desktop image consumers must explicitly share their X11 display.
Kubernetes/hosted ARM deployment is not part of this qualification.

## Qualification and boundaries

Exact local artifact identities, CI links and observed acceptance results are
recorded in the [ARM64 qualification snapshot](arm64-qualification.md).

`scripts/test-arm-container.py` exercises Cage's real container CLI with a
writable document, GUI zoom change, close, relaunch, second edit/save, identical
state generation and unchanged source seed. `scripts/test-flatpak.py` exercises
the corresponding installed desktop-entry workflow, and records the actual
Wine/platform version, installed app reference and kernel page size.

The native CI jobs record their kernel page size. Qualify the 16 KiB Asahi
kernel separately from the hosted 4 KiB ARM worker. These checks cover
the named fixtures only.

| Runner | Delivery | Windows proof |
| --- | --- | --- |
| Wine 11.0 AMD64 and Staging 11.20 ARM64EC | OCI | Offline i686 installer, x64 parent and PE32 child |
| Same Wine pair | Installed eager Flatpak and extracted AppImage | DXVK D3D9 in both widths, x64 D3D11 and VKD3D-Proton D3D12 |
| Same Wine pair | [Signed shared Flatpak](shared-flatpak.md) | Same x64 editor ID and ZIP, independent PE32 GDI window |
| [Soda 11.0-10](runtime-qualification.md) | Private OCI candidate only | i686 installer and repeated mixed-width graphics probes |

CI uses software Vulkan. On the 16 KiB M1 the Wine control also passed with
Honeykrisp. The separate Soda hardware probe failed during PE32 presentation
with default timing. Keep that combination unqualified.

The ARM container accepts an offline, checksum-pinned i686 EXE installer
in a declared target with a matching installer source and `settleWine: true`.
Shared portable construction accepts only `files` followed by `check`.
Private Mono, Selkies and arbitrary runner substitutions remain outside the ARM
profile. Existing signed and local artifacts retain their original runtime pins.

Wine and FEX remain open source. Preserve packaged notices and corresponding
source obligations, including the recorded patch set, before public distribution.
CI uses disposable repositories for the signed proofs and publishes no runtime packages.

## Reusing Wine's FEX pairs

The ARM64 Soda 11.0-10 candidate and the separate GE-Proton11-20-aarch64
qualification build use the same [overlay](../runtime/fex.py). The stock
translators for these releases requested 4 KiB stack guards even on a 16 KiB
host. The pinned Wine FEX 2610 RPM already includes the provider's host
page fix. Reuse its two Unix libraries and two Windows DLLs together,
including Cage's existing ARM64EC termination guard. Keep the runner's
own Wine, wineserver, FEX configuration and graphics libraries.

The paired Soda producer verifies the upstream archive as before. It records
the overlay separately in the candidate identity and input checksums and
installs it during the offline ARM64 image build. AMD64 is unchanged.
The release wheel excludes the guard binary. Build from a source checkout
or supply the exact rebuilt guard as documented above.

GE is a separately provisioned qualification input on this branch. Start
with an independently verified, fresh, writable copy of the stock ARM64
release. From the Cage source checkout, with rpm2cpio available, use a new
work directory outside the runner. Apply the overlay before computing the
new runtime inventory and signing the private build.

```sh
set -eu
python3 -m runtime.fex "$GE/files" "$work/fex.tar" "$work/cache" > "$work/fex.json"
(cd "$work" && jq -r '.sha256 + "  fex.tar"' fex.json | sha256sum -c -)
tar -xf "$work/fex.tar" -C "$GE/files"
(cd "$GE/files" && jq -r '.modules | to_entries[] | .value + "  " + .key' "$work/fex.json" | sha256sum -c -)
```

Both paths check the stock Wine, server, configuration and all four original
modules against the tested runner fingerprints. They also pin the four output
hashes as a set. Retain the source and license notices in the overlay.
Never apply this to installed or signed files. Requalify new versions before
changing pins. This does not register a new provider or promote a runtime.

## Qualifying host page sizes

Run `bash tests/smoke-fex-pages.sh IMAGE` on a native ARM64 host for
each local Wine/FEX image. The ARM Wine job and the paired ARM Soda
candidate run this check offline. The test requires Podman and the
i686 and x86_64 MinGW compilers already used for Direct3D qualification.

A Windows program can exit successfully even when smaller guest guards
share a writable host page. The probe reports its own width and thread IDs.
The checker matches those threads to Wine's memory trace, verifies the
loaded FEX module and checks both ends of each 4 MiB call/return stack.
Each inaccessible span must cover at least one complete host page. Before
guest completion, repeated dumps of the same layout are allowed. Conflicting
layouts, overlapping reservations and missing evidence fail the check.
Review the probe when the Wine trace format
or FEX stack layout changes.

For an independently provisioned runner such as GE-Proton through UMU,
compile the same two probes and run them from the isolated prefix.
Use the approved offline launch environment with
`FEX_SILENTLOG=0` and `WINEDEBUG=-all,+virtual,+loaddll,err+all`. For Proton also set `PROTON_LOG=1`
and give each invocation a fresh private `PROTON_LOG_DIR`. Require exit
status zero for each guest. Save its combined output and Wine trace as
one log per launch, then run on the same host

```sh
python3 tests/probes/fex_pages.py 32 pages32.log
python3 tests/probes/fex_pages.py 64 pages64.log
```

Keep the host page size with the runtime identity. A 4 KiB pass applies
only to that page size. Repeat on 16 KiB hardware before claiming support
there. This checks Wine's requested layout. It does not independently
inspect kernel mappings or establish graphics or application compatibility.
