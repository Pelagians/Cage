# Core consolidation: qualification and disposition

Baseline: `8afc3e6c15b58c06883e3f0d8e9298242713d0aa`. Local qualification:
2026-11-29 UTC. This page separates new
executable results, retained historical evidence and open work.

## Public controls

| Capability | Status | Recorded result |
| --- | --- | --- |
| Installed CLI and resources | PASS | Clean wheels and console scripts on Python 3.11, 3.12 and 3.13, invoked outside the checkout. A development shim had shadowed the packaged module when the repository root was already on `PYTHONPATH`; the installed console script itself worked. |
| Python regression suite | PASS | 773 passed, 2 skipped and 280 subtests passed on each of Python 3.11, 3.12 and 3.13. Clean baseline on Python 3.12: 714 passed, 2 skipped, 278 subtests. The AppImage ELF probe lacks local tools; the opt-in namespace component probe passed when run separately. |
| Planned Linux output | PASS | `test_planned_linux_outputs_need_no_archive_and_cannot_execute` represents future output without reading an archive and refuses to execute the resulting plan. The actual execution and export still require verified Linux state. |
| Wine 11.0 paths and prefix | PASS | Installed Cage and rootless Podman; AMD64 and PE32 `cmd.exe` report the expected architectures and their PE headers agree. Both resolve a mixed-case working directory, reopen the three win64 hives and query a registry value set during build. Both read the one Unicode/space-containing grant but are unable to overwrite it or read its sibling or `Z:\etc\passwd`. |
| Return code and output | PASS | Both successful tasks return 0; AMD64 negative control returns CLI/task/container **37/37/0** despite matching fresh output bytes. The source prefix contains a stale matching output which must first be removed. See `tests/smoke-core-runtime.sh` and `tests/fixtures/cage-core-case.cmd`. |
| CFW 1.0.7 on the pinned public Wine 11.0 producer | PASS for the bounded workload | With identical `NO_PROXY`/`no_proxy` aliases present, Cage verified and adopted the foundation, queried Chocolatey, installed and uninstalled the real local nupkg, installed `7zip.install` 26.6.0, and sealed. The installed 7-Zip then created and tested an archive through the installed Cage CLI, with CLI/task/container **0/0/0** and exact output SHA256 `05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc`. A separate direct headless launch did not complete in 90 seconds. The advisory Chocolatey version query through CMD returned 1; direct query passed. |
| OCI transport | PASS for the native fixture; PARTIAL for Wine | Cage exported a four-layer native control by exact config ID, verified it, imported into a genuinely empty rootless store and executed the exact config. Corrupted/missing layers, diff-ID mismatch, wrong platform/config and mutable import tag are covered by negative tests. Public Wine 11.0 also built and executed after a clean-store OCI load using the resulting config explicitly; its OCI manifest and all 39 installed layer identities were verified. Docker-to-OCI conversion changed its original config digest, so this is not an identity-preserving export of the original producer. The transport helper rejected that substitution. |
| Wine Mono 10.4.1 | PARTIAL | The recovered stager verified the public 39,590,692-byte archive and staged 3,374 archive entries / 236,185,939 bytes, with PE32 and AMD64 runtime files checked. Fresh unsuppressed boot and managed execution are not qualified. |
| Build process output | PASS for native controls | An engine-like process exits 37 while its child keeps the output descriptor open. Capture retains the exit and partial output and ends after a one-second drain window. A still-running process instead reaches the configured timeout. This does not qualify all Wine descendants or persistent session cancellation cases. |
| Scheduled runtime discovery | PASS locally; CI NOT TESTED | Live discovery observed 577 tags across the five source families. It selected Wine Development 11.23, Soda 11.0-10, Soda Experimental 11.0-39, Caffe 10.0 and McSoda 11.0-4 at the time of the run. Moved and deleted tags fail tests. Candidate execution/promotion is not implemented. |
| macOS, Flatpak, AppImage and hosted GUI | PARTIAL | PR [#24](https://github.com/Pelagians/Cage/pull/24) has a separate successful [Apple Silicon proof](https://github.com/Pelagians/Cage/actions/runs/40276729487). Fifteen PR #24 tests also passed locally on Linux. No new native macOS, Flatpak, AppImage or browser session was run on this series. Docker is represented in CI but was not independently available on the local host. |

The native and Wine tests used separate writable stores. Storage figures are
allocated filesystem bytes (`du -sx --block-size=1`, which deduplicates hard
links within the inventory), not apparent file lengths or a transient peak.

| Rootless Podman 6.2.0 sample | Before create | After create | After remove |
| --- | ---: | ---: | ---: |
| Warm keep-id; native image in an additional store | 122,880 | 163,840 | 151,552 |
| Explicit private identity UID and GID maps; same native image in an additional store | 122,880 | 3,973,120 | 151,552 |
| Warm keep-id; native image in the local overlay store | 271,458,304 | 271,474,688 | 271,462,400 |

Both working modes used a distinct child user namespace, a read-only image
root, no network and dropped capabilities. Native controls observed effective
capabilities zero, `NoNewPrivs: 1` and `Seccomp: 2`. The explicit identity map
used UID/GID 1000, which maps to the rootless parent's subordinate UID/GID for
that account. Podman rejected `--userns=private` without required mappings, and
rejected using it together with explicit maps.

For the cold Wine control, the local overlay store went from **5,310,656,512**
allocated bytes after import to **9,907,806,208** after a keep-id run and
automatic container removal. A separate writable store with a read-only
additional image store used **155,648** allocated bytes after the CFW build
and removal on this host, which already had the applicable cached mapping.
Those figures do not establish an atomic cache-reuse guarantee. Dedicated
overlay, `keep-id`, and existing SELinux/mount policy remain production
defaults; the explicit mapping comparison changes only the native fixture.

## Recovery disposition

| Component | Source | Original defect / retained evidence | Disposition and owner |
| --- | --- | --- | --- |
| Installed entrypoints and planning | `cmd/cage.py`, `runtime/launcher.py`, `tests/test_install_packaging.py`, `tests/test_ordered_architecture.py` | Recovered shim precedence and premature future-archive check | Adopt / adapt, Cage |
| Windows paths | `core/windows_paths.py`, `core/windows_normalize.py`, `core/build_step.py`, `core/modules/{files,dll,check,extract,install,paths}.py`, `artifact/inspection.py` | Case-colliding directory layout with split DLLs; no reusable general normalizer was located | Implemented the shared resolver and explicit copy repair. Prefix/checkpoint trust, REG target paths and non-disposable working-directory policies still require review, Cage |
| CFW consumer and display | `core/chocolatey/assets/{windows-environment,build-session}.py`, `builder/{pipeline,executor}.py`, `runtime/container_init.py` | Duplicate aliases and missing client display at a real lifecycle boundary; independent connection and readiness pipe controls | Adapt, Cage. New compositor environment publication belongs to Pelagian Shell |
| Prefix durability | `core/wine_prefix.py`, `builder/pipeline.py`, `artifact/inspection.py` | Reproduced build can otherwise seal a prefix with no registry hives | Adapt, Cage |
| Status, receipts, scoped inputs | `runtime/{launcher,receipts,task_status}.py`, `tests/test_{receipts,task_status,suite_runtime}.py` | Container success masked task 37; stale output and parent directory grants were insufficient | Adapt, Cage. Other carrier/export document paths remain separate |
| Source-built Wine and OCI | `runtime/catalog.py`, `runtime/providers.py`, `container/oci_transport.py`, `container/runtimes/wine/` | Historical source-built 11.21 exercised PE32/AMD64 across an empty store using its exact config, installed payload and patch manifest | Adopt generic OCI transport. Investigate public source producer independently of private patch/config locks, Cage/Wine |
| CFW 11.21 | `core/chocolatey/assets/runtime_artifact.py`, `runtime/providers.py` | Historical local import checked all 11 proofs and ran fresh consumer lifecycle and both Synchro wrapper views | Keep historical candidate private. Define a versioned public producer/carrier binding with CFW; do not port the experimental private trust exception |
| i386 graphics | `container/runtimes/wine/Dockerfile` | Public 11.0 inspected here lacks `libxcomposite1:i386`; historical workaround verified loading with a separate carrier | Investigate the dependency in a candidate with readable rendered pixels, Cage/Pelagian Shell/Wine |
| Locked Mono | `container/runtimes/wine/mono/{Dockerfile,lock.json,provision.py}` | Two historical byte-identical overlay builds. The later unsuppressed test was denied at a pre-start storage gate (5,933,883,392 allocated-byte delta) before Wine executed | Adapt opt-in stager; managed execution and Gecko remain separate gates, Cage/Wine |
| Process and storage forensics | `builder/executor.py`, `artifact/storage.py`, `runtime/container_state.py` | Historical epoll fdinfo could exceed the observer's per-file read bound; a mapped-layer cold create can allocate gigabytes; cache observation is not an atomic reuse guard | Adopt the general output-drain correction. Retain the campaign observer, privileged quota and evidence protocols privately. Production storage qualification remains open |
| Imported diagnostic foundations | `artifact/inspection.py`, `artifact/checkpoint.py`, `runtime/desktop_launch.py` | Historical diagnostic import guards and displaced-reference artifacts were explicitly local-only and non-distributable | Retain private implementation/restrictions; integrate a generic import only after a synthetic provenance and lifecycle proof |
| Suite, desktop and graphical integration | `artifact/desktop.py`, `runtime/desktop_launch.py`, `runtime/launcher.py` | Named OCI entrypoints exist. Historical Notepad++ passes visible editor, local input/clipboard, save and local reconnect; window resizing is still incomplete. Native macOS has its own PR | Continue independently in milestone III. GUI and suite-specific private observations stay private |
| Runtime portfolio | `runtime/catalog.json`, `runtime/release_discovery.py`, `runtime/runner_catalog.py`, `.github/workflows/containers.yml` | Manual candidate discovery and implicit partial qualification | Adopt source monitoring. Investigate separate Raven backend, Soda assets, Wine Development producer, Valve Proton justification, WineHQ macOS and remaining runners before exposure |

Reproduce the installed-workflow check with `pip wheel --no-deps .`, install the
wheel in a clean virtual environment, run `cage --help` and `python -I -m cage`
outside the checkout, and run `python -m pytest tests -q` from a clean source
checkout. From a host with a locally available Wine 11.0 carrier and installed
Cage, run `CONTAINER_ENGINE=podman bash tests/smoke-core-runtime.sh IMAGE`.

To reproduce the CFW workload with access to the public package feed:

```sh
cage build tests/fixtures/cage-cfw-7zip.cage.json --engine podman --output proof-dist
cage run proof-dist/cfw-7zip-verified-1 --engine podman --graphics headless \
  --receipt C:/CageReceipts/verified.txt \
  --receipt-sha256 05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc \
  --receipt-output ./cfw-proof-receipt
```
