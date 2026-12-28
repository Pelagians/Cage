# Authorized private Mono maintenance

## Provision and admit the worker

Owner action: authorize one dedicated Linux x86_64 worker and the exact
third-party inputs before enabling the job. An Ubuntu 24.04 VM can host a
rootless OCI worker with its normal AppArmor and namespace policy. Use
separate VMs or isolated services and accounts for managed desktop tests:
the worker has Podman and private build inputs, whereas the consumer should
prove launch without them. Do not share their state, Podman graph, profile,
display sessions, credentials, or input mounts.

1. Provision at least 4 vCPUs, 24 GiB RAM (16 GiB must be available at
   admission), and enough persistent storage for qualified evidence and
   failed attempts. Admission floors are **32 GiB** free for state,
   **12 GiB** free for the rootless Podman graph, **4 GiB** free for
   executable runner scratch, summed for any shared filesystem. Start
   with at least 100 GiB dedicated disk space; monitor growth and free
   space rather than expiring the selected proof or retained recovery data.
2. Create a regular service account with assigned subordinate UID/GID
   ranges and rootless Podman, a supported OCI runtime, and the rootless
   overlay/network prerequisites for the distribution. On Ubuntu include
   `podman`, `crun`, `uidmap`, `fuse-overlayfs`, `slirp4netns`,
   `python3-venv`, `python3-pip`, `7zip`, `xz-utils`, `curl`, `jq`,
   `skopeo`, `gh`, `git`, `util-linux`, and `time`. Do not globally
   disable AppArmor or unprivileged namespace restrictions. If Podman
   needs a local AppArmor adjustment, obtain a guest-admin review for
   the specific executable and verify rootless bind/exec/shutdown.
3. Set up a canonical owner-only state directory and separate graph and
   runner scratch. Do not reuse a desktop user or public CI graph.

   ```sh
   umask 077
   install -d -m 700 "$STATE" "$STATE/vendor" "$STATE/wheelhouse" "$SCRATCH"
   podman info --format '{{.Host.Security.Rootless}} {{.Store.GraphRoot}} {{.Host.OCIRuntime.Name}}'
   bash scripts/check-mono-worker.sh "$STATE" "$SCRATCH"
   ```

4. Transfer the reviewed exact source/vendor inputs and the dependencies
   named by `cage foundations --mono-foundation --exact-image "$IMAGE"`.
   Supply the original filenames, verify each SHA-256, and keep the
   contents private. Preload the **exact** referenced carrier and SDK
   OCI manifests into the worker's rootless graph; compare both their
   manifest and config to the plan before admission. Provision an
   offline wheelhouse for the installed build Python with the declared
   build backend/wheel and PyYAML; include their dependencies. Rehearse
   `pip wheel --no-index --no-deps --find-links "$STATE/wheelhouse" .`
   and `pip install --no-index --find-links "$STATE/wheelhouse"` of the
   resulting wheel, then run the installed CLI outside the checkout.
5. Permit the worker's approved endpoints only: GitHub Actions API and
   runner service, GHCR read paths for carrier discovery, and the
   reviewed Chocolatey/public payload hosts for the workload's verified
   package acquisition. Stage the SDK and foundation inputs through the
   private acquisition path instead of granting producer network access.
   Qualification controls package authority; provisioning-specific URLs
   and auxiliary redirects must be checked against exact receipts.

## Owner enrollment and first dispatch

Register using a short-lived owner-generated token for runner group
`cage-mono-qualification` (restrict to this repository and the trusted
workflow on `main`; labels `self-hosted`, `linux`, `x64`). Use an
official runner package whose digest and version were verified. Do not
allow pull request jobs to use this worker. Create `mono-authorized-qualification`
with `main` deployment branch restrictions and an independent required
reviewer; disallow self-approval where supported. Use the organization
runner-group settings if the repository does not expose group management.

Set the protected environment variable `CAGE_MONO_QUALIFICATION_STATE`
to the canonical state path. After approval of the worker and private
inputs, set the repository variable `CAGE_MONO_QUALIFICATION_ENABLED=true`.
Keep `CAGE_MONO_QUALIFICATION_AUTOMATIC` unset until the reviewed manual
qualification passes. Dispatch **Qualify Cage Mono foundations** on
`main`. Leave `include_experimental`, `historical_definition`, and
`replay_ordinary_chocolatey` false for the first current-carrier run.
Unknown current carriers must fail individually without affecting another
family's proof. Turn on the ordinary comparison only after that run
qualifies the exact Stable carrier and the public package assertions
and inputs for the comparison have been reviewed.

Review the worker capacity, wheel hash, exact carrier resolution, producer,
application and lifecycle receipts for the chosen attempt. Consider the
unchanged-input manual dispatch next: it should verify the exact existing
cache/producer, app, and lifecycle proof and record a no-op. Only after
the reviewed results and recovery rehearsal should the owner set
`CAGE_MONO_QUALIFICATION_AUTOMATIC=true` for scheduled or main-push runs.

## Current and historical images

Run `python scripts/audit-promoted-mono.py` with Cage installed to compare
live Linux amd64 images with the [reviewed targets](../foundations/runner_contracts.py).
Add `--include-experimental` for Soda Experimental. A changed channel requires
review and a fresh proof. Move its previous entry to `RETAINED` and record
the new exact manifest, config and loader inventory in `CURRENT`. Verify
the candidate ID and source revision for upstream builds. Run the **Tests**
workflow with `management` enabled to exercise the public inputs on hosted
runners. The private application checks remain separate.

The original Development, Soda and Soda Experimental images in
[`runners.json`](../foundations/runners.json) came from private validation
archives. Current qualification does not require those archives.
Use `historical_definition` only for a deliberate replay with the original
images preloaded. A missing original blocks that replay. Never retag a
replacement or reuse another image's receipt. Framework retains its own
original image and archive requirements.

## Recovery and retained proof

Each workflow run holds the private state lock and retains distinct
attempt directories. Never replace an application's historical binding
while repairing maintenance. The selected proof advances atomically only
after producer, workload, and lifecycle verification passes. On a cache
checksum failure, the worker holds the per-key lock, retains the damaged
directory beside the original key, and requalifies into the absent key.
An unsafe path or OS permission error stays blocked. An interrupted
producer is recovered only with its exact ownership label; investigate
ambiguous containers or mount ownership manually rather than pruning
the graph. Do not delete the prior selected proof or damaged/interrupted
records to make a retry pass. Copy approved evidence privately and keep
the selected symlink and its target when rotating storage.
