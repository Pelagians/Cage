# Linux qualification

Give each outer invocation one fresh workspace, including producer stores, cloned homes
and runtime construction. Run concurrent trials as separate processes. For example,

```sh
umask 077
export CAGE_TEST_SCRATCH="$PWD/.cage/scratch"
python scripts/qualification.py --private-home --require refs.txt -- \
  sh -ec 'flatpak --version >"$CAGE_TEST_EVIDENCE/refs.txt"
          flatpak list --user >>"$CAGE_TEST_EVIDENCE/refs.txt"'
```

The CLI keeps the current directory. Put scratch in `$CAGE_TEST_WORK` (also `TMPDIR`).
Revision state is private. `--private-home` isolates HOME, XDG data, configuration,
caches and Flatpak stores while preserving the session runtime for portals.
Enforce disconnection separately. Keep cold stores, repos and signing keys independent.
Only borrow verified inputs compatible with the trial. For example, managed Mono imports
and rechecks just the pinned platform from `--flatpak-store` or `FLATPAK_USER_DIR`.

From Python use `with qualification(evidence, "result.json", "launch.log") as work:`
in the main thread. Pass paths to helpers. Use scoped temporary directories for short
operations. Keep prefixes and rollback packages through the last relaunch. Once evidence
is safe, release completed stages early with `retire_stage(path)` or
`python scripts/test-storage.py --retire-stage "$stage"`. Stop children and unmount first.
Retire an export as a unit after pruning. A stage inside a protected build context
is refused even when the producer has exited or the storage receipt is missing.

## Evidence and recovery

Use a fresh `--evidence` outside all scratch. The default is a new folder in
`dist/qualification/` or the parent proof's evidence. Save original logs, screenshots,
unique inputs, revision, patch, reproduction command and identities here. Use relative
references. Keep secrets out of logs. For manifest checks alone use `--check-inputs`
with specialist or managed Mono. For builds, including failures, use

```sh
python scripts/collect-proof-evidence.py --source "$bundle" --destination "$proof/bundle" \
  --build "$recipe" --workspace "$CAGE_TEST_WORK"
```

For existing bundles use `--bundle` in place of `--build …`. Save unique staging
diagnostics before calling `prune_export(context, receipt)` while the artifact is live.
`python scripts/test-storage.py "$context" "$proof/storage.json"` also saves the original
package sidecar. Both use [locked staging cleanup](storage-controls.md).

The proof checks semantics. Repeat `--require` to check freshness, content, JSON parsing
and flushing. Ordinary failures leave traces and release scratch. Raise `EvidenceError`
or touch `$CAGE_TEST_WORK/.retain` for missing diagnostics. Set `CAGE_TEST_KEEP=1` for
one debug run. Ordinary Mono saves the last 256 KiB of failed build stdout and
collects up to 16 MiB of bundle records. Missing or oversized diagnostics keep
the workspace for review. Shutdown and explicit production pruning tests still run.

Inspect `qualification.log` and `command.log` after failure or interruption. Resume
pending Cage operations inside the retained environment or rerun with fresh paths.
Once stopped, preserve missing evidence and remove linked checkouts with Git. Review
children before producers. Before a nested proof starts, it pins the producer’s
inputs with a separate `.consumer-*` link in the producer workspace. Successful
retirement clears that link. After a crash, follow the link to the child’s
`.owner` for its evidence path. Retire that child first. Reviewed producer
retirement accepts dangling links once the child roots are gone. Registration and
retirement lock the producer root. If registration reports contention, check that
the required inputs still exist before starting a fresh consumer.

Before moving anything, run on the original host and account

```sh
python scripts/qualification.py --retire "$evidence"
```

Automatic cleanup checks locked staging against the cleaned export receipt
and preserved provenance. It also verifies committed generation and recovery
claims, including the runner’s required editor receipt, even when markers have
disappeared. Explicit retirement releases even incomplete work after review. Both paths check ownership, mounts, open files and locks. A read-only `.ref`
can support shared runtime use but cannot provide the exclusive record lock required
for deletion. Hardlinked aliases share one flock. The runner takes record locks
after file inspection and holds both kinds through deletion. Keep immutable inputs outside scratch. Never change their permissions.

The command wrapper records its private process group in `command-group.json`.
The runner allows up to ten seconds for both the group and inherited command
log lease to drain before checking results, recording completion, measuring
evidence or deciding whether to retain scratch. Explicit retirement refuses immediately while either is busy.
Recovery never signals a recorded group. A reused group number can delay cleanup.
Inspect missing records and older runs without a group receipt manually. A detached
service outside the group with no open files or lease cannot be detected reliably.

## Budget and verify

Check free bytes and inodes. Set `--minimum-bytes` for expansion, `CAGE_TEST_RESERVE_BYTES`
for concurrent writers and `CAGE_TEST_METADATA_BYTES` for Btrfs metadata. These margins
default to zero and allocate nothing. Recheck with `check_space(path, minimum_bytes)`.
Check unallocated space, metadata commitments and global reserve manually if unavailable.
Reflinks consume metadata. Stop under pressure.

With user namespaces, Flatpak and verified DXVK and VKD3D-Proton inputs, run a fresh
offline staging, install, launch and uninstall cycle on either architecture with

```sh
unshare --user --map-current-user --net python tests/qualify-storage.py \
  dist/qualification/cycle-01 "${XDG_CACHE_HOME:-$HOME/.cache}/cage"
```

Report evidence and residuals separately. `peakFreeDrop` samples the filesystem every
250 ms, includes other writers and can miss short peaks. Logical and stat-block counts
deduplicate hard links within a tree and cannot establish exclusive bytes.
