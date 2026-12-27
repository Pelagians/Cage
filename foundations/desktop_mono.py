"""Construct and qualify an isolated native Wine Mono seed candidate."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from importlib.resources import files
from artifact.desktop import desktop_target, normalize_seed
from builder.flatpak import ensure_target, initialize_flatpak, run_flatpak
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
    # These digests admit existing receipts only. Producers and caches
    # always require the current definition from native_construction().
    definition = {key: value for key, value in record.items() if key != "constructionSha256"}
    if (record.get("constructionSha256") in (
            # 2f03f10, before native plan and feed consolidation.
            "866c33acf1b42fccb75a58fdbb13b999c9c743080cb9098022660614bb8f3cbd",
            "7dcf89307fbcac1190b8a738e048403ab6d6cb258ca40d32d14176cdeab0eeb5",
            "a9a234e5960779da893e2748e5ebb5379439dc33efb401177a812b16a36fd733",
            "ab52ae5ebde04c53c47c6709f1c4e31858fb49d502645155eb8d54ec69af4690",
            # ccb70c8, before sharing native readiness and operation compilation.
            "634b112a31411cd85ac8af741195ffce46a69751e8e7a7880dbb32b440bc5350",
            "c4addb94e93b9b84dce8a89e39674089df4745ac703db8b495c13276f80934dd",
            "97392e4bf546200bab23a7101cf1af696ed226338ca14537aecdcc06e8c052e4",
            "c684ad580b9b9b459c83cbc9f547bbcab8b517a221606841dcc12fb04c6c817c",
            # 1191f21, before native Chocolatey rendering was consolidated.
            "4da32dbfe4520130eb3e38745efc4ea51bbc4941b33656654717f559b116c49f",
            "1d9098ad2782c3fd046e23f3cff944230210f383e96e5728df7266289dce97d6",
            "a3cf9ec7763c5ecdc082a37257679e097a4019eec0f49b6b3773ee15ff2b7ac9",
            "0d28016c536fac48395dbc1bc02318e29e85678a55af9f86871167fdf539a4e6",
            # 2f90717, before container preflight and root-build consolidation.
            "ccbfda1f2818f8400b9974f322c42b4312a86ab04d58139e53f8b5094e229f02",
            "1e20aec16cf2ba58283af3aaf86a1a3c69db5c76ef7d69a2f27e7ac00e8a16a9",
            "6a92121a827f8e5776cf1b53001282e40f84420d650709b70827713d7da55919",
            "99a60a82dc2b32a402dfeb2e5cbf9f806c3b661537d884da76d7e098406ee6a6",
            # 89f9915, before installer preflight and ledger validation changes.
            "f7e3a719e32d250f7bb75b81621bf22a3a0fd01ca796ebf1fd347020e7735cee",
            "61434ab1c13e48e9ee32d6d9a1679777b6bf40df96aaf94abfcab59a036f7b2c",
            "7d7cdefd63004434951e47a0afb565a87548fad6d28577172bc3c4a059bb96b4",
            "73e5b862dd0f02a4480203aa3230e939c84c10285a49d2eb0e4e2948ff2778b8",
            # 4e5171b, before removing the separate replay builder.
            "9fe196c064b3e07252494d3500d83685867f4f9cd9c7f0f9f56ffdb1f5b40479",
            "65879f7634cb3571a630d63538e9b3cfccd7d9ab9d08462150ea56d2d4fdd5c5",
            "6a0e4e6802842f256018048e90af52f341948c38cbfaf03ca2b894bb4639899b",
            "08c853f038e72a58c4ff945bed2a7510489efcb620f3ab8f0de05443c9ff0b89",
            # e443f11, before diagnostic and preflight changes to hashed modules.
            "f1bf37930a2c6d2d3cfe243beb15508608bec2e20c56f3a222524b4c80c96fd8",
            "2c6e38e5d37f5352548d8ebd1c75efeb1117755ead40b69a22fa0c07238a198a",
            "38ea798705ffee6663258872ffd1717de970dcef852b046d0884efe72c26ad80",
            "ec13d3858244891833fbe6b417ac8764c78984512f128722d99baf8a94f5de72",
            # Last qualified pre-consolidation builds at 0eaac24.
            "498d34e1493cb44b3a5958f21aecd65d57580c0dc78a68c86de1f61b9d41da85",
            "e02f598309dc08053ed4065e8ef1d42260f7f70c2c7d28163c6c25803a99b44f",
            "e9cb8eb67f37d7d3655f6a61cb166a55ab8494aaf6a3308d212b85811cdf7644",
            "d217c7adc836fe6930435049a3362407d0aadc1374a8f3186a3349618f6c88f5",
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
    producer.prepare_cli(stage, components, timeout=timeout, offline=offline, metrics=metrics)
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
