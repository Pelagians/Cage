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
    wine = "d7db4e6a03a514bbcc4b56162349579a6ddc28207c170174d5df45d6a0a88d8b"
    return [
        f"wine-version {target['wineVersionOutput']}",
        *(f"{name} {wine}  /app/bin/wine" for name in ("wine", "wineboot", "winepath", "wineconsole")),
        "wineserver d22c9dd9e17d4a5685ae6347f02681859ce5475786c74023405de76da834fabe  /app/bin/wineserver",
        "410947667c4f96368d5d13444b170df2984ca4ea8604ea57a0322668f71b6832  /app/lib/wine/i386-windows/ntdll.dll",
        "612861435ec6b8efc7c06fb77305a179f03e832c1ed7cb5669fa00bb09819b56  /app/lib/wine/x86_64-unix/ntdll.so",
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


# Exact native v2 definitions from the merged producer and ordered/GPL
# transition. These verify existing bundles; cache admission still computes
# the current definition and requires a fresh receipt after a change.
HISTORICAL_CONSTRUCTIONS = frozenset({
    # c617b61: X11 Flatpak/AppImage, then Wayland Flatpak/AppImage.
    "27495b34001195ac25a594e3a389e8389ceea5650192008b4cd692347050cda5",
    "415278e913d7fe6fc158bd39bd9cc15e3c016c49386eb2bb3445a9cf889cc12e",
    "c1c1e86eb67993a824e3d5f59aef73df979bf7158924ccf329672c0ba078820b",
    "6ab6bf1d68d93a3cd9c4d30ca1f82b8cf176074879f1ef15bd10aa892a737b0c",
    # 5826dd7: same format and graphics order.
    "9027b10f7e576837d5d289ac5f4f39de18489036a78698d732fec2d38329e8e6",
    "12d9356d0488df34b77d384cfb2cd16536af25c46809d6cafa01bc53a13afdb7",
    "d6723f891cf809f666c61052bc5ca6a3bdbbdae389ceaeb7b2b6227f76baeadd",
    "049503a064c1cb0eb740b02047b6a75d1c5a52d0345b15c0d215e8efc5fc7ade",
    # 35ccf43: source-XDT X11 Flatpak/AppImage, then Wayland Flatpak/AppImage.
    "bdda8eb08fb12c7616ed2ee1c1bf7bbe1a1888ab08757bd6c25af6f47eeff10d",
    "bc1236cc81afe2e0175b3a3bcbcd04a39c50a3310c997046cfdef22ccad5bd63",
    "1e51f58dc33bb0677c80058c4f5b540bc08c2e649f15758fe6e1e4c18d25b477",
    "e4380596060f01660af247831171cf6b89d61d70b45bf2078cb6391029d4091f",
    # Pre-simplification beta receipts: X11 Flatpak/AppImage, then Wayland.
    "044cc868aa07d47e33415f2673c9c854b85eeecde7bbbbf686dd6e02f52d0280",
    "b8ccc68b84123e6928b2abf632e423c44ba724ff4c8fd2e8a27d4245183ce246",
    "5e76dc9010cb9206e7d8ff3624b2b59b803c1aae7bf64c76612dd2e597fb9a27",
    "4b1e5356f9354c3df8f98766d1fc8e65bad3204057ae9febd81aea53414fa98a",
    # 6abb426: exact Wayland Flatpak and AppImage definitions.
    "6de15b3a0baa1744b20998c46e0d8edc79fedbf92eefad89c7b45f9bee1de5f0",
    "b9f31c1e0dfc05021f360d3931bb1d5f1c5987c22b3eaca7e5f3597d61e86d9e",
    # 6708514: exact Wayland Flatpak and AppImage definitions.
    "cb8216089c42ba20b5bd191cd4fe6d960abf0fe0a53651a9d8dbc900a6915937",
    "16a9faebc04e76db5a1b2958fc2540547af5573c4c6ffaee84246aef0751b6dc",
})


def verify_construction(record, target, format, *, allow_historical=False):
    expected = native_construction(target, format)
    if record == {**expected, "constructionSha256": digest_json(expected)}:
        return expected
    if allow_historical:
        definition = {name: value for name, value in record.items() if name != "constructionSha256"}
        digest_value = digest_json(definition)
        if (digest_value in HISTORICAL_CONSTRUCTIONS and record.get("constructionSha256") == digest_value
                and definition.get("target") == target and definition.get("format") == format):
            return definition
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
