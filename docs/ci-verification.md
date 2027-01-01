# CI verification and runtime maintenance

See [qualification storage](qualification-lifecycle.md) for invocation ownership,
evidence, failure recovery and the bounded cross-architecture storage check.
The pytest job uses a short private base and records the combined log. Modern
pytest releases successful test directories by default. For a single local
debug run use `-o tmp_path_retention_policy=all` and, if using the supervisor,
`CAGE_TEST_KEEP=1`.

`Cage verification` is the public PR entry point. It tests GitHub's merge
revision with read-only permissions. It cancels superseded runs for the same
PR number, including fork PRs. Revision-unique concurrency groups keep
post-merge and comprehensive runs independent. Single-lane dispatches and
the runtime-maintenance workflows have their own lifecycle.

| Tier | Entry point | Coverage |
| --- | --- | --- |
| Source verification | Relevant PR or push to `main`; `Tests` dispatch | Python 3.11–3.13 complete regression, installed-wheel smoke and package data, workflow and shell syntax. The native component job checks the actual namespace boundary on Ubuntu 24.04. |
| Change-driven integration | `Cage verification` on PRs; individual dispatches | Local OCI carriers, Flatpak, AppImage, ARM Wine/FEX, capability and compositor probes, Notepad++ application updates, signed installed lifecycle and synthetic runtime migration/rollback. |
| Comprehensive public qualification | `Cage verification` with `full: true` (the default), or its weekly schedule | Every public lane, the full six-row universal Wine catalog, separate architecture lanes and the FEX source reproduction. |
| Runtime maintenance | `containers.yml`, `framework-qualification.yml`, `mono-foundations.yml` | Exact upstream discovery, plain candidate proofs and eligible publication; independent gated Framework and Mono workers, receipt verification, recovery and unchanged-input handling. |

The wheel and sdist include application build/runtime consumers, metadata and
notices. Runtime candidate discovery/production and CI proof scripts require
a checkout with their build contexts. The ARM64EC guard binary is excluded
from source distributions: the source-only test covers refusal without it,
and the exact-input test uses `CAGE_FEX_TERMINATION_GUARD` or the checkout
artifact. From an unpacked sdist with pytest and Cage's dependencies, run
`python -m pytest tests/test_arm64ec_runtime.py -k test_guard`. The full test
matrix needs a checkout. See the [rebuild instructions](arm64-shutdown.md).

Default-branch pushes repeat source checks on the integrated revision; public
runtime workloads are selected on PRs and run comprehensively on schedule or
dispatch. Plain carrier validation/publication on `main` remains independently
triggered. No verification workflow grants qualification to a different
revision or OCI digest. For a release candidate, dispatch comprehensive
qualification against its exact branch and check that the run's `headSha`
is the candidate SHA. PR checks are a separate integration result. Evaluate
the existing evidence contracts for each selected lane.

## Application and infrastructure fixtures

- Notepad++ exercises real X11/Wayland desktop behavior, documents, settings,
  menu/file handling, and versioned Flatpak and AppImage update/rollback.
- 7-Zip checks real Chocolatey installation, registry/version evidence and
  independently extracted archive contents. jq checks generated shims and
  exact headless output. The Mono producer also upgrades a synthetic package
  to check shim replacement without requiring two external package releases.
- Small Windows probes exercise Wine 10 → 11 migration and rollback, managed
  state, capability enforcement, MSI/restart, COM, DLLs, and PE32/AMD64.
  ARM64EC, FEX, signed delivery, and protected foundations retain independent
  admission and proof requirements. Tests use the normal CLI and job-local
  artifacts; a recipe and expected output are the usual extension points.

## Dependency map

The authoritative map is [`.github/ci/impact.py`](../.github/ci/impact.py).
It unions the effects of matching inputs and reports an explanation for each
selected and omitted lane. Missing inputs, a stale or unavailable ancestor,
an empty diff and unknown paths select all lanes in integration mode. Added,
deleted and renamed paths are classified from a NUL-delimited tree diff;
renames contribute both old and new paths. PRs use the tested merge revision
and its event base, and pushes compare the event's previous and current
revisions. If the planner itself crashes, its workflow fails.

| Example change | Selected in PR CI |
| --- | --- |
| Documentation | Planner only |
| Chocolatey shim, verified package acquisition or foundation input | Source/native components and relevant OCI and desktop lanes; protected `mono-foundations.yml` exercises the live source-XDT lifecycle |
| Mono producer | Source/native components and affected OCI and desktop lanes; protected source-XDT proof is separate |
| AppImage adapter | Source, AppImage, capabilities, updates, migration and installed lifecycle |
| Flatpak producer | Source, Flatpak and downstream AppImage/ARM, capability, state and installed lanes |
| ARM runtime adapter | Source, ARM, AppImage, updates, migration and native Wayland; pinned FEX source inputs also rebuild the guard |
| Native compositor, permission policy or application storage | Source, affected native/container/desktop adapters and installed/state proofs |
| Shared manifest, recipe/build contract or catalog | All functional lanes; exact Dockerfile changes can narrow carrier rows |
| Planner, unknown inputs or incomplete diff | Comprehensive coverage |
| Explicit full | Comprehensive coverage regardless of the diff |

`runtime.ci_selection` retains catalog row filtering for equivalent
Dockerfile and probe-only changes. Shared, unknown or changed catalog inputs
select every row. The local carrier workflow and the independent publication
workflow use the same carrier probes. An unaffected skip, a cancellation,
a blocked dependency and a failed workload do not satisfy a qualification
gate; selection alone never reuses a receipt.

## Public evidence boundary

No public compatibility prefix, Chocolatey bundle, generated Flatpak/AppImage
package or complete mixed Flatpak store is shared by these workflows. Stores are
job-local; intentionally warmed inputs within a single proof still go through
the application's integrity checks. CI uploads logs, receipts, metadata and the
repository-source Windows parity probe used as an input to its consumer jobs.
The installed wheel stays local to the test worker. Plain OCI registry
qualification and promotion retain their existing independent success gates.
