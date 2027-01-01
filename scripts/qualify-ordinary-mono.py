"""Replay ordinary Chocolatey CI assertions privately with an exact Stable Mono binding."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

import yaml

from foundations.mono.producer import record

sys.path.append(str(Path(__file__).resolve().parent))
from qualification import qualification, retire_stage


NOTEPAD = {"id": "notepadplusplus.install", "version": "8.8.7",
           "sha512": "e5e47833dfd02b54cce2ce1860741161d985b8489ac5830e5d783f6f26d48f2fdcfbbc4d434a7af9e07f17b9a1f7b2fc738f121fa1071adb62c525f9364beba1"}


def fixture_paths(source, image):
    seven_zip = record("workloads.json")["7zip"]["recipe"]["modules"][0]["install"]["packages"]
    extension, = [package for package in seven_zip if package["id"] == "chocolatey-core.extension"]
    choices = (
        ("lifecycle", "tests/fixtures/chocolatey-bootstrap-smoke.cage.yaml", None),
        ("7zip", "recipes/7zip.cage.yaml", seven_zip),
        ("notepadplusplus", "recipes/notepadplusplus.cage.yaml", [extension, NOTEPAD]),
    )
    for name, filename, packages in choices:
        recipe = yaml.safe_load((source / filename).read_bytes())
        recipe["runtime"]["image"] = image
        recipe["runtime"]["foundation"] = "mono-chocolatey"
        if packages is None:
            recipe["build"]["network"] = "none"
        else:
            recipe["modules"] = [{"type": "chocolatey", "install": {"packages": packages}}]
        yield name, recipe, packages is not None


def verify(selection, cache, vendor, output, source):
    if selection["family"] != "wine" or selection["mode"] != "current-promoted":
        raise ValueError("ordinary Mono CI replay requires current promoted Stable")
    if subprocess.check_output(["podman", "info", "--format", "{{.Host.Security.Rootless}}"],
                               text=True, timeout=45).strip() != "true":
        raise ValueError("ordinary Mono CI replay requires private rootless Podman")
    output.mkdir(mode=0o700)
    with qualification(output, "comparison.json") as work:
        compare(selection, cache, vendor, output, source, work)


def compare(selection, cache, vendor, output, source, work):
    results = {}
    for name, recipe, public in fixture_paths(source, selection["image"]):
        manifest = output / f"{name}.json"
        manifest.write_text(json.dumps(recipe, indent=2))
        cage = [sys.executable, "-m", "cage"]
        planned = json.loads(subprocess.check_output([*cage, "plan", str(manifest)], timeout=60))
        if planned["foundationConstruction"]["constructionSha256"] != selection["constructionSha256"]:
            raise ValueError(f"{name}: declarative foundation differs from the selected construction")
        (output / f"{name}-foundation-plan.json").write_text(json.dumps(planned, indent=2) + "\n")
        with (output / f"{name}-build.log").open("w") as log:
            result = json.loads(subprocess.check_output([
                *cage, "build", str(manifest), "--output", str(work / name),
                "--engine", "podman", "--foundation-offline",
                "--foundation-cache-dir", str(cache), "--foundation-inputs", str(vendor),
                "--timeout", "900", *(["--verified-chocolatey-inputs"] if public else []),
            ], stderr=log, timeout=1800))
        bundle = Path(result["bundle"])
        for action in ("inspect", "verify"):
            evidence = subprocess.check_output([*cage, "bundle", action, str(bundle)], timeout=60)
            (output / f"{name}-bundle-{action}.json").write_bytes(evidence)
            if action == "verify":
                verification = json.loads(evidence)
                if not verification["valid"]:
                    raise ValueError(f"{name}: installed Cage rejected the bundle")
                if public and not verification["runnable"]:
                    raise ValueError(f"{name}: installed Cage did not verify a runnable bundle")
                if not public:
                    status = verification["status"]
                    if status["state"] != "build-passed" or not status["materializedPrefix"] or status["hasDefaultLaunch"]:
                        raise ValueError(f"{name}: expected a completed build-only lifecycle bundle")
        for receipt in ("foundation-manifest", "chocolatey-diagnostic", "chocolatey-feature-policy", "chocolatey-smoke"):
            data = (bundle / "metadata" / (receipt + ".json")).read_bytes()
            (output / f"{name}-{receipt}.json").write_bytes(data)
            metadata = json.loads(data)
            if (receipt == "foundation-manifest" and metadata["constructionSha256"] != selection["constructionSha256"]
                    or receipt != "foundation-manifest" and metadata["status"] != "passed"):
                raise ValueError(f"{name}: missing exact {receipt} proof")
        if public:
            data = (bundle / "metadata/chocolatey-package-evidence.json").read_bytes()
            (output / f"{name}-package-evidence.json").write_bytes(data)
            package = json.loads(data)
            if (package["status"] != "passed" or not package["requested"]
                    or not all(row["verifiedBeforeExecution"] for row in package["requested"])):
                raise ValueError(f"{name}: missing verified public-package evidence")
            (output / f"{name}-plan.json").write_bytes(subprocess.check_output(
                [*cage, "run", "--dry-run", "--graphics", "headless", str(bundle)], timeout=60))
        if name == "7zip":
            run = subprocess.check_output([
                *cage, "run", str(bundle), "--engine", "podman", "--graphics", "headless",
                "--entrypoint", "C:/Program Files/7-Zip/7z.exe", "--timeout", "180",
            ], timeout=240)
            (output / "7zip-run.json").write_bytes(run)
            status = json.loads(run)
            if status.get("success") is not True or status.get("exitCode") != 0:
                raise ValueError("ordinary 7-Zip headless launch did not pass")
        results[name] = {"recipe": manifest.name, "bundleVerified": True, "bundleRunnable": verification["runnable"],
                         "publicPackageEvidence": public, "headlessLaunch": name == "7zip"}
        retire_stage(work / name)
    (output / "comparison.json").write_text(json.dumps({
        "constructionSha256": selection["constructionSha256"], "image": selection["image"],
        "checks": results, "notepadPackage": NOTEPAD, "scope": "private candidate comparison",
    }, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for path in ("selection", "cache", "vendor", "output"):
        parser.add_argument(path, type=Path)
    args = parser.parse_args()
    verify(json.loads(args.selection.read_bytes()), args.cache, args.vendor, args.output,
           Path(__file__).resolve().parents[1])
