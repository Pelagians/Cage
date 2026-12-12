# Cage core hardening and runtime qualification

## Windows paths and recipe files

The builder and bundle verifier resolve Windows path components using existing
spelling. A case collision is an error even when one name exactly matches the
request. `C:/`, `c:\` and mixed separators work. `System32` and `SysWOW64` stay
separate. The comparison uses round-tripping UTF-16/BMP case pairs; it does
not expand `ß` into `SS` or normalize decomposed Unicode. The policy matches the
Wine 11.0 invariant case table. Older runners can use earlier Unicode tables.

`files` mappings, DLL targets, C: file checks, C: installer paths, and declared
media paths use the shared resolver. Disposable Wine launches also resolve
an explicit C: `workingDirectory` before starting the application. An ISO
drive must be active and its `dosdevices` link must still match the declared
mount. Linux outputs and staging paths retain POSIX semantics.

```sh
cage prefix audit /path/to/prefix
cage prefix normalize /path/to/prefix --dry-run > normalization.json
cage prefix normalize /path/to/prefix --output /path/to/new-drive_c > applied.json
```

The commands take the prefix directory that contains `drive_c`. Audit and
dry-run do not modify the tree. Copy mode requires an absent destination outside
the source prefix. Run it on a quiescent source. It produces only a normalized
`drive_c` copy and a JSON mapping on stdout. It does not adopt or publish an
external prefix. Complementary directories and byte-identical files with
matching modes can share a destination; the manifest names all source entries
and records the resulting file hashes. Mixed file/directory groups, differing
bytes or access modes, special objects, and links block the copy. Review the
manifest before using the copy. `--case-sensitive C:/Canonical/Dir` makes
children of that exact directory compare literally for these commands; it
does not change filesystem attributes or the build's default case policy.

Use `content` instead of `source` in an existing `files.mappings` entry for a
UTF-8 XML, JSON, INI, REG or other text file:

```yaml
modules:
  - type: files
    mappings:
      - target: C:/Setup/config.xml
        content: |
          <Configuration mode="quiet"/>
```

Cage writes the exact UTF-8 bytes, including any final newline in the recipe,
and records size and SHA256 in the build plan. The text is limited to 64 KiB
per file. It is part of the manifest and build provenance; keep credentials
and other secrets out of recipes.

## Bounded tasks and prepared foundations

Universal Wine container builds verify that the X11 client can connect before
starting Wine. The legacy-carrier fallback finds the container-private socket;
it does not forward a host display. The present compositor contract belongs to
Pelagian Shell. Cage's build probe is a consumer-side compatibility path for
already shipped images. The historical prepared-runtime contract collapses
identical proxy aliases and refuses conflicts without logging their values.
[Foundation provenance](licensing/foundation-distribution-readiness.md) records that
verification boundary; [beta readiness](beta-readiness.md) describes current
foundation selection.

Before sealing a Wine prefix, the builder waits up to 60 seconds for its owned
wineserver, then checks that `system.reg`, `user.reg` and `userdef.reg` agree on
the prefix architecture. Bundle verification repeats the registry check; a
previously sealed directory missing required hives must be rebuilt from its
inputs.

Container builds and universal headless tasks require fresh execution statuses. Use `--bounded`
to request the same behavior for a Selkies launch. A bounded run defaults to
600 seconds; `--timeout` selects a different limit. On timeout, the result
distinguishes an observed task exit from an unfinished container session.
Cage attempts a bounded stop and falls back to removal of only the container
identified by the current invocation.
For exact output checks on disposable Wine prefixes:

```sh
cage run ./dist/my-app-1 --graphics headless \
  --receipt C:/CageReceipts/result.txt --receipt-sha256 <sha256> \
  --receipt-output ./new-run-receipt
```

The receipt directory must be new, with an existing parent outside the
bundle. Cage removes any stale file at the selected C: path in the disposable
prefix, independently verifies up to 4 MiB of output, and records application
stdout/stderr separately from session logs. A byte match never waives task or
container failure. A receipt verifies the expected bytes; it does not confer
trust on the program that produced them.

For disposable universal Wine launches, pass explicit input files after the
options. Read-only inputs are mounted individually and mapped under
`I:\<index>\<filename>`. Cage refuses an already occupied I: drive. The
existing `--writable-files` option explicitly grants each supplied file's
parent directory and permits applications that save by replacing a file.
Persistent generations, ARM64EC and desktop exports retain their own
document contracts. Their equivalent I: and concurrent-launch qualification is
outstanding.

## OCI transport and candidate discovery

```sh
cage container export-oci IMAGE runtime.oci \
  --config sha256:<config> --architecture amd64
cage container verify-oci runtime.oci \
  --config sha256:<config> --architecture amd64
cage container import-oci runtime.oci --archive-sha256 <archive-sha256> \
  --config sha256:<config> --architecture amd64
cage runners discover --limit 1
```

Export and import use the selected local Podman store. An OCI export refuses
conversion that changes the pinned config. An import requires the archive
checksum as well as the config/platform, verifies each blob and diff-ID, and
then checks the engine's installed config and rootfs. The archive checksum,
source manifest, transport manifest, config, and layer identities are separate.
Application launch by an imported config needs an explicit immutable config
binding. There is no tag fallback for an absent registry digest, and a
CFW producer's manifest-digest contract cannot be replaced with a config
reference.

The existing runtime workflow has a scheduled source-discovery job for Wine
Development, Soda, Soda Experimental, Caffe and McSoda. It compares against the
previous retained run and rejects moved or missing upstream tags. It emits
source commit and tag-object identities with capability statuses of
`NOT TESTED`. An observed Git object does not authenticate binary release
assets. The discovery job does not build, execute, or promote them.

An opt-in [Wine Mono stager](../container/runtimes/wine/mono/provision.py)
verifies the public Wine Mono 10.4.1 archive and records the staged payload
manifest. The companion Dockerfile takes an explicit Wine Stable 11.0 carrier
reference and stages the payload without running Wine:

```sh
mono=container/runtimes/wine/mono
mkdir -p work/mono-context/rootfs/opt/wine-stable/share/wine
python3 "$mono/provision.py" --archive ./wine-mono-10.4.1-x86.tar.xz \
  --output work/mono-context/rootfs/opt/wine-stable/share/wine/mono \
  --receipt work/mono-staging.json
podman build --network none --pull never --file "$mono/Dockerfile" \
  --build-arg CAGE_WINE_BASE_IMAGE=sha256:<exact-carrier-config> \
  --tag localhost/cage-wine-mono:11.0-candidate work/mono-context
```

The existing Cage Wine boot policy still suppresses interactive Mono and Gecko
bootstrap. The staged archive is qualified independently of unsuppressed
fresh-prefix or managed application execution.

## Retained exact runtime evidence

Revision `8afc3e6c15b58c06883e3f0d8e9298242713d0aa`, 2026-11-29.

| Capability | Status | Recorded result |
| --- | --- | --- |
| CFW 1.0.7 on the pinned public Wine 11.0 producer | PASS for the bounded workload | With identical `NO_PROXY`/`no_proxy` aliases present, Cage verified and adopted the foundation, queried Chocolatey, installed and uninstalled the real local nupkg, installed `7zip.install` 26.6.0, and sealed. The installed 7-Zip then created and tested an archive through the installed Cage CLI, with CLI/task/container **0/0/0** and exact output SHA256 `05a92502315de0098c70e0d877feb84f370c16670a87e76a3fb4b9181b36f1cc`. A separate direct headless launch did not complete in 90 seconds. The advisory Chocolatey version query through CMD returned 1; direct query passed. |
| OCI transport | PASS for the native fixture; PARTIAL for Wine | Cage exported a four-layer native control by exact config ID, verified it, imported into a genuinely empty rootless store and executed the exact config. Corrupted/missing layers, diff-ID mismatch, wrong platform/config and mutable import tag are covered by negative tests. Public Wine 11.0 also built and executed after a clean-store OCI load using the resulting config explicitly; its OCI manifest and all 39 installed layer identities were verified. Docker-to-OCI conversion changed its original config digest, so this is not an identity-preserving export of the original producer. The transport helper rejected that substitution. |
