# Rebuilding UMU and the pressure-vessel tools

This is a publisher experiment for the private Flatpak proof. It registers no provider and changes no application recipe. See the [third-party notes](../THIRD_PARTY_ACKNOWLEDGEMENTS.md). The mail patches retain the draft authorship and are independent of Cage. The builder follows the FEX source lock pattern and shares Cage’s file hashes and inventory code.

## Acquire once

Use a reviewed Fedora 44 build environment on the target machine. Read `runtime/vendor/{umu-launcher,steam-runtime-tools}/source.json`. Verify the upstream objects against the reviewed main and peeled release before updating a pin. In an empty input directory create the two bare snapshots, for example from a clean checkout with its absolute path in `root`.

```sh
set -eu
for name in umu-launcher steam-runtime-tools; do
  lock="$root/runtime/vendor/$name/source.json"
  url=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["source"]["url"])' "$lock")
  rev=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["source"]["commit"])' "$lock")
  git init -q --bare --template= -b locked "$name.git"
  git -C "$name.git" -c fetch.fsckObjects=true fetch --no-tags --depth=1 "$url" "$rev:refs/heads/locked"
  git -C "$name.git" fsck --strict
done
```

Acquire the exact pure wheels named in `build` and `runtime` from PyPI, and the target’s named development RPMs from Fedora. Verify their SHA-256 values and the Fedora signatures against the build environment’s trusted keys. Keep them beside the snapshots. Preserve these inputs and the matching development image. The locks cover key tool binaries, RPM overlays and output bytes. Base system headers, Python 3.14, zlib, GCC 16 and GLib/libelf development libraries also come from that image. A changed toolchain requires new review.

## Build offline

Use a fresh network namespace, new writable work directory parent and private empty /tmp on every run. Mount the checkout as /src and inputs as /inputs read-only. For example, with the absolute paths `root`, `inputs` and `out` already set, use a new empty `out` and run as an ordinary user.

```sh
bwrap --unshare-all --clearenv --die-with-parent --new-session \
  --ro-bind /usr /usr --ro-bind /etc /etc --symlink usr/bin /bin \
  --symlink usr/lib /lib --symlink usr/lib64 /lib64 --dev /dev --proc /proc \
  --tmpfs /tmp --tmpfs /run --dir /var --symlink /tmp /var/tmp \
  --ro-bind "$root" /src --ro-bind "$inputs" /inputs --bind "$out" /build \
  --chdir /build --setenv PATH /usr/bin:/bin -- \
  python3 -IBS /src/scripts/rebuild-ge-helpers.py --inputs /inputs --work one --jobs 2
```

Require exit zero, `one/receipt.json` and a second matching clean build. Discard failed work directories. Keep only `one/helpers/umu-run`, the native `one/helpers/pressure-vessel-wrap` and upstream’s `one/helpers/pressure-vessel-unruntime` script, mode 0755, with reviewed notices and corresponding source. UMU uses its Hatchling wheel, upstream zipapp entry point, standard dependencies and truststore. Sorting members and using the source epoch avoids pip and filesystem variability. Meson installs the native wrapper after removing temporary search paths. No depot or GE files are build inputs.

Pass `--component umu-launcher` to use just that Git snapshot and its pure wheels, or `--component steam-runtime-tools` for just that snapshot and its native build RPMs. Use a new work root per build. Retain the other component by its previously qualified digest. The separate outputs must match the corresponding files of a combined build.

## Consumer contract

Keep the signed tools identity separate from the parent and application. The local client retains a complete, authenticated SteamRT4 depot. For a bin-directory tools extension, the qualification fixture keeps a separate relocatable prefix with its original lib, libexec and metadata, plus stock-bin for local companion entry points. The extension supplies the three regular files together and relative links to the remaining local stock-bin entries. Verify both the independently authorized mount and the assembled inventory with links resolved before use. Never fall through to the old wrapper if a mount is missing. Run the stock depot verifier through UMU. Use per-application `PRESSURE_VESSEL_VARIABLE_DIR` and set `PRESSURE_VESSEL_PREFIX` to the assembled prefix. Leave Flatpak acquisition, authorization and mount placement to the owning integration. No local prefix goes into the source-built package.

For a patch retirement, verify the equivalent upstream release, drop that mail and its lock entry, review any affected prerequisites and re-pin the trees. SIGINT currently follows the upstream #762 exception fix. Retest managed mode, nested aliases, interruptions, read-only locking, graphics, updates and rollback on both architectures. Approve the new runtime identity separately. The fifth UMU patch publishes an executable shell shim atomically and repairs matching non-executable copies. Recheck interrupted creation, recovery and warm reuse before retiring it. Redistribution review and production authorization remain open.
