"""Test helpers for constructing truthfully runnable Cage bundles."""
from __future__ import annotations

import base64
import json
import re
import shutil
from pathlib import Path

from artifact.bundle import update_bundle_execution_metadata
from core.windows_paths import prefix_target


def record_successful_build_task(bundle: Path, argv: list[str]) -> None:
    """Record the exact status that the normal build wrapper would publish."""
    encoded = next(arg.partition("=")[2] for arg in argv if arg.startswith("CAGE_BUILD_SCRIPT_B64="))
    execution_id = re.search(r"CAGE_EXECUTION_ID=([a-f0-9]{32})", base64.b64decode(encoded).decode())[1]
    (bundle / "logs" / f"build-task-{execution_id}.status").write_text(f"{execution_id} 0\n")


def materialize_runnable_prefix(
    bundle: Path,
    *,
    entrypoint: str,
    chocolatey: bool = False,
) -> None:
    """Populate the canonical prefix and mark it runnable for unit tests."""
    prefix = bundle / "prefix"
    shutil.rmtree(prefix, ignore_errors=True)
    (prefix / "drive_c/windows").mkdir(parents=True)
    manifest = json.loads((bundle / "manifest.cage.json").read_text(encoding="utf-8"))
    architecture = (manifest.get("compatibility") or {}).get("arch", "win64")
    for hive in ("system.reg", "user.reg", "userdef.reg"):
        (prefix / hive).write_text(f"WINE REGISTRY Version 2\n\n#arch={architecture}\n", encoding="utf-8")

    executable = prefix_target(prefix, entrypoint)
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_bytes(b"MZ-test-executable")

    if chocolatey:
        choco = prefix / "drive_c/ProgramData/chocolatey/choco.exe"
        choco.parent.mkdir(parents=True, exist_ok=True)
        choco.write_bytes(b"MZ-test-chocolatey")
        (bundle / "metadata/cfw-runtime-manifest.json").write_text(
            json.dumps({
                "interfaces": {
                    "chocolatey": {
                        "windowsPath": r"C:\ProgramData\chocolatey\choco.exe",
                        "prefixRelativePath": "drive_c/ProgramData/chocolatey/choco.exe",
                        "queryLauncher": "wine",
                        "packageLauncher": "wineconsole",
                    },
                },
            }, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    files = [path for path in prefix.rglob("*") if path.is_file()]
    metadata = {
        "schemaVersion": "cage.prefix-materialization/v0",
        "completed": True,
        "fileCount": len(files),
        "byteSize": sum(path.stat().st_size for path in files),
    }
    (bundle / "metadata/prefix-materialization.json").write_text(
        json.dumps(metadata, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    update_bundle_execution_metadata(
        bundle,
        state="runnable",
        runnable=True,
        dry_run=False,
        materialized_prefix=True,
        has_default_launch=True,
        exit_code=0,
        log_excerpt="test fixture materialized canonical prefix",
    )
