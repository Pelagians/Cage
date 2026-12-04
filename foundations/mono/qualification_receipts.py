"""Verify the complete local public-app proof before skipping qualification."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys


def expected_files() -> set[str]:
    names = {"local-qualification.json"}
    for app in ("7zip", "jq"):
        names.update({f"{app}.build.json", f"{app}.package.json", f"{app}.inputs.json",
                      f"{app}.foundation.json"})
        for trial in (1, 2):
            base = f"{app}-run-{trial}"
            names.update({f"{base}.json", f"{base}/receipt.json", f"{base}/data.bin"})
    return names


def _file(root: Path, name: str) -> Path:
    path = root / name
    if not path.is_file() or path.resolve(strict=True) != path:
        raise ValueError(f"missing or non-regular qualification receipt: {name}")
    return path


def _digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def write(root: Path) -> None:
    root = root.resolve(strict=True)
    manifest = {name: _digest(_file(root, name)) for name in sorted(expected_files())}
    temporary = root / "receipt-files.json.part"
    temporary.write_text(json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    temporary.replace(root / "receipt-files.json")


def is_current(root: Path, family: str, key: str) -> bool:
    try:
        root = root.resolve(strict=True)
        marker = json.loads(_file(root, "local-qualification.json").read_bytes())
        if marker != {"family": family, "constructionSha256": key, "publicWorkloads": "PASS"}:
            return False
        files = json.loads(_file(root, "receipt-files.json").read_bytes())
        return (isinstance(files, dict) and set(files) == expected_files()
                and all(_digest(_file(root, name)) == digest for name, digest in files.items()))
    except (OSError, ValueError, TypeError, RuntimeError):
        return False


def verify_producer(index: Path, root: Path, proof: Path, family: str, key: str) -> None:
    from foundations.cfw import cache
    from foundations.cfw.producer import ensure_runner_image

    plan, = (entry for entry in json.loads(index.read_bytes())["foundations"]
             if entry["target"]["family"] == family and entry["constructionSha256"] == key)
    construction = {name: value for name, value in plan.items()
                    if name not in {"constructionSha256", "requiredProofs", "dependencies"}}
    profile = cache.read_verified(cache.root_path(root) / key, construction=construction)
    ensure_runner_image(plan["target"], offline=True)
    for app in ("7zip", "jq"):
        receipt = _file(proof.resolve(strict=True), f"{app}.foundation.json")
        if _digest(receipt) != profile["manifestSha256"]:
            raise ValueError(f"{app}: qualification used a different sealed producer manifest")


if __name__ == "__main__":
    action, directory, *identity = sys.argv[1:]
    if action == "write":
        write(Path(directory))
    elif action == "check":
        raise SystemExit(0 if is_current(Path(directory), *identity) else 1)
    elif action == "check-producer":
        cache_root, proof, family, key = identity
        verify_producer(Path(directory), Path(cache_root), Path(proof), family, key)
    else:
        raise SystemExit("expected write, check or check-producer")
