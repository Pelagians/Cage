"""Construct native .NET Framework from explicitly authorized inputs."""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import time

from artifact.storage import real_path
from core.chocolatey import load_asset_bytes
from core.media import extract_archive
from foundations import identity
from foundations.framework.identity import ASSETS
from foundations.producer import _run_owned, acquire, ensure_runner_image


def require_authorization(path: Path | None, construction: dict) -> None:
    if path is None:
        raise ValueError("no local .NET Framework use authorization; supply --foundation-authorization for this exact plan")
    approval = json.loads(real_path(path).read_bytes())
    if (approval.get("schemaVersion") != "cage.cfw-local-authorization/v1"
            or approval.get("constructionSha256") != construction["constructionSha256"]
            or approval.get("operation") != "install-and-run-on-linux-wine"
            or not isinstance(approval.get("reviewReference"), str) or not approval["reviewReference"].strip()):
        raise ValueError("use authorization must cover these exact inputs and installation/execution on Linux Wine")


def build(stage: Path, plan: dict, *, authorization: Path | None, inputs: Path | None,
          offline: bool, timeout: int) -> tuple[dict, dict, dict]:
    require_authorization(authorization, plan)
    target = plan["target"]
    ensure_runner_image(target, offline=offline)
    for name in ("inputs.json", "construct.py", "ManagedReceipt.cs"):
        shutil.copyfile(ASSETS / name, stage / name)
    shutil.copyfile(identity.ASSETS / "identity.py", stage / "identity.py")
    (stage / "home").mkdir(mode=0o700)
    common = (
        "--rm", "--pull=never", "--read-only", "--network=none", "--userns=keep-id",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--http-proxy=false", "--image-volume=ignore",
        "--tmpfs", "/tmp:rw,exec,mode=1777", "--env", "HOME=/work/home", "--workdir", "/work",
        "--volume", f"{stage}:/work:Z",
    )
    # Verify runner identity and private display access before acquiring Windows inputs.
    observed = json.loads(_run_owned(stage, common, target["image"], "/usr/bin/python3", "/work/identity.py"))
    identity.verify_observation(plan, observed)
    metrics = acquire(stage, plan, inputs, offline=offline)
    for name in ("dotnet", "chocolatey"):
        extract_archive(stage / "dependencies" / plan["dependencies"][name]["filename"], stage / name)
    (stage / "smoke.nupkg").write_bytes(load_asset_bytes("cage-chocolatey-smoke.0.1.0.nupkg"))
    launched = time.monotonic()
    output = _run_owned(stage, common, target["image"], "/usr/bin/python3", "/work/construct.py", timeout=timeout)
    evidence = json.loads((stage / "workload-completed.json").read_bytes())
    if (not re.fullmatch(r"[0-9a-f]{32}", evidence["receiptToken"])
            or "Proving Chocolatey bootstrap and offline package lifecycle" not in output):
        raise ValueError("foundation producer did not finish its Windows-side proof sequence")
    return observed, {**evidence["checks"], "wineIdentity": True}, {
        **metrics, "workloadSeconds": round(time.monotonic() - launched, 3),
    }
