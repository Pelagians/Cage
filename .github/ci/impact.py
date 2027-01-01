"""Select verification lanes from both sides of a verified Git change."""

import argparse
import os
import re
import subprocess
from pathlib import Path


INTEGRATION = (
    "oci", "flatpak", "appimage", "arm", "capability",
    "updates", "migration", "installed", "arm-wayland",
)
LANES = ("fast", *INTEGRATION, "fex-source")
STATE = ("capability", "updates", "migration", "installed", "arm-wayland")

# Match exact paths, or directory prefixes ending in /. Multiple matches
# add their dependents. Unknown paths deliberately have no default owner.
DEPENDENCIES = (
    (("README.md", "AGENTS.md"), ()),
    (("scripts/qualification.py",), LANES),
    (("scripts/test-storage.py", "scripts/collect-proof-evidence.py"),
     ("arm", "appimage", "flatpak", "updates", "capability")),
    (("tests/conftest.py", "tests/test_qualification.py", "tests/test_flatpak_consumer.py", "tests/test_proof_state_cleanup.py"), ("fast",)),
    (("scripts/proof_diagnostics.py",), ("arm", "arm-wayland", "appimage", "flatpak", "updates", "migration")),
    (("scripts/flatpak_consumer.py",), ("flatpak", "appimage", "arm", *STATE)),
    (("scripts/test-appimage-consumer.py", "scripts/test-appimage.py"), ("appimage",)),
    (("scripts/test-arm-container.py",), ("arm",)),
    (("builder/dependency_lock.py", "builder/bottles_fonts.py", "builder/bottles_import.py",
      "compat/static_analysis.py", "compat/eagle_adapter.py", "compat/eagle_probe.py", "compat/eagle_hints.py",
      "core/bottles_cab.py", "core/modules/windows_service.py", "core/third_party/",
      "core/windows_receipt.py", "scripts/test-locked-desktop-dependencies.py",
      "scripts/test-eagle-carrier.py", "tests/probes/eagle_provider_events.c",
      "scripts/test-ordered-dependencies.py",
      "tests/probes/dependency_service.c", "tests/probes/dependency_service.wxs"), ("fast", "capability")),
    (("docs/capabilities/recipe-extension.schema.json",
      "docs/capabilities/examples/"), ("capability", "installed")),
    (("tests/test_mono_chocolatey_foundation.py", "tests/test_mono_qualification_receipts.py",
      "tests/qualify-mono-lifecycle.sh", "tests/probes/cage-mono-probe.cs",
      "scripts/audit-promoted-mono.py", "scripts/check-mono-worker.sh",
      "tests/test_promoted_mono_audit.py", ".github/workflows/mono-foundations.yml"), ("fast",)),
    (("container/runtimes/wine/mono/", "scripts/mono-maintenance-selection.py",
      "scripts/qualify-ordinary-mono.py", "scripts/prepare-mono-maintenance-cache.py",
      "tests/test_mono_maintenance_selection.py"), ("fast",)),
    (("foundations/desktop_mono.py", "foundations/desktop_cache.py", "builder/desktop_mono.py",
      "tests/test_desktop_mono.py", "tests/test_managed_appimage_fuse.py", "tests/test_native_v2_generation.py",
      "scripts/qualify-managed-mono.py", "scripts/qualify-native-v2-lifecycle.py"), ("flatpak", "appimage", "capability")),
    (("scripts/build-source-xdt.py",
      "scripts/rebuild-source-xdt-chain.py", "scripts/source-xdt-chain-lock.json",
      "scripts/inspect-source-xdt-closure.cs", "scripts/qualify-source-xdt-native.sh"), ("fast",)),
    (("foundations/", "core/chocolatey/", "core/modules/chocolatey.py",
      "builder/chocolatey_inputs.py", ".github/workflows/framework-qualification.yml"),
     ("fast", "oci", "flatpak", "appimage")),
    (("artifact/appimage.py", "runtime/appimage.py", "runtime/appimage_tools.py",
      "runtime/appimage-tools.json", "scripts/appimage_consumer.py"), ("appimage", *STATE)),
    (("builder/flatpak.py", "builder/desktop_construction.py", "artifact/flatpak.py",
      "scripts/test-flatpak.py"), ("flatpak", "appimage", "arm", *STATE)),
    (("runtime/shared_flatpak/", "tests/probes/dependency_order.c", "artifact/shared_flatpak.py", "artifact/shared_runtime.py",
      "compat/static_analysis.py", "scripts/test-shared-flatpak.py", "scripts/test-shared-flatpak.sh", "tests/test_shared_policy.py",
      "tests/test_shared_runtime.py", "tests/test_migration_authorization.py", "tests/test_first_launch.py",
      "tests/test_flatpak_workspace.py", "tests/test_flatpak_activation.py"), ("flatpak", "arm")),
    # Public tests check offline specialist admission without downloading a third-party runner.
    (("scripts/qualify_specialist.py", "tests/test_specialist.py"), ("fast",)),
    ((".github/ci/flatpak-consumer.sh", ".github/ci/flatpak-catalog.sh", "scripts/compose-flatpak-catalog.sh"), ("flatpak", "arm")),
    (("runtime/arm64ec.py", "runtime/wine-arm64ec-11.20-fex-2610.json",
      "runtime/vendor/fex-2610-cage1/", "runtime/vendor/wine-11.20-exit1/", "runtime/patches/"),
     ("arm", "appimage", "updates", "migration", "arm-wayland")),
    (("runtime/wine-arm64ec-11.20-fex-2610.json", "runtime/patches/",
      "runtime/vendor/fex-2610-cage1/", "scripts/rebuild-fex-shutdown.py"), ("arm", "fex-source")),
    (("runtime/desktop-wine-11.0.json", "artifact/desktop.py", "runtime/desktop_launch.py",
      "runtime/wayland.py", "scripts/test-wayland.py", "tests/test_wayland_permissions.py"), INTEGRATION),
    (("core/capabilities.py", "runtime/capability_guard.py", "artifact/capability_runtime.py",
      "packaging/apparmor/", "scripts/check-capability-contract.py", "scripts/test-capability-runtimes.py"), INTEGRATION),
    (("runtime/catalog.json", "runtime/catalog.py", "runtime/providers.py",
      "runtime/ci_selection.py"), INTEGRATION),
    (("container/runtimes/wine/Dockerfile",
      "container/common/", "container/selkies/", "container/manager.py", "container/build.sh",
      "container/docker-compose.yml", "tests/smoke-shell-runtime.sh"), INTEGRATION),
    (("artifact/oci.py", "runtime/container_init.py", "runtime/container_state.py"),
     ("oci", *STATE)),
    (("artifact/storage.py", "artifact/releases.py", "scripts/prepare-runtime-migration.py"), INTEGRATION),
    ((".github/workflows/capability-parity.yml", ".github/ci/prepare-parity.sh",
      "scripts/probe-capability-fuse.py"), ("capability", "installed")),
    ((".github/workflows/arm64-runtime.yml",), ("arm", "fex-source")),
    ((".github/workflows/arm-wayland-desktop.yml", "scripts/test-arm-wayland-desktop.py"), ("arm-wayland",)),
    ((".github/workflows/appimage-exports.yml",), ("appimage",)),
    ((".github/workflows/desktop-exports.yml",), ("flatpak",)),
    ((".github/workflows/export-updates.yml", "scripts/test-update.py"), ("updates",)),
    ((".github/workflows/runtime-migrations.yml", "scripts/test-runtime-migration.py",
      "tests/fixtures/runtime-migration/"), ("migration",)),
    (("tests/probes/dependency_order.c",), ("capability", "migration")),
    (("scripts/observe-appimage-proof.py",
      "scripts/test-appimage-observer.py", "scripts/capture-owned-shutdown.py"), ("migration", "updates")),
    (("core/manifest/", "artifact/graph.py", "artifact/managed_launch.py", "builder/pipeline.py",
      "builder/executor.py", "runtime/launcher.py", "pyproject.toml", "uv.lock",
      "tests/fixtures/"), INTEGRATION),
)


def changed_paths(base, head):
    # GitHub may send a zero `before` or an object missing after a force push.
    # Reject unexpected revisions rather than interpreting them as Git options.
    if not all(re.fullmatch(r"[0-9a-f]{40}", rev) and int(rev, 16) for rev in (base, head)):
        raise ValueError("missing or invalid change endpoints")
    # The PR workflow checks out GitHub's tested merge commit; its base
    # must be in that history. A stale base or rewritten push falls back.
    subprocess.run(["git", "merge-base", "--is-ancestor", base, head], check=True)
    data = subprocess.check_output(
        ["git", "diff", "--name-only", "--no-renames", "-z", base, head, "--"]
    )
    return sorted(set(os.fsdecode(path) for path in data.split(b"\0") if path)), base


def plan(paths, *, full=False):
    if full or not paths:
        reason = "explicit comprehensive qualification" if full else "change set unavailable or empty"
        return dict.fromkeys(LANES, [reason])
    reasons = {lane: [] for lane in LANES}
    for path in sorted(set(paths)):
        if path.startswith("docs/") and path.endswith((".md", ".txt", ".tsv")):
            continue
        matches = [
            lanes for patterns, lanes in DEPENDENCIES
            if any(path.startswith(p) if p.endswith("/") else path == p for p in patterns)
        ]
        if not matches:
            for lane in LANES:
                reasons[lane].append(f"unclassified: {path}")
        elif any(matches):
            reasons["fast"].append(path)
            for lane in set().union(*matches) - {"fast"}:
                reasons[lane].append(path)
    return reasons


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="")
    parser.add_argument("--head", required=True)
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--source-only", action="store_true")
    args = parser.parse_args()
    base = args.base
    try:
        paths, base = ([], "") if args.full else changed_paths(base, args.head)
    except (ValueError, subprocess.CalledProcessError):
        paths = []
        base = ""
    reasons = plan(paths, full=args.full)
    if args.source_only and not args.full:
        reasons = {lane: matched if lane == "fast" else [] for lane, matched in reasons.items()}
    direct3d = not args.source_only and (args.full or not paths or any(
        "direct3d" in path or path.startswith((".github/actions/revisions/", "container/runtimes/candidate/")) or path in {
            "runtime/catalog.py", "runtime/catalog.json", "core/manifest/manifest.py", "core/capabilities.py",
            "runtime/release_candidate.py", "runtime/release_discovery.py", "tests/probes/dependency_order.c",
            "action.yml", "scripts/qualification.py", "scripts/flatpak_consumer.py", "artifact/revisions.py", "artifact/revision_ledger.py",
            ".github/ci/revision-ledger.sh", ".github/workflows/containers.yml",
        } for path in paths))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as outputs:
        print(f"direct3d={str(direct3d).lower()}", file=outputs)
        print(f"base={base if re.fullmatch(r'[0-9a-f]{40}', base) else ''}", file=outputs)
        for lane, matched in reasons.items():
            print(f"{lane}={'true' if matched else 'false'}", file=outputs)
    with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
        print("### Qualification plan\n\nLane | Decision | Reason\n--- | --- | ---", file=summary)
        for lane, matched in reasons.items():
            decision = "Selected" if matched else "Skipped as unaffected"
            detail = ", ".join(matched[:3]) if matched else "No changed input mapped to this lane"
            if args.source_only and not args.full and lane != "fast":
                decision, detail = "Not qualified by this run", "Source-only event policy"
            if len(matched) > 3:
                detail += f" (+{len(matched) - 3} more)"
            # Filenames are contributor-controlled. Keep them on one table row.
            detail = detail.encode("ascii", "backslashreplace").decode().replace("\n", r"\n").replace("\r", r"\r")
            for char, entity in (("&", "&amp;"), ("<", "&lt;"), (">", "&gt;"), ("|", "&#124;")):
                detail = detail.replace(char, entity)
            print(f"{lane} | {decision} | {detail}", file=summary)
        print("\nSelection does not grant or reuse qualification; consult each selected job's result.", file=summary)


if __name__ == "__main__":
    main()
