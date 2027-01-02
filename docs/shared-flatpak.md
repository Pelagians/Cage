# Shared Flatpak deployments

This publisher API is a release candidate. The CLI's eager local export and the managed release commands keep their own existing delivery contracts. Their existing packages do not acquire the new policy automatically. Keep original artifacts, hosts and sealed runtime inputs available for recovery. A changed v1 launcher hash changes the contract and requires a qualified transition. The v2 compatibility identity excludes the adapter hash while release verification still covers the adapter.

## Managed GE-Proton pilot

Only the private GE-Proton profile with Flatpak extra data, an embedded construction pin,
runtime-owned Mesa and the signed application's `cage-check` entry supports these operations.
Use trusted, preconfigured signed user remotes, the native architecture and the stable app branch.
Use stock Flatpak and Python GI with the Flatpak 1.0 typelib. Replacement also needs the OSTree 1.0 typelib. The normal catalog has no GE provider.

```sh
cage apps install APP_ID --remote applications --runtime-remote runtimes
cage apps check APP_ID
cage apps repair APP_ID --runtime-remote runtimes
```

Install selects a new app or previews a replacement against the actual user runtime.
Close the app and pause independent updates first. Keep the old dependencies available.
The private preview verifies the exact signed commit from the local OSTree repository.
Budget space for a temporary user deployment and a full copy if sharing is unavailable.
Flatpak may read the installer again.
Repair fills missing dependencies of the selected app. Neither command switches an installed shared
runtime to match a different app. Resolve masks, partial refs and conflicting origins explicitly.

All three operations require enabled, signature-verifying user remotes, even for existing
deployments. Extensions must share the parent runtime's origin. Check reads the local
configuration. Repair can run offline when nothing is missing. Restore missing or disabled
remotes first. Changing a key or enabling verification cannot authenticate earlier installs.
Use a trusted initial installation and re-establish it after a trust change. Replacement
verifies the proposed commit with the current application keys and checks for rotation
before and after deployment. Pause key changes and other maintenance until verification finishes.

Check executes the installed checker offline. It can remember a signed withdrawal and take
the lifecycle lock, but never runs Windows or completes interrupted migrations. Success verifies
the current deployment, not first-launch completion. Exit 15 means verification or installation
failed. Some deployments may already have changed. Inspect the selected refs and check again before
retrying. Independent updates and already resolved launches can race maintenance.

For initial setup and updates, the sandbox runs the same admission check as seed
construction. It counts retained candidates against the 4 GiB limit and checks the space
available for state and scratch on their respective filesystems. Launch and compatible
prefix reuse do not need a new seed. The check reserves no space. Deployment, concurrent
writes and later migration can still exhaust it. Launch checks admission again before
construction. A replacement refused in preview leaves the old app selected. It can
still run if its deployment and authorization remain valid.

An interrupted update can pass verification as an `update` only when the mounted release
has a signed transition from the last committed generation. This includes an approved retry.
Checking the parent alone reports the interruption. A successful check leaves the trial and
its files in place until ordinary launch performs recovery. Missing or conflicting records
block recovery. Transaction or editor records without a ledger cannot start a fresh installation.

Launch, reuse and runtime migration require the committed executable to match the signed
application. An application-only update rebuilds from a verified seed, even when the
installer digest is unchanged. This applies from the first successful launch onward.

Use `cage apps list` and `cage apps inspect APP_ID` for passive discovery. Ordinary Wine,
earlier experimental layouts and eager exports keep their existing installation procedures.

## Building a private test installation

Start from an installed, non-editable Cage wheel. The producer needs Flatpak and GnuPG. Never publish a test key or grant distribution rights based only on a checksum. Verify upstream signatures and preserve matching sources, patches, licenses and notices before any binary distribution.

1. Call `artifact.shared_runtime.stage_runtime` with the verified Freedesktop platform files, reviewed Wine tree, exact runtime ref, source revision, version and independently reviewed inventories. The platform commit must match the desktop target. Export each context as a complete runtime with `flatpak build-export --runtime --files=files`. Sign with the private runtime repository's signing identity. Record the resulting OSTree commits.
2. Use `runtime.shared_flatpak.policy.runtime_policy` with a positive increasing sequence, a sorted list of all revoked commits and approved and retired maps from exact commits to full refs such as `org.example.Cage.Wine/x86_64/11`. Issue just one cumulative decision per sequence for the whole authority. Pass it to `artifact.shared_flatpak.stage_policy` with one parent ref. Supply an exported public OpenPGP reviewer key and a callback returning detached signatures. Export as a runtime on branch `1` in the runtime repository. Only the JSON and signature ship in the extension.
3. Call `artifact.shared_flatpak.stage_application` with a v0 or shared v1 recipe, exact runtime ref and commit, release date, the independently trusted reviewer public key, signer and reviewed update policy. Supply each allowed ordered predecessor history as contracts and corresponding app commits. Use the returned contract when reviewing a successor. For a graphical catalogue, [compose the desktop metadata](#composing-a-software-centre-catalogue) before export. Sign and export the finished application on `stable` with the application repository's signing identity. Sign repository summaries and make both remotes available to the user. Flatpak resolves the dependency. Never substitute a different deployment with the same ref.
4. Validate installation and plain `flatpak run` from a clean user store. The test in [scripts/test-shared-flatpak.py](../scripts/test-shared-flatpak.py) uses ephemeral independent signing keys, real Wine, inotify on the deployed executables and a private offline namespace. Publication, runtime selection and policy changes are separate review decisions.

Run the two-app smoke test on native Linux x86_64 and aarch64 workers with
unprivileged namespaces, bubblewrap, OSTree, GnuPG, appstreamcli, Xvfb,
dbus-daemon and i686 MinGW GCC. Install setuptools 77 or newer and wheel.
The harness installs a wheel outside the checkout, signs temporary remotes
and compiles a PE32 window that reads back a GDI pixel. Use the native
Flatpak store from desktop CI, `.cage/flatpak` or `.cage/flatpak-arm64`.

To include a real editor, also install Git, Openbox, xdotool and the
catalogue tools below. This proof composes the editor before signing and
checks that Flatpak can find it in the refreshed client index. Prepare
both pinned ZIPs in a clean checkout and run the same harness under X11.
The offline test compares eager and shared staging, uses a private Wine
document and verifies the saved bytes and zoom after recovery and rollback.

```sh
cage sources prepare recipes/notepadplusplus-portable.cage.yaml --stage-name notepadplusplus-portable
cage sources prepare tests/fixtures/notepadplusplus-update.cage.yaml --stage-name notepadplusplus-update
sha256sum sources/notepadplusplus-{portable,update}/media/notepad++.exe
dbus-run-session -- xvfb-run -a bash scripts/test-shared-flatpak.sh .cage/flatpak /usr/bin --notepad
```

### Composing a software centre catalogue

For a browsable application remote, run this optional publisher step on a
single application after `stage_application` and before `flatpak build-export`.
Use the staged application's desktop ID. The publisher needs
`desktop-file-validate`, `appstreamcli` and its Compose add-on with SVG support.

```sh
scripts/compose-flatpak-catalog.sh "$stage/files" "$app_id"
```

The staged component already carries the release version and date.
Composition reads the desktop entry and scalable icon offline and adds
categories and cached 64 and 128 pixel icons to the catalogue. The helper
checks all three generated files before replacing any staged file. The writes
are separate, so restage after a write failure. Compare decompressed XML and
PNG bytes when repeating a build with the same tools. AppStream versions and
gzip headers can affect the exported bytes.

Export and sign the app as usual, then
regenerate the application repository's AppStream index and signed summary
with `flatpak build-update-repo`. Keep the application remote enumerable.

This step changes the exported application commit. It adds no consumer
dependencies or permissions. Check the catalogue in a clean user installation
with both signed remotes configured, then test the exported launcher offline.
A searchable application can still have missing runtime components.

### Rebuilding the same version

Use the [publisher plan](export-updates.md#using-the-cli-directly) for the
exact recipe. Set `CAGE_REVISION_PLAN` to its absolute path when calling
`stage_application` from the matching installed wheel. The signed delivery
and migration contract bind `appRevision` and `inputsSha256`. The launcher
checks the fingerprint against the admitted recipe and resolved components.
Portable shared recipes have no translator components. With the variable
unset, staging keeps the historical layout and needs no Git repository.

For a changed recipe, supply `histories=[([old_contract], [old_app_commit])]`
for a direct update from the original installation. Sign each additional
allowed history explicitly. Keep the app ID, name, launch behavior, grants,
update policy and runtime fixed. The executable may stay identical. A higher
revision with different inputs requires a fresh trial and cannot bypass a
mandatory release. A legacy predecessor has unknown revision and needs an
explicit signed route to adopt r1. Never drop the fields in a forward update.

Test the signed package in a disposable remote, then have one trusted job run
`cage revisions publish` with the original plan after all formats pass. Shared
staging creates no automatic build receipt. For unchanged inputs, reuse the
existing authorized package where possible. A new OSTree deployment still
needs authorization. Keep runtime changes on separate edges with the same
app revision and follow [deployment changes](#deployment-changes).

Use `cage apps inspect APP_ID` or `cage components check APP_ID --format flatpak`
to compare the deployed revision with the last committed generation. Before
first launch the latter is unknown. A failed trial leaves the prior generation
active. These read-only reports do not verify signatures. For rollback, restore
the exact approved parent deployment and run `flatpak run APP_ID --cage-rollback`.
Retain both generations and the original packages until saved work is verified.

### OpenGL

New shared runtimes expose the pinned platform's native GL extension point.
The current Wine layout uses 64-bit Unix libraries for both PE widths. Keep
the signed policy extension mounted. A shared v1 app can request
[optional DRI](capabilities/README.md#mesa-opengl-on-x11-and-xwayland)
at startup. Removing DRI forces auto to verify software. Close existing
windows before changing modes or permissions. Offline construction receives
no GPU devices. The x86-64 shared deployment still needs hardware testing.

### Portable acquisition

Use one offline X11/XWayland recipe with one source, a single `files` mapping into a dedicated directory under `C:/Program Files`, and a final `check.file` for the launch path and exact executable SHA-256.

| Source | Publisher input | Construction |
| --- | --- | --- |
| Local ZIP | `bring-your-own-files`, `sources/payload.zip`, no URL or publisher file | Merge `sources/local/media` from the private file or chooser. |
| Upstream ZIP | `redistributable` archive, `sources/<name>.zip`, HTTPS URL, `portable=path_to_zip` | Merge `sources/<stage>/media`. Existing top-level exclusions apply. |
| Upstream executable | `redistributable` files source, `sources/<name>.exe`, HTTPS URL, `portable=path_to_exe` | Copy that exact file to the launch path. The check and source pins must agree. |

Supply the original verified publisher file to `stage_application`. Cage checks the recipe SHA-256 and signs the byte count with the source and construction decision. Flatpak fetches the file as extra-data at install or update. Only acquisition metadata ships in the app ref. URLs must omit credentials, queries and fragments. Review source rights independently. Portable construction runs offline without an installer. Multiarch is off by default and requires both a recipe request and explicit publisher approval.

Before constructing offline, Cage checks the mounted input set, bounds the private copy to 64 MiB, verifies its digest and uses the existing source preflight, safe ZIP extraction and PE checks. Missing or changed inputs stop construction. Automatic acquisition never falls back to the local chooser or Chocolatey. Retain the original input and signed decision for recovery. A fresh installation can still fail if upstream removes the file.

Private Mono, locked installers and native Wayland have separate qualification boundaries. The publisher cannot make a new Wine build compatible by editing a version string. A distinct upstream build requires review of that exact complete deployment and its native dependencies.

### Shared recipe authorization

Existing v0 recipes keep their original construction identities and default syscall filter. For `cage.app/v1`, match `id` to `desktop.id`, omit `runtime.network` and require an X11 display. This profile uses the existing X11 and IPC grants and offline sandbox. It has no managed host adapter or permission fallbacks.

This complete example uses the synthetic ZIP in `tests/test_first_launch.py`. The optional mixed request illustrates the signed permission contract. The synthetic ZIP itself needs no mixed-architecture support.

```yaml
schemaVersion: cage.app/v1
id: org.example.Cage.Portable
name: portable
version: "1"
runtime:
  provider: wine
  version: "11.0"
desktop:
  id: org.example.Cage.Portable
  name: Portable
  summary: Local proof
  license: MIT
  homepage: https://example.org/
  documentsDirectory: Cage
launch:
  entrypoint: C:/Program Files/Portable/app.exe
sources:
  - id: local
    type: archive
    policy: bring-your-own-files
    path: sources/payload.zip
    sha256: 01bdb54db6f7fd61063f1c8cc91101a94184c4b73f5e62256b060fc7abe02be8
modules:
  - type: files
    mappings:
      - source: sources/local/media
        target: C:/Program Files/Portable
        mode: merge
  - type: check
    file:
      path: C:/Program Files/Portable/app.exe
      sha256: 1fe289205936c3fdb61158223892c7a8bee6ff4dfa085ea1c094ce0294e32114
execution:
  environment: local-desktop
  targets: [flatpak]
  runtimeTargets:
    - architecture: x86_64
      windowsArchitecture: x86_64
      prefixArchitecture: win64
      provider: wine
      version: "11.0"
    - architecture: aarch64
      windowsArchitecture: x86_64
      prefixArchitecture: win64
      provider: wine-arm64ec
      version: "11.20"
permissions:
  requests:
    - id: display
      kind: display
      backend: x11
      required: true
      reason: Show application windows
    - id: mixed
      kind: multiarch
      required: true
      reason: Demonstrate explicit multiarch consent in this test recipe
```

`architecture` names the Linux host. The Windows machine and prefix are separate constraints. The second row describes the existing ARM64EC/FEX lock. The two native builds share an application ID. Each has its own signed app and runtime commits. ARM requires a declared target and the exact Wine 11.20 payload including both shutdown repairs. Omitting the list preserves the original single-target behavior. For portable recipes the publisher can select a listed Wine 11.x version with `wine_version`. Mono stays pinned. Each selection needs its own signed construction decision, exact runtime ref and commit, authorization policy and applicable migration history. Listing a row never licenses another deployment or permits cross-provider prefix reuse.

Omit the mixed request by default. To enable it, the publisher must also pass the exact application ID as `multiarch_for`. The signed envelope and construction digest cover this decision. The publisher derives `--allow=multiarch` from the verified plan. Both parent and installer reject mismatched features and network sharing. No automatic escalation occurs. Managed adapters reject the multiarch request.

### Private Chocolatey experiment

The opt-in Python API adds an offline construction input to the same launcher. It has no public catalogue or CLI switch. The [native Mono foundation](mono-chocolatey.md) remains local-only. These tests confer no redistribution rights.

* For the separate complete runtime use the reviewed platform and full Wine 11.0 input with both PE architectures. Produce a **fresh** source-XDT seed under the measured `/usr/cage` loaders. `mono_definition` binds platform, Wine, loader inventory, existing component locks and a private Xvfb closure. Supply `mono=(directory, reviewed_receipt_digest)` to `stage_runtime`. The directory contains `receipt.json`, `prefix` and `display`. Review the receipt, readiness proofs, sources and inventories independently. Never transplant the native builder's loader observation.
* Supply `mono=(verified_directory, component_sources["mono"])` to `stage_application` with one ordered Chocolatey module and one pinned executable check. Use original nupkgs named `id.version.nupkg`. The tested 7-Zip request pins `chocolatey-core.extension` 1.3.3 before `7zip.install` 26.6.0, with SHA-512 for both. The publisher verifies the feed, derives Flatpak extra-data records and signs the complete plan. Cage's own smoke fixture is the only bundled nupkg. The signed recipe supplies the package authorization. Each nuspec dependency must identify an earlier request with the same pinned version (plain or bracketed singleton). Version ranges, framework-specific dependencies and implicit resolution are unsupported.
* Only shared Flatpak construction supports `install.installerOverrides`. Other builds reject the field during preflight. It maps an exact requested package ID to `ChocolateyUrlOverride` and/or `ChocolateyUrl64bitOverride`. Each value pins a unique local installer filename, credential-free HTTPS URL and SHA-256. See the [jq fixture](../tests/fixtures/chocolatey-feed/jq-overrides.json). Supply these original files beside the nupkgs. Only the named dependency-free installation call sees the local URLs. Review scripts and their own checksums before signing. This mechanism confers no catalogue approval.
* Leave 7-Zip on the default filter. The private Notepad++ 8.8.7 installer is PE32 despite its x64 label. Chocolatey's checksum.exe used by jq 1.8.1 also needs i386 set_thread_area. Both need explicit application-wide approval. Reissue old experimental Mono grants as v1 recipes. Existing installations run their own signed launcher.
* Flatpak fetches external files at install. There is no `apply_extra`. A private Flatpak remote can still depend on public upstream availability. URLs are visible in metadata. Use credential-free HTTPS endpoints. Flatpak handles redirects. The pins verify bytes. They cannot prove the final origin. A new app commit, reinstall or rollback can require fresh downloads. Treat deployed repositories, consumer mirrors and bundles as potentially containing upstream payloads.
* The existing lock, storage check and policy gate precede construction. The signed plan, mounted components, exact feed and seed must match. The portal starts a network-disabled `flatpak-spawn --sandbox` child with a cleared environment, private Xvfb and one empty writable output directory. The child checks deployment identities and isolation again. The installer receives no desktop display, document grants, existing generation, policy receipt, launch lock or host command grant. The parent verifies installed packages, bytes, prefix and executable before promotion. An admitted job can finish its internal operations. A newly learned denial blocks promotion. This requires trusted, reviewed installer scripts, platform, Flatpak and portal.
* The aggregate payload identity covers ordered package pins and separate installer hashes. The construction digest also covers acquisition coordinates, seed and generated operations. Freeze those coordinates for an installed release. An unchanged payload alone never authorizes a republished app, feed change, different foundation or prefix reuse. Reuse requires a signed compatible pair and the same foundation. A changed seed or component contract needs separate qualification and a signed migration. An interrupted first seed can require the identical release to resume. Keep recovery evidence if that release is withdrawn.

## Ownership and execution

The application contains the launch command, verified Cage wheel members, notices, public reviewer key and signed construction and migration decisions. Flatpak mounts the platform at `/usr`. It supplies the loader, libraries, shell, Python, gpgv and desktop tools. Wine is confined during assembly to `/usr/cage`, with two executables, reviewed aliases, x64 modules and data. Only the build child gets Wine on its search path. No global linker, graphics, Python or host permission changes are required. Reuse the unaffected upstream input for a platform or Wine rebuild, then qualify and approve the new commit.

One runtime extension point mounts `io.github.Pelagians.Cage.Policy/<native-arch>/1` at `/usr/share/cage/policy`. A missing related ref, local extension, substitute filesystem, additional mounted extension, invalid signature, stale or conflicting decision, unknown deployment or revoked commit stops launch. Installing with `--no-related` can omit the policy. Enable the correct signed remote, restore the applicable policy and compatible app/runtime updates, and reopen. A private authority can use its own reviewer key in an isolated installation. Two incompatible authorities cannot rely on this same extension ref in one installation. A ref, path or branch does not establish origin.

Every fresh invocation checks the mounted deployment before construction, Wine or file activation. A signed policy decision is stored atomically outside the prefix under the application's Flatpak data directory. A newer denial is recorded even on refusal. Retired deployments can continue a verified installation. Updates, first construction and rollback require approval. Denials are cumulative. Offline operation uses locally delivered policy without an expiry timer. Neither an unseen update nor deletion or restoration of all local data can be detected. This guard trusts Flatpak, the signed application and the complete platform. It cannot prevent a malicious base from executing initialization code or a host owner bypassing the launcher.

A running session keeps its open work. No polling or forced exit occurs. An admitted session still runs its normal server shutdown after its last window closes. A refused start never invokes server cleanup. New activations verify the policy before forwarding and require the same deployment and decision as the owner. Relaunch after closing to apply a changed decision. A fresh check before promotion protects interrupted trials when another launch has learned a denial.

## State and recovery

The existing per-app launch lock and `state.json` govern prefixes. Only BYO construction (first launch or a full rebuild) can use a matching app-private `data/payload.zip` or request a ZIP through the desktop chooser. The verified private snapshot is the only construction input. The Documents profile maps an explicitly granted folder to drive D and Public Documents. A missing or changed grant stops launch. Restore the original grant or arrange manual recovery before using a different portal ID. Retain that folder and the per-app data directory across reinstall. Review conflicts before removing rejected trials.

### Deployment changes

A transition must match the signed predecessor contracts and observed app commits. The compatibility profile, seed, application bytes and Wine version alone never grant permission. For a same-branch platform rebuild, issue both the ordinary signed migration history and an explicit same-recipe overlap decision. If the app ran on A and the new deployment is B, pass `histories=[([contract_A], [app_commit_A])]` and `reuse_commit=runtime_commit_A` to `stage_application`. The overlap authorizes prefix reuse only. The mounted commit must match the primary plan and signed migration destination. Earlier experimental alternate-mount approvals are rejected. Qualify the complete new environment, including native dependencies, before signing.

The generation marker and origin describe construction. A successful B session can advance the active generation's optional `deployment` in `state.json` without a copy. Under the lifecycle lock the launcher waits for successful exit and shutdown, flushes, rechecks the committed state, mapping, executable and authorization, then atomically replaces the ledger. The local history digest checks consistency. It confers no authority. A failed launch can still save edits to the shared prefix. Until the pointer changes, A remains the predecessor. Older ledgers without this field start from their recorded deployment. Re-run the approved transition to establish B. Never infer a prior B session.

For C, explicitly sign the path from B for fresh B and reused B installations. Also sign the full A, B history if a real A to B migration produced two generations. A further compatible rebuild from reused B must still name physical builder A for reuse. Matching only B can authorize a separately signed full migration, never transitive reuse. The ledger keeps one current deployment per generation. A real application or Wine change requires a new generation. An unavailable mandatory intermediate blocks the route until a qualified path is available.

Withdrawal of the mounted deployment always blocks it. A withdrawn or unknown physical builder prevents continued reuse and rollback of its prefix. A retired builder can support an already established prefix. A retired mounted deployment can continue an existing verified installation. New selection, advancement and rollback destinations require approval. A separately signed route to an approved clean seed may still recover data when a historical deployment is withdrawn. Restore the exact authorized parent app and runtime before requesting `flatpak run APP_ID --cage-rollback`. Coordinating a shared runtime rollback can affect other apps. Keep all required refs available.

### Recovering a local document

With `documents=[]`, each Wine prefix keeps its own files. After an update or rollback, close the app and keep its data directory intact. In Files, show hidden files and open `~/.var/app/<app-id>/data/<app-id>/`. Check `drive_c/users/Public/Documents` inside `prefix` and each directory under `generations/`, including interrupted trials. Copy saved documents under distinct names to a separate folder and compare them before choosing a version. Do not restore a whole prefix or run programs from it.

### Interrupted updates

If initial construction stops before its receipt is committed, retry the same
deployment or install an approved replacement with a signed direct transition
from that exact build. Cage preserves a promoted prefix and its original
construction identity. A private, empty partial directory left before its
ownership receipt was written is moved aside after authorization. Cage stops
on an unclaimed nonempty directory, conflicting evidence or a missing route.

The last committed generation supplies settings and determines which signed successor is eligible. An uncommitted editor trial supplies recovery data only. With A committed and an interrupted B, retry approved B or install a separately authorized A to D replacement. No B program runs to recover D. Restore a disconnected grant first. Existing mapped documents stay in place. With the Documents grant, Cage offers to import saved files from local Documents folders across Wine accounts into the workspace. Conflicts receive numbered names. Program files, ambiguous links and inconsistent receipts require manual review. Keep the entire app data directory and workspace, including the interrupted prefix, while restoring evidence or contacting support.

Every new trial uses a fresh candidate and must link its predecessor's recovery evidence before taking over the editor receipt. A successful trial promotes by replacing the committed pointer. The next quiescent launch can retire unchanged, uniquely owned runner files from recovered trials. Unknown files, local originals, changed files and rollback sources remain. Cage cannot reconstruct unsaved edits that the editor never wrote to disk.

Use a Flatpak extension only for a reusable component with a demonstrated independent update benefit, reliable distribution, bounded trust requirements and safe absence. Keep mandatory compatibility components in their qualified complete runtime. Authentication callbacks, mixed servicing, downstream dialog patches and third-party binary distribution remain outside this support claim.

## Building the private Tools extension

Keep the independently built directory limited to the native pressure-vessel wrapper,
its unruntime script and the UMU zipapp. Verify those builds against the reviewed
source locks. Run the original Valve verifier on the authenticated depot. In disposable
staging, use the same `runtime.shared_flatpak.apply_extra.prepare_prefix(extra)` as
installation, with the original depot at `extra/depot`. Keep the depot and staging
on one filesystem. Review the names, links and content of `extra/pv/stock-bin`.

Pass the two independently approved inventory digests to the publisher. Compute pins
during review using `digest_json(inventory_tree(helpers))` and
`digest_json(inventory_tree(stock_bin, state_snapshot=True))` from
`runtime.desktop_launch`. Never learn pins from the installation being authorized.

```python
from artifact.shared_flatpak import stage_tools

stage_tools(output, parent_ref, helpers, inventory_digest=approved_helpers,
            stock_bin=extra / "pv/stock-bin", stock_digest=approved_stock)
```

Export only the returned context. It contains the three executable files and
relative links. No stock bytes go into Tools. Overlay its files at the empty
`extra/pv/bin` in the review copy, preserving symlinks and matching Flatpak
deployment modes. Bind the whole assembled prefix and the actual ordered
extension commits with `policy.tools_approval` before signing the decision.
Repeat for each permitted parent and Tools deployment.

## Preparation identities

Each immutable payload binds its archive metadata, expected extracted inventory and all
installed preparation files. The installation hook uses only the standard-library
inventory module. A change to that module or the common bootstrap requires two new
branches. Launcher, display and Tools edits do not. A publisher moving from the earlier
full launcher bootstrap must publish the new payloads once.

Standalone desktop exporters seal the two complete source files as a single launcher.
The launcher hash changes once for this split. Retain old sealed exports for recovery
and qualify transitions for contracts that include the launcher hash.
