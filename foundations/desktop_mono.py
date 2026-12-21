"""Construct and qualify an isolated native Wine Mono seed candidate."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil

from importlib.resources import files
from artifact.desktop import desktop_target, normalize_seed
from builder.flatpak import ensure_target, initialize_flatpak, run_flatpak
from core.media import extract_archive
from foundations.identity import digest, definitions
from foundations.producer import acquire
from foundations.mono import producer
from runtime.desktop_launch import DesktopError, digest_json, verify_inventory


def _components():
    template = next(row for row in definitions() if row["target"]["family"] == "wine")
    return producer.plan(template)


def target_commits(target):
    arch = target["architecture"]
    return {
        f"runtime/{target['platform']}/{arch}/{target['branch']}": target["platformCommit"],
        f"runtime/{target['sdk']}/{arch}/{target['branch']}": target["sdkCommit"],
        f"app/{target['base']}/{arch}/{target['baseBranch']}": target["baseCommit"],
    }


def approved_observation(target):
    # Measured on the pinned signed Wine base independently of construction.
    wine = "03a9ccd93ef56543171e4dff5edf223fbc3a96e12f2358db0ee082d453400d9d"
    return [
        f"wine-version {target['wineVersionOutput']}",
        *(f"{name} {wine}  /app/bin/wine" for name in ("wine", "wineboot", "winepath", "wineconsole")),
        "wineserver 70703c273bf026ea354dc1a2fa79ed6fcfc7d0fba4e40b576e8277f6f4762282  /app/bin/wineserver",
        "410947667c4f96368d5d13444b170df2984ca4ea8604ea57a0322668f71b6832  /app/lib/wine/i386-windows/ntdll.dll",
        "b7f750470159bd77b45dea40a4f5db464017d9b12f7bad657d203fc0ed382283  /app/lib/wine/x86_64-unix/ntdll.so",
        "52bcb6397ff25d91dbc5d1330e78487ede1be08cdd1eaa50d41322257f0758ed  /app/lib/wine/x86_64-windows/ntdll.dll",
    ]


def native_construction(target, format):
    """Bind a new seed to native runtime and source inputs, independent of OCI."""
    pinned = desktop_target()
    wayland = {**pinned, "id": pinned["id"] + "-wayland", "graphics": "wayland"}
    if target not in (pinned, wayland) or format not in ("flatpak", "appimage"):
        raise DesktopError("native Mono requires a pinned x86_64 desktop Wine target")
    components = _components()
    definition = {
        "schemaVersion": "cage.desktop-mono-construction/v2",
        "publication": "local-only",
        "builder": "flatpak-sdk",
        "format": format,
        "target": target,
        "targetCommits": target_commits(target),
        "loaderInventory": approved_observation(target),
        "componentLocks": {
            "sharedSourceSha256": components["sourceSha256"],
            "dependencyLockSha256": components["dependencyLockSha256"],
            "consumerContractSha256": components["contractSha256"],
            "nativeProducerSha256": digest(Path(__file__)),
            "nativeConsumerSha256": digest(Path(files("builder").joinpath("desktop_mono.py"))),
            "nativeBuilderSha256": digest(Path(files("builder").joinpath("flatpak.py"))),
            "mono": components["monoRuntime"],
            "monoReferences": components["monoReferences"],
            "managedSdk": producer.record("inputs.json")["sdk"],
            "openShimContract": producer.record("contract.json"),
            "sourceXdt": components["sourceXdt"],
        },
        "dependencies": components["dependencies"],
    }
    if format == "appimage":
        from artifact.appimage import tools_lock
        definition["appimageToolsSha256"] = digest_json(tools_lock())
    return definition


def verify_construction(record, target, format):
    # dcdf1e4 sealed the original loader and producer sources in the definition.
    # These four digests admit existing receipts only. Producers and caches
    # always require the current definition from native_construction().
    definition = {key: value for key, value in record.items() if key != "constructionSha256"}
    if (record.get("constructionSha256") in (
            "d66ef8e5a303acec4686d3864aee3af19320ce8dba2a77cda2188aca60b003e8",
            "4136a9b6239af99a7c27fb4e1cea7925b8e9d7250a592ca07ff9d9d4e5eece7e",
            "39249bd9d96ffdd03d64a4266dfb580bb15871a81d1e1553b2a4bfbf12aa3793",
            "902737bd233bcbd3b975246e79e2275866d10562700fd155d4c8562afb408b00")
            and digest_json(definition) == record["constructionSha256"]
            and definition["target"] == target and definition["format"] == format):
        return definition
    expected = native_construction(target, format)
    if record == {**expected, "constructionSha256": digest_json(expected)}:
        return expected
    raise DesktopError("native Mono construction is not an approved exact definition")


def verify_seed_receipt(receipt, definition):
    if (receipt["schemaVersion"] != "cage.desktop-mono-seed/v2"
            or receipt["status"] != "producer-passed"
            or receipt["constructionSha256"] != digest_json(definition)
            or receipt["observedLoaderInventory"] != definition["loaderInventory"]
            or receipt["targetCommits"] != definition["targetCommits"]):
        raise DesktopError("native Mono seed receipt does not match the approved runtime")
    expected = set(definition["componentLocks"]["openShimContract"]["requiredProofs"])
    if set(receipt["proofs"]) != expected or any(value is not True for value in receipt["proofs"].values()):
        raise DesktopError("native Mono producer proofs are incomplete")
    inventory = receipt["inventory"]
    if not isinstance(inventory, list) or not inventory or digest_json(inventory) != receipt["seedDigest"]:
        raise DesktopError("native Mono seed inventory does not match its receipt")
    members = {row["path"]: row for row in inventory}
    root = "drive_c/ProgramData/chocolatey/"
    if (len(members) != len(inventory)
            or any(members.get(root + name, {}).get("type") != "file" for name in ("choco.exe", "chocolatey.dll"))
            or members.get(root + "tools/shimgen.exe", {}).get("sha256")
            != definition["componentLocks"]["openShimContract"]["shimgenSha256"]):
        raise DesktopError("native Mono seed lacks the approved Chocolatey interface")
    assemblies = definition["componentLocks"].get("sourceXdt", {}).get("assemblies", {})
    if any(members.get(root + name, {}).get("sha256") != expected for name, expected in assemblies.items()):
        raise DesktopError("native Mono seed lacks the approved source-XDT assemblies")


def construct(work, store, inputs, *, offline, timeout, target=None, format="flatpak", commits=None):
    if not os.environ.get("DISPLAY"):
        raise DesktopError("start this proof on a disposable private X11 display")
    target = target or desktop_target()
    # Component lock reuse only: the OCI profile, image, and prefix are not
    # inputs to the native builder or artifacts produced here.
    components = _components()
    definition = native_construction(target, format)
    work.mkdir(mode=0o700)
    stage = work / "producer"
    stage.mkdir(mode=0o700)
    (stage / "notices").mkdir()
    (stage / "home").mkdir()
    if commits is None:
        commits = ensure_target(target, store, offline=offline)
    build = work / "flatpak"
    initialize_flatpak(build, "io.github.Pelagians.Cage.NativeMonoProof", target, store)
    if commits != definition["targetCommits"]:
        raise DesktopError("native Mono construction requires its exact signed Flatpak commits")
    sandbox = [
        "build", "--die-with-parent", "--unshare=network", "--share=ipc", "--socket=x11",
        "--env=PATH=/app/bin:/usr/bin", "--env=HOME=/work/home",
        f"--bind-mount=/work={stage}", str(build),
    ]
    observed = run_flatpak([
        *sandbox, "bash", "-ec",
        "printf 'wine-version %s\\n' \"$(wine --version)\"; "
        "for command in wine wineboot winepath wineconsole wineserver; do "
        "printf '%s ' \"$command\"; sha256sum \"$(readlink -f \"$(command -v \"$command\")\")\"; done; "
        "find /app -name 'ntdll.*' -type f -print0 | sort -z | xargs -0 -r sha256sum",
    ], store=store)
    observation = [line for line in observed.splitlines() if not line.startswith("F: ")]
    (work / "runtime-observation.txt").write_text(observed + "\n")
    if observation != definition["loaderInventory"]:
        raise DesktopError("native Wine loader observation differs from the pinned inventory")
    (work / "construction.json").write_text(json.dumps({
        **definition, "constructionSha256": digest_json(definition),
    }, indent=2, sort_keys=True) + "\n")

    metrics = acquire(stage, components, inputs, offline=offline)
    for key, destination in (("source", "source"), ("powershell", "powershell"), ("chocolatey", "vendor-chocolatey")):
        extract_archive(stage / "dependencies" / components["dependencies"][key]["filename"], stage / destination)
    for directory in (stage / "source", stage / "vendor-chocolatey"):
        if any(path.name.casefold() in {"shimgen.exe", "shimgen.license.txt"} for path in directory.rglob("*")):
            raise DesktopError("unapproved ShimGen input in native Mono build")
    shim = producer.build_open_shim(stage, components, timeout=timeout)
    cli = producer.build_cli(stage, offline=offline, timeout=timeout, shim=shim, metrics=metrics)
    producer.verify_open_shim(digest(cli / "tools/shimgen.exe"))
    shutil.copytree(cli, stage / "cli")
    for name in ("provision.sh", "fixture.py"):
        shutil.copyfile(producer.HERE / name, stage / name)
    # The pinned SDK has libX11 but does not ship the xset command. Verify
    # actual access to the private display before the unchanged Wine probes.
    qualify = (producer.HERE / "qualify.sh").read_text()
    display_check = "xset q > /work/proofs/display.log"
    if qualify.count(display_check) != 1:
        raise DesktopError("shared Mono qualification display check changed")
    (stage / "qualify.sh").write_text(qualify.replace(display_check, """\
python3 - <<'PY' > /work/proofs/display.log
import ctypes
x11 = ctypes.CDLL("libX11.so.6")
x11.XOpenDisplay.argtypes = (ctypes.c_char_p,)
x11.XOpenDisplay.restype = ctypes.c_void_p
display = x11.XOpenDisplay(None)
if not display:
    raise SystemExit("cannot connect to the private X11 display")
x11.XCloseDisplay.argtypes = (ctypes.c_void_p,)
x11.XCloseDisplay(display)
print("X11 display connected")
PY"""))
    mono = components["monoRuntime"]
    run_flatpak([*sandbox, "bash", "/work/provision.sh", components["monoReferences"],
                 mono["method"], mono["version"], mono["path"], mono["sha256"]], store=store, timeout=timeout)
    run_flatpak([*sandbox, "bash", "/work/qualify.sh"],
                store=store, timeout=timeout)
    proofs = json.loads((stage / "proofs.json").read_text())
    proofs["wineIdentity"] = True
    if set(proofs) != set(components["requiredProofs"]) or any(value is not True for value in proofs.values()):
        raise DesktopError("native Mono producer proofs did not pass")
    if ensure_target(target, store, offline=True) != commits:
        raise DesktopError("pinned desktop runtime changed during construction")
    prefix = stage / "prefix"
    inventory = normalize_seed(prefix)
    verify_inventory(prefix, inventory)
    # The candidate proof is private. Neither exporter accepts this receipt
    # as an existing qualified application bundle or an OCI runtimeArtifact.
    receipt = {"schemaVersion": "cage.desktop-mono-seed/v2",
               "constructionSha256": digest_json(definition), "seedDigest": digest_json(inventory),
               "inventory": inventory, "targetCommits": commits, "proofs": proofs,
               "observedLoaderInventory": observation,
               "metrics": metrics, "status": "producer-passed"}
    verify_seed_receipt(receipt, definition)
    with (work / "seed.json").open("x") as output:
        json.dump(receipt, output, indent=2, sort_keys=True)
        output.write("\n")
    return receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--flatpak-store", type=Path, required=True)
    parser.add_argument("--inputs", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="Disallow downloading shared build inputs and SDK")
    parser.add_argument("--timeout", type=int, default=900)
    args = parser.parse_args()
    receipt = construct(args.work.resolve(), args.flatpak_store.resolve(), args.inputs.resolve(),
                        offline=args.offline, timeout=args.timeout)
    print(receipt["constructionSha256"], receipt["seedDigest"])


if __name__ == "__main__":
    main()
