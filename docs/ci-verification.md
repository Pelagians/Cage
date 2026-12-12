# CI verification and runtime maintenance

`Cage verification` is the public PR entry point. It tests GitHub's merge
revision with read-only permissions. It cancels superseded runs for the same
PR number, including fork PRs. Revision-unique concurrency groups keep
post-merge and comprehensive runs independent. Single-lane dispatches and
the runtime-maintenance workflows have their own lifecycle.

| Tier | Entry point | Coverage |
| --- | --- | --- |
| Source verification | Relevant PR or push to `main`; `Tests` dispatch | Python 3.11–3.13 complete regression, installed-wheel smoke and package data, workflow and shell syntax. The native component job checks the actual namespace boundary on Ubuntu 24.04. |
| Change-driven integration | `Cage verification` on PRs; individual dispatches | Local OCI carriers, Flatpak, AppImage, ARM Wine/FEX, Chocolatey lifecycle and public packages, capability and compositor probes, onboarding, update, signed installed lifecycle and migration/rollback. |
| Comprehensive public qualification | `Cage verification` with `full: true` (the default), or its weekly schedule | Every public lane, the full six-row universal Wine catalog, separate architecture lanes and the FEX source reproduction. |
| Runtime maintenance | `containers.yml`, `local-cfw-qualification.yml`, `mono-foundations.yml` | Exact upstream discovery, plain candidate proofs and eligible publication; independent gated Framework and Mono workers, receipt verification, recovery and unchanged-input handling. |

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
| Chocolatey shim, verified package acquisition or CFW compatibility input | Source/native components and Chocolatey lifecycle and public package proofs |
| Mono producer | Source/native components; private Mono proof is separate |
| AppImage adapter | Source, AppImage, capabilities, onboarding, updates, migration and installed lifecycle |
| Flatpak producer | Source, Flatpak and downstream AppImage/ARM, capability, state and installed lanes |
| ARM runtime adapter | Source, ARM, AppImage, onboarding, updates and migration; pinned FEX source inputs also rebuild the guard |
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

## Before and after

The #32 PR baseline (`7eae966`) executed 11 workflows: 38 successful jobs,
7 skipped, 410.0 summed active job minutes and 82.2 elapsed minutes from
first job start to last finish. Its branch push also started eight workflows:
13 successful and 7 cancelled jobs accounting for 266.1 active job minutes.
Those durations are from Actions job timestamps, including job setup but not
queue time before the first job or any billing multiplier. They are not
charges. Runner labels were `ubuntu-latest`, `ubuntu-24.04`, and
`ubuntu-24.04-arm`. The sampled 150 pre-change workflow runs comprised 76 PR,
71 push and 3 scheduled runs.

| Workflow definitions | Prior public scheduling | Consolidated scheduling |
| --- | --- | --- |
| Tests | PR + main push + dispatch | Planner or direct dispatch |
| OCI catalog and runtime maintenance | PR + main push + schedule + dispatch | Local read-only catalog proof via planner/dispatch; original maintenance and eligible publication run independently |
| Capability parity and signed installed lifecycle | PR + branch push + dispatch | Native component check for source changes; functional and installed jobs separately planned; direct dispatch retained |
| Flatpak, AppImage, ARM Wine/FEX | PR + branch push + dispatch | Change-driven or full plan; direct dispatch retained |
| Chocolatey lifecycle and public packages | PR + main push + dispatch | Change-driven or full plan; direct dispatch retained |
| Onboarding, export updates and runtime migration | PR + branch push + dispatch | Change-driven or full plan; historical stress/capture inputs remain direct dispatches |
| MyHarmony application workload | Branch push + dispatch | Local proof script only; no hosted workload |
| Private native CFW and Mono | Restricted maintenance schedules/dispatch and existing Mono main trigger | Existing independent gates |

Only one workflow starts for an ordinary PR revision. The previous #32 PR
executed 14 full Python suites;
the new cohort executes three, once per supported interpreter.

Release and migration proofs remain expensive: they independently construct
and run signed installed packages, validate generations and recoveries, and
exercise both x86_64 and ARM on real workers. Ordinary PR selection can avoid
irrelevant proofs. Windows workload, signing, state isolation and actual
adapter behavior remain independently attributable.

## Public evidence boundary

No public compatibility prefix, Chocolatey bundle, generated Flatpak/AppImage
package or complete mixed Flatpak store is shared by these workflows. Stores are
job-local; intentionally warmed inputs within a single proof still go through
the application's integrity checks. CI uploads logs, receipts, metadata and the
repository-source Windows parity probe used as an input to its consumer jobs.
The installed wheel stays local to the test worker. Plain OCI registry
qualification and promotion retain their existing independent success gates.
