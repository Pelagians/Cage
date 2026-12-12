# Private managed Mono qualification

Run these checks as a non-root user on **x86_64 Ubuntu 24.04** with the
required host AppArmor and namespace policy. [#39](https://github.com/Pelagians/Cage/pull/39)
and [#43](https://github.com/Pelagians/Cage/pull/43) exercised managed
consumers on GitHub-hosted Ubuntu. A private `ubuntu-24.04` job is an
option for the exact workload; a dedicated VM is optional. Give each
format, display backend and launch mode fresh writable state. Measure
free disk before transfer; allow space for the archive, checkout, exact
Flatpak runtime, two writable instances and AppImage tamper copy.
A conventional Ubuntu container does not supply the required host
AppArmor or FUSE behavior.

An owner must approve the runner operator, private execution and transfer
of the installed Cage wheel, dependency wheelhouse, exact archives and their
adjacent export receipts. Transfer using an approved private channel or
read-only guest media. No private inputs belong in GitHub Actions artifacts.
Use `python3 -m venv`, then install Cage with `pip --no-index --find-links`
from the transferred wheelhouse. Run the harness with that Python, from
outside the checkout. Do not expose the guest to an untrusted network or
share the host desktop's state directories.

## Public hosted admission and consumer parity

The existing `capability-parity.yml` native matrix runs the repository's
redistributable probe as signed Flatpak and AppImage on Xvfb and Weston.
It compiles and exports the cleared fixture locally, then uses installed
Cage, disposable signing keys, and a fresh home and consumer store with
only the exact Flatpak runtime prerequisite. The native lane does not
install OCI engine dependencies; command guards catch any attempted
Docker or Podman use. It checks signed install, compatible policy-update
and rollback through the normal release CLI. This same-state fixture does
not qualify a changed Mono application seed.

The separate `native-fuse-host` job opens the real `/dev/fuse` and uses
the managed mount helper to read a minimal SquashFS fixture, reject a
write and unmount. The AppImage consumer cases then test default extraction
and explicitly select FUSE for a signed workload. An unavailable device,
failed mount, or failed FUSE launch is reported as its own failure; it does
not supply evidence for extraction or vice versa. These cases keep
AppArmor and the global user namespace restriction on. Dispatch
`capability-parity.yml` with `native_only=true` to run just the hosted
native matrix and FUSE host probe. Only allowlisted compact JSON evidence
is uploaded by these jobs; fixtures, release packages, signing keys and
consumer prefixes stay in job-local storage.

### Exact private Mono archives

The public pull-request workflow has no authorized input channel for the
restricted archives. A protected environment on a public repository
controls job admission, but does not make its logs or artifacts private.
Do not upload the existing exact archives or prefix as an Actions
artifact to get them into a consumer job. Hosted Ubuntu is a candidate
for this qualification if the owner authorizes the runner operator and
transfer under the input rights, and provides a trusted private workflow
ref with private logs, a scoped short-lived credential to read the exact
immutable objects, and an allowlist of receipts that may leave the job.
For example, an approved private Actions repository can run the
unchanged consumer harness after verifying package, receipt and wheel
hashes, without caching or uploading any input bytes. Until those
approvals exist, the public tests establish host and adapter capability
with the cleared fixture only.

On an approved private Actions repository, dispatch on a protected ref
and pass `--allow-private-ci --compact-receipt "$RUNNER_TEMP/mono-result.json"`
to the exact-archive command. The harness refuses that mode in a public
repository, PR run or unprotected ref. Keep stdout and the full
`--work` tree private; retain only the explicitly approved compact
receipt. The harness blocks Docker and Podman invocations rather than
requiring those binaries to be absent from a preconfigured VM.

#### Admission for the source-XDT replacement

Source-built Apache-2.0 XDT and the open Scoop shim remove the vendor
XDT and proprietary ShimGen restrictions from this construction. They
do not clear the prepared exports as a whole. Review the exact embedded
Wine/Mono, PowerShell/.NET, Synchro, runtime libraries, Chocolatey helpers
and workload binaries against the
[distribution ledger](licensing/foundation-distribution-readiness.md).
Use the approved private route for the existing exports. A public
job-local rebuild of the full workload would still need exact input and
use clearance, and would not test the retained archive bytes.

The owner must name the private repository, protected branch, runner
operator, approver and input store, then approve these operations for each
exact package and export receipt: private transfer, hash verification,
install/extract, execute and discard. Approve the installed Cage wheel
and hash-locked wheelhouse separately, plus retention of the compact
result and any sanitized diagnostics. No public redistribution
authorization is needed for this request.

The source-XDT cutover fixtures start the two PowerShell workloads in
their own Windows consoles. The refreshed archive and receipt pairs are:

| Format / display | Archive SHA-256 | Export receipt SHA-256 |
| --- | --- | --- |
| Flatpak / X11 | `ba40a885f178f539b64b11420b14939166f1decdb62146732ee8ee6452ba5ea4` | `2d6e625933fd52c65897b29e12d635b124b4c3f017d5cf84bbe1308b046771b1` |
| AppImage / X11 | `b4e4ace3fde8ada326d0711f96c8d4c3d8033b037bffb7d70772c79d6b14f4c2` | `83142b77f503e08a8b091a914b7d10b997eb42e607d4ccd756efeb0feb99d7a1` |
| Flatpak / Wayland | `6f268b5465bb7073544696e9156c6ee8474ec0e8f06472166a57c5778e735ad6` | `62a63ebeb6892e795e9a9726119c28bff5c3d04c3e6e09584caa3c61913f0e30` |
| AppImage / Wayland | `ba6a52465d234ed7b42cc275be155032f1409076808413e7c4de5bb934f3a85d` | `80cd95f9e5892a7d4b15a8b890b8df1172b8840d140f4ece2010186a353f94fe` |

Earlier source-XDT exports are retained as exact verification controls.
They reached 7-Zip and jq in the guest but did not pass the PowerShell
workloads:

| Format / display | Archive SHA-256 | Export receipt SHA-256 |
| --- | --- | --- |
| Flatpak / X11 | `2951744b273fca6a8c7d92ea8bde6a5fce05fc314f9719d12ca2b36c7ed27812` | `ea3bdb2e976110410e3ff84129c8cb183308681bf0c834f840a7d43e1072816b` |
| AppImage / X11 | `087d5ee96ced7207f462c65b1d418a462b0b1f57f4f2ba2566d525513a695134` | `e0c1375bf2f64951f6210794e2127da251c221637dda75f219be83c540e2b1f9` |
| Flatpak / Wayland | `d5be9dc8ad44a3e82cbca410ea6e006e19f7055991e7b5ae9acfbce4cd2dd69a` | `493a04bcdefd093544f7cea972d053857701552d8ac7be8c59cf744758e84a88` |
| AppImage / Wayland | `78211b7d067b303e2ba90f783d73247a79a0815cae4b223b8cc33e8c983322f1` | `f945c0e6797797cf336fd9b8e941c352b089e636ff6163ae83b176bdbae22859` |

- Admit only protected `workflow_dispatch` on a reviewed commit of the
  private repository. The plan must support private branch protection:
  GitHub Free does not meet this requirement. Use a branch-restricted
  environment with independent reviewers if available; otherwise require
  equivalent approval at the private input store before issuing a
  short-lived read credential scoped to the approved immutable objects.
  GitHub Pro and Team support private branch protection, but their
  environment required reviewers are public-only.
- Verify archive, receipt and wheel SHA-256 values against a manifest
  reviewed on the protected ref, independently of the input store. Download
  to `RUNNER_TEMP`, install dependencies without an index, and use fresh
  user stores plus Xvfb or headless Weston as appropriate. No prefix,
  installer, raw log or signing key goes into Actions artifacts or caches.
- Reuse the scoped Bubblewrap profile and host checks below. AppImage
  extraction is the default; require the independent `/dev/fuse` preflight
  before claiming the additional FUSE result. The harness's compact
  receipt covers managed launch/restart and isolation; collect the separate
  Wayland observer evidence below for native display attribution.

For the beta cutover, keep the historical and replacement foundations in
separate app IDs or state roots. Preserve the exact historical exports as
verification and refusal controls; see the
[historical verification scope](licensing/foundation-distribution-readiness.md#standalone-prepared-runtime-provenance).
Exercise rollback between two versions of the source-XDT replacement.
`nativeFoundationUpdateFrom` binds a reviewed same-construction version
pair; it does not authorize an in-place historical-to-source-XDT prefix
update.

#### Temporary local KVM option

An existing KVM-capable QEMU can run the same harness in a disposable
Ubuntu guest without a hosted CI plan or an installed virtualization
service. Verify hardware acceleration before provisioning; do not
substitute software emulation when validating the host path. Budget
4 vCPUs, 8–12 GiB guest RAM and a 48 GiB sparse guest disk for serial
format runs, plus private host space for the boot image, exact archives,
read-only transfer media and recovery copies. Use a signed and
checksum-verified Ubuntu 24.04 image.

Prepare the guest tools and pinned runtime before presenting the workload
archives. Give QEMU access only to the private scratch directory and
KVM; attach the verified inputs read-only and keep host directories out
of the guest. Run as a non-root guest user with the same AppArmor,
namespace and display checks. Use fresh homes and Flatpak stores for
each case; retain approved compact receipts and remove the disposable
guest after the run. This path does not use `--allow-private-ci`.

Install Ubuntu security updates and host tools: `apparmor-utils`,
`bubblewrap`, `flatpak`, `ostree`, `libseccomp2`, `squashfs-tools`, `7zip`,
`xauth`, and `python3-venv`. Check the actual `unsquashfs -version` is
at least 4.6.1 (use a trusted patched build if the guest's package is
older) and `7zz` is present. For managed FUSE install `squashfuse`
and `fuse3` and require an accessible guest `/dev/fuse`. Confirm that
the host SquashFS tool uses libfuse3 (including `auto_unmount`);
the managed path does not need the AppImage runtime's libfuse.
For Wayland observation add Weston and use its dedicated socket.

### Admission and isolated inputs

```sh
test "$(uname -m)" = x86_64
test "$(cat /sys/module/apparmor/parameters/enabled)" = Y
test "$(sysctl -n kernel.apparmor_restrict_unprivileged_userns)" = 1
test "$(id -u)" -ne 0
aa-status
unsquashfs -version
```

If the guest policy does not already authorize the reviewed Bubblewrap tool,
the administrator can install a root-owned dedicated copy of `/usr/bin/bwrap`
and render `packaging/apparmor/cage-v1-userns.profile.in` for its absolute
path. Load that specific profile with `sudo apparmor_parser -r` and put the
qualified tool's directory first on the consumer user's `PATH`. Confirm that
it can execute `bwrap --unshare-user --unshare-net --ro-bind / / /usr/bin/true`.
Keep all global restrictions in effect. Do not replace an overlapping system
profile or change the live host. Record the kernel, package/tool versions,
profile, namespace policy and display socket with the evidence.

Use a new user Flatpak installation via `FLATPAK_USER_DIR`, with only the
signed exact Freedesktop runtime present. An owner can prepare it from the
approved signed Flathub remote or a privately transferred signed repository.
Use `flatpak update --user --commit=<platformCommit> <runtime-ref>` if needed;
check that `flatpak info --user --show-commit <runtime-ref>` equals the pinned
receipt. Do not install the Wine base or SDK in the consumer store. Use the
real guest session `DISPLAY` and an absolute regular `XAUTHORITY` for X11.

### Run the retained X11 archives

These are the retained archive and receipt SHA-256 pairs. A different pair
needs its own reviewed identity and evidence.

| Format | Archive | Export receipt |
| --- | --- | --- |
| Flatpak | `c98f9dcf6720d581ff31e1bdcc481a08aafe333772bca5fb2206e920156bf80c` | `132c1ccd8261d4e214a178ac22203541753b5fc885473faed73d20731a078875` |
| AppImage | `00016e8380f24938ae9ea5dcc3d3303f14038a3bae21fee64e5eb9e28301cbb1` | `a76e247140a8b3de4d6aac42725d6a20e6c9e8b072fea86f2bf433a7c7d70707` |

The AppImage receipt in this table is the recovered
`cache-v2-appimage-output/workload.AppImage.json`. Its plan was matched
to the verified archive. Earlier records naming receipt `aeba9a2a…`
refer to a different receipt and are retained separately.

```sh
umask 077
# Set ARCHIVE, RECEIPT, ARCHIVE_SHA and RECEIPT_SHA for one table row.
# For Flatpak only, append --flatpak-store "$FLATPAK_USER_DIR".
timeout --kill-after=30s 45m "$CAGE_VENV/bin/python" "$SOURCE/scripts/qualify-managed-mono.py" \
  "$ARCHIVE" "$RECEIPT" --sha256 "$ARCHIVE_SHA" --receipt-sha256 "$RECEIPT_SHA" \
  --work "$EVIDENCE/new-managed-attempt" >"$EVIDENCE/managed-attempt.log" 2>&1
```

`--check-inputs` performs only the receipt/byte checks and is safe on a
non-qualifying host. The real mode checks AppArmor first, uses the production
managed adapter and guards, and tests the bundled 7-Zip, local jq fixture,
CMake/Ninja and Notepad++ runner in two isolated homes. A successful result
records the effective policy, generation and output receipts, verifies the
installed payload and checks AppImage tamper refusal. The network observation
in this script is an effective capability/policy check; use the existing
active network-denial probe in `scripts/test-capability-runtimes.py` with a
separately reviewed Mono test fixture for an application-level denial result.
Public Chocolatey jq is separate evidence. Retain logs and the entire attempt
on failure; use a fresh work directory and Flatpak store for a corrected run.

### Separate gates

- **AppImage FUSE:** install the guest distribution's `squashfuse` built
  with libfuse3, `fusermount3`, and confirm `/dev/fuse` is accessible to
  the consumer. Repeat the exact AppImage command above with
  `--appimage-mode fuse` and a fresh `--work`. For a signed managed
  deployment use `cage release run APP_ID --format appimage --key KEY
  --appimage-mode fuse`. Cage mounts the verified archive read-only using
  a host tool, independently verifies the runtime closure and passes it
  through the same Bubblewrap policy. It never uses package mount code
  and never falls back to extraction when FUSE fails. Extraction remains
  the default. Record a separate mount-only check, then actual workload
  receipts. Interrupt a mounted run with SIGTERM and with process death;
  confirm no FUSE mount remains and repeat normal start. Keep an
  unavailable-prerequisite test and a modified-archive refusal. Do not
  loosen AppArmor, make the mount visible to other users or grant FUSE
  access to the application.
- **Positive lifecycle:** build a distinct version pair **per format**
  with the same foundation construction/producer receipt, actual
  runtime/graphics, permissions and migration profile. Both must declare
  the same settings and document paths. The successor declares the
  predecessor's full compatibility identity under
  `desktop.updates.nativeFoundationUpdateFrom`. Use exact package
  hashes, a private static qualification of the precursor and candidate
  exports, and unsigned-adapter trials in disposable state to obtain
  signing evidence before testing the signed flow. For the signed pair:

  ```sh
  python scripts/qualify-native-v2-lifecycle.py "$PREVIOUS_RELEASE" "$NEXT_RELEASE" \
    --key "$PRIVATE_TEST_PUBLIC_KEY" --format appimage --work "$EVIDENCE/lifecycle" \
    --settings 'drive_c/users/cage/AppData/Roaming/CageDemo/settings.json' \
    --document 'drive_c/users/cage/Documents/probe.txt'
  ```

  Substitute the fixture's actual Wine username and paths. Repeat with
  `--format flatpak` and its own pair and state. Capture an interrupted
  trial (use the fixture's wait-for-close stage) and recover with
  `cage release recover`. Whichever prefix committed determines which
  signed release recovers. Probe concurrent launch and incompatible
  foundation/seed refusal on separate runs. Exact rollback reselects the
  old generation; writes from the newer generation stay in that retained
  generation. Runtime, graphics and foundation changes still require a
  separate qualification contract. The earlier retained X11 versions
  lack this policy and remain refusal controls.
- **Wayland:** use the same `--target flatpak` / `--target appimage` options
  as for X11, but set the recipe's `runtime.wineGraphics: wayland` and
  require a single `display` request with `backend: wayland`. Verify the
  resulting format-specific Wayland foundation receipt before export.
  Run without `DISPLAY`, `XAUTHORITY`, or an X11 socket grant. In an owned,
  mode-0700 `XDG_RUNTIME_DIR`, run `WAYLAND_DEBUG=server weston --no-config
  --backend=headless-backend.so --use-pixman --socket=cage-mono --idle-time=0`
  and set `WAYLAND_DISPLAY=cage-mono` for the managed launch. Capture the
  compositor log independently, following `scripts/test-capability-runtimes.py`; require
  Notepad++'s own surface and buffer activity and stable document bytes on
  relaunch. A reviewed diagnostic export must independently log
  `winewayland.drv` and the absence of `winex11.drv`; keep those results tied
  to that Wayland archive. Keep the X11 exact archives as separate controls.
