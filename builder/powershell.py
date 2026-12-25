"""Prepare one reviewed offline dependency catalog, without a managed seed."""
import argparse
import json
from pathlib import Path
import hashlib
from zipfile import ZipFile

from builder.dependency_lock import CATALOG
from compat.static_analysis import pe_file_machine, pe_identity
from core.sources import sha256_file
from foundations import synchro
from foundations.producer import acquire


def prepare(work, inputs=None, *, offline=False, policy="bring-your-own-licensed-media"):
    pins = synchro.dependencies()
    pins["powershell"] = synchro.POWERSHELL
    acquire(work, {"dependencies": pins}, inputs, offline=offline)
    root = work / "dependencies"
    sources = [dict(id=name, path=pin["filename"], sha256=pin["sha256"], policy=policy,
                    type="archive" if name == "powershell" else "files") for name, pin in pins.items()]
    pwsh = synchro.PWSH.replace("\\", "/")
    archive = synchro.POWERSHELL
    with ZipFile(root / archive["filename"]) as package:
        engine = package.read("pwsh.exe")
        if pe_identity(engine)[1] != 0x8664 or hashlib.sha256(engine).hexdigest() != synchro.PWSH_SHA256:
            raise ValueError("expected AMD64 PowerShell")
    mappings = []
    for name, (system, machine, _) in synchro.WRAPPERS.items():
        pin = pins[name]
        if pe_file_machine(root / pin["filename"]) != machine:
            raise ValueError(f"wrong architecture for {name}")
        mappings.append(dict(source=pin["filename"], sha256=pin["sha256"],
                             target="C:/" + synchro.destination(system)))
    operations = [
        dict(type="extract", source=archive["filename"], sha256=archive["sha256"], target=pwsh.rsplit("/", 1)[0]),
        dict(type="files", mappings=mappings),
        dict(type="registry", changes=[dict(action="set", key=synchro.ENVIRONMENT, name="PWSH_PATH",
                                            value=synchro.PWSH)]),
    ]
    files = [dict(path=pwsh, sha256=synchro.PWSH_SHA256)]
    files.extend(dict(path=m["target"], sha256=m["sha256"]) for m in mappings)
    row = dict(sources=sources, operations=operations, verify=[dict(type="check", file=f) for f in files])
    return dict(schemaVersion=CATALOG, dependencies={f"powershell@{synchro.CORE_VERSION}/amd64": row})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--policy", choices=["bring-your-own-licensed-media", "redistributable"],
                        default="bring-your-own-licensed-media")
    args = parser.parse_args()
    args.workspace.mkdir(exist_ok=True)
    catalog = prepare(args.workspace, args.inputs, offline=args.offline, policy=args.policy)
    path = args.workspace / "catalog.json"
    with path.open("x") as output:
        json.dump(catalog, output, indent=2)
    print(sha256_file(path), path)
