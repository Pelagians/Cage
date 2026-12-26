"""Disposable amd64 qualification. No listening service or credentials on the host."""
import argparse
import json
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from builder.dependency_lock import AUTHORIZATION, compile_lock
from builder.powershell import prepare
from core.media import extract_archive
from core.modules.registry import compile_reg
from foundations import identity, producer, synchro
from foundations.runner_contracts import promoted_definitions

RELEASE = "https://github.com/bottlesdevs/bottles-next/releases/download/winebridge-v0.0.0"
PROTO = "https://raw.githubusercontent.com/bottlesdevs/next-proto/93040d1b298e224dd599e021349c9ca195ae4931/proto"
BRIDGE = {
    "bridge": dict(filename="bottles-winebridge.tar.xz", origin=RELEASE + "/bottles-winebridge.tar.xz",
                   sha256="c31e95ffbc785211f7878a223e8abb150f2173eee184e762a3e9a50963fd130e"),
    "protocol": dict(filename="winebridge.proto", origin=PROTO + "/winebridge.proto",
                     sha256="ffd48dd2746eeb0728b699ebd010feb20783f584bed2fad7cc2a4b481b138c62"),
}


def bridge_inputs(root, version):
    import grpc_tools

    producer.acquire(root, {"dependencies": BRIDGE}, None, offline=False)
    deps = root / "dependencies"
    probe = root / "probe"
    extract_archive(deps / BRIDGE["bridge"]["filename"], probe)
    if identity.digest(probe / "bottles-winebridge.exe") != "960f65c1158dfe14e85587e2555def29516d02aae99924b76825905b24607088":
        raise ValueError("unexpected WineBridge executable")
    subprocess.run([sys.executable, "-m", "grpc_tools.protoc", "-I", deps,
                    "-I", Path(grpc_tools.__file__).parent / "_proto", f"--python_out={probe}",
                    f"--grpc_python_out={probe}", deps / "winebridge.proto"], check=True)
    subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:", "--target", probe,
                    "--python-version", version, "grpcio==1.78.0", "protobuf==6.33.5", "typing_extensions==4.15.0"],
                   check=True, timeout=180)
    shutil.copyfile(Path(__file__).with_name("probe-winebridge.py"), probe / "probe.py")
    changes = [dict(action="set", key=r"HKCU\Software\CageProbe", name=f"bulk{i}",
                    type="expandString", value=r"%TEMP%\probe") for i in range(100)]
    (probe / "baseline.reg").write_bytes(compile_reg(changes).encode("utf-16"))
    return probe


def powershell(root, target, options):
    workspace = root / "dependencies"
    catalog = prepare(root)
    catalog_path = root / "catalog.json"
    catalog_path.write_bytes(identity.canonical(catalog))
    recipe = dict(schemaVersion="cage.app/v0", name="pwsh-probe", version="1",
                  runtime=dict(provider="staging" if target["family"] == "wine-staging" else "wine",
                               version=target["version"], image=target["image"]),
                  build=dict(network="none"), compatibility=dict(arch="win64"),
                  modules=[dict(type="dependency", ref=next(iter(catalog["dependencies"])))],
                  launch=dict(entrypoint=synchro.PWSH.replace("\\", "/")))
    if target["family"] == "soda":
        recipe["runtime"]["channel"] = "soda"
    lock = compile_lock(recipe, catalog, identity.digest(catalog_path), target["configId"][7:], workspace)
    path, approval = root / "lock.json", root / "approval.json"
    path.write_bytes(identity.canonical(lock))
    pin = identity.digest(path)
    approval.write_bytes(identity.canonical(dict(schemaVersion=AUTHORIZATION, lockSha256=pin,
        operation="install-and-run-on-linux-wine", reviewReference="Cage PR 48 private Synchro qualification")))
    start = monotonic()
    result = subprocess.check_output([sys.executable, "-m", "cage", "build", path, "--workspace", workspace,
        "--dependency-lock-sha256", pin, "--dependency-authorization", approval, "--output", root / "out"], timeout=550)
    prefix = Path(json.loads(result)["bundle"]) / "prefix"
    print("prefix construction seconds", monotonic() - start, flush=True)
    for directory in (prefix, prefix / "drive_c/Program Files/PowerShell"):
        subprocess.run(["du", "-sk", directory], check=True)
    # Run the very same profile, exit and native child probes as the Mono producer.
    probes = Path("foundations/mono/probe-powershell.sh").read_text()
    shutil.copyfile(synchro.__file__, root / "synchro.py")
    probes += """
timeout 60 wineserver -w
python3 /work/synchro.py
export CAGE_EXPECT_ARGUMENT='no arguments'
timeout 60 wineserver -w
for system in syswow64 system32; do
    wrapper="C:/windows/$system/WindowsPowerShell/v1.0/powershell.exe"
    probe_pwsh "reinstalled-$system" "$wrapper" -File 'C:/CageLab/probe.ps1'
done
timeout 60 wineserver -w
"""
    print(producer._run_owned(root, (*options, "--volume", f"{prefix}:/work/prefix:Z",
          "--env", "WINEPREFIX=/work/prefix", "--env", "CAGE_RUN_ID=" + pin),
          target["image"], "bash", "-euc", probes + '\necho "PowerShell probes passed"', timeout=300))


def mono(root, plan, *, native):
    """Use public originals only. No private worker, prefix transfer or export."""
    from foundations.mono import prepare_inputs, producer as managed, source_xdt

    definition = managed.plan(plan)
    lock = json.loads(source_xdt.RECIPE.read_bytes())
    public = {key: row for key, row in definition["dependencies"].items() if "acquisition" not in row}
    archives = [lock["sources"]["nuget"], *lock["submodules"].values(),
                dict(file="xdt.tar.gz", origin="https://github.com/dotnet/xdt",
                     revision=lock["xdtSourceRevision"], sha256=lock["xdtSourceArchiveSha256"])]
    for row in archives:
        origin = row["origin"].replace("github.com/", "codeload.github.com/")
        public[row["file"]] = dict(filename=row["file"], sha256=row["sha256"],
                                   origin=f"{origin}/tar.gz/{row['revision']}")
    for name, pin in lock["packages"].items():
        if name.startswith("cage.source.xdt."):
            continue
        package, *parts = name.removesuffix(".nupkg").rsplit(".", 3)
        public[name] = dict(filename=name, sha256=pin,
                            origin=f"https://api.nuget.org/v3-flatcontainer/{package}/{'.'.join(parts)}/{name}")
    producer.acquire(root, {"dependencies": public}, None, offline=False)
    vendor = root / "dependencies"
    prepare_inputs.prepare(vendor, root, None)
    source_xdt.ensure_sdk(lock["sdk"], offline=False)
    build = runpy.run_path(str(Path(__file__).with_name("build-source-xdt.py")))["build"]
    build(vendor / "xdt.tar.gz", vendor, root / "xdt")
    package, = (root / "xdt").glob("*.nupkg")
    package.rename(vendor / package.name)

    stage = root / "producer"
    if native:
        from artifact.desktop import desktop_target
        from builder.flatpak import ensure_target
        from foundations.desktop_mono import construct

        store = root / "flatpak"
        ensure_target(desktop_target(), store)
        start = monotonic()
        receipt = construct(root / "desktop", store, vendor, offline=True, timeout=900)
        stage = root / "desktop/producer"
        proofs, metrics = receipt["proofs"], receipt["metrics"]
        construction = receipt["constructionSha256"]
    else:
        stage.mkdir(mode=0o700)
        start = monotonic()
        _, proofs, metrics = managed.build(stage, definition, inputs=vendor, offline=True, timeout=900)
        construction = definition["constructionSha256"]
    if proofs != dict.fromkeys(definition["requiredProofs"], True) or metrics["downloadedBytes"]:
        raise ValueError("incomplete offline Mono qualification")
    print("Offline Mono build and lifecycle seconds", round(monotonic() - start, 2))
    print(construction, proofs)
    for directory in (vendor, stage / "prefix", root.parent):
        subprocess.run(["du", "-sk", directory], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("family", choices=["wine", "wine-staging", "soda"])
    parser.add_argument("probe", choices=["bridge", "powershell", "mono", "native-mono"])
    args = parser.parse_args()
    plans = identity.definitions()
    if args.family == "soda":
        plans = [d for d in promoted_definitions() if d["target"]["image"].endswith(
            "@sha256:443ac5192d4911ff675d3fbcd3cde67b24fedc61d22cc1ace698b8fbc0072570")]
    plan, = (d for d in plans if d["target"]["family"] == args.family)
    target = plan["target"]
    with TemporaryDirectory() as temporary:
        root = Path(temporary) / "stage"
        root.mkdir()
        if args.probe == "native-mono" and args.family != "wine":
            parser.error("the native producer requires the pinned Stable Flatpak")
        if args.probe != "native-mono":
            producer.ensure_runner_image(target, offline=False)
        if args.probe in ("mono", "native-mono"):
            mono(root, plan, native=args.probe == "native-mono")
            return
        options, _ = producer.runner_preflight(root, plan)
        if args.probe == "powershell":
            powershell(root, target, options)
            return
        version = producer._run_owned(root, options, target["image"], "python3", "-c",
            'import sys;print("%d.%d"%sys.version_info[:2])', private_display=False).strip()
        probe = bridge_inputs(root, version)
        # Replace the producer's writable stage with ephemeral state and read-only inputs.
        options = (*producer.RUNNER_OPTIONS, "--tmpfs", "/work:rw,exec,mode=1777", "--volume", f"{probe}:/probe:ro,Z",
                   "--env", "WINEPREFIX=/work/home/prefix", "--env", "WINEDEBUG=-all")
        (root / "other-prefix").mkdir()
        host_net = str(Path("/proc/self/ns/net").stat().st_ino)
        print(producer._run_owned(root, options, target["image"], "python3", "/probe/probe.py", host_net, timeout=240))


if __name__ == "__main__":
    main()
