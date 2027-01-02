"""Authorize the mounted complete deployment independently of seed compatibility."""
import fcntl
import json
import os
from pathlib import Path
import re

from runtime import desktop_launch as desktop
from runtime.shared_flatpak import REF, first_launch as construction, flatpak_instance, proton

EXTENSION = "io.github.Pelagians.Cage.Policy"
TOOLS = "io.github.Pelagians.Cage.Tools"
TOOL_PROGRAMS = {"umu-run", "pressure-vessel-unruntime", "pressure-vessel-wrap"}
I386 = ("org.freedesktop.Platform.Compat.i386=", "org.freedesktop.Platform.GL32.")
POLICY = Path("/usr/share/cage/policy/runtime-policy.json")
COMMIT = re.compile("[a-f0-9]{64}")


class Refusal(desktop.DesktopError):
    """Only these messages may be passed through to a desktop dialog."""


def runtime_policy(sequence, revoked, *, approved, retired):
    """Records are scoped to one application-pinned reviewer keyring."""
    if (type(sequence) is not int or sequence < 1 or not isinstance(revoked, list)
            or any(not isinstance(c, str) or not COMMIT.fullmatch(c) for c in revoked)
            or sorted(set(revoked)) != revoked):
        raise desktop.DesktopError("invalid runtime policy")
    for table in (approved, retired):
        if not isinstance(table, dict) or any(
                not COMMIT.fullmatch(commit) or not isinstance(ref, str) or not REF.fullmatch(ref)
                for commit, ref in table.items()):
            raise desktop.DesktopError("invalid runtime scope")
    if approved.keys() & retired.keys() or (approved.keys() | retired.keys()) & set(revoked):
        raise desktop.DesktopError("conflicting runtime decisions")
    return dict(schemaVersion="cage.flatpak-runtime-policy/v1", sequence=sequence,
                approved=approved, retired=retired, revoked=revoked)


def accept_runtime_policy(policy, previous):
    for record in (policy,) if previous is None else (policy, previous):
        if not isinstance(record, dict) or record != runtime_policy(
                record.get("sequence"), record.get("revoked"),
                approved=record.get("approved"), retired=record.get("retired")):
            raise desktop.DesktopError("unexpected runtime policy scope")
    if previous is not None and policy != previous:
        if policy["sequence"] <= previous["sequence"]:
            raise desktop.DesktopError("stale or conflicting runtime policy")
        if not set(previous["revoked"]).issubset(policy["revoked"]):
            raise desktop.DesktopError("runtime policy dropped a revocation")


def require_runtime(policy, ref, commit, *, existing=False):
    if commit in policy["revoked"]:
        raise Refusal("This compatibility runtime was withdrawn. Open Software Updates to continue.")
    if (policy["approved"].get(commit) != ref
            and not (existing and policy["retired"].get(commit) == ref)):
        raise Refusal("This application requires a compatibility runtime update. Open Software Updates to continue.")


def tools_approval(provider, parent_ref, parent_commit, tools_commit, files, *, native, app):
    """One decision for the assembled tools and both payloads and both graphics inventories."""
    match = REF.fullmatch(parent_ref)
    if not match or not COMMIT.fullmatch(parent_commit) or not COMMIT.fullmatch(tools_commit):
        raise desktop.DesktopError("invalid tools deployment")
    # The two i386 extensions must belong to one owner. Keep the two lists
    # separate in the grant, even when the runtime supplies both ABIs.
    compat = [e for e in native if e.startswith(I386)]
    if match["architecture"] == "x86_64":
        if ((compat and app) or sum(e.startswith(I386[0]) for e in compat or app) != 1
                or not any(e.startswith(I386[1]) for e in compat or app)):
            raise Refusal("Missing or conflicting compatibility extensions. Open Software Updates to continue.")
    elif app or compat:
        raise Refusal("Unexpected application extensions.")
    for name in proton.PAYLOADS.values():
        if sum(e.startswith(name + "=") for e in native) != 1:
            raise Refusal("Missing or duplicate compatibility payload. Check Software Updates or repair the installation.")
    if not any(e.startswith("org.freedesktop.Platform.GL.") for e in native):
        raise Refusal("Missing graphics extensions. Open Software Updates to continue.")
    ref = f"{TOOLS}/{match['architecture']}/1"
    rows = desktop.inventory_tree(files)
    for name in TOOL_PROGRAMS:
        path = desktop._real_path(files, "bin/" + name)
        if not path.is_file() or not path.stat().st_mode & 0o100:
            raise Refusal("Missing compatibility tool. Open Software Updates to continue.")
    companions = {path.name for path in (files / "stock-bin").iterdir()}
    if {p.name for p in (files / "bin").iterdir()} - {".ref"} != companions | TOOL_PROGRAMS:
        raise Refusal("Incomplete compatibility tools. Open Software Updates to continue.")
    for name in companions:
        link = files / "bin" / name
        if not link.is_symlink() or os.readlink(link) != "../stock-bin/" + name:
            raise Refusal("Incorrect compatibility tool link. Open Software Updates to continue.")
    # Flatpak supplies this empty deployment lock outside the exported tree.
    rows = [r for r in rows if not (r["path"] == "bin/.ref" and r.get("bytes") == 0)]
    # Flatpak can stack branches of one ID. Their order affects the visible files.
    key = desktop.digest_json(["cage.proton-tools/v4", provider, parent_ref, parent_commit,
                               ref, tools_commit, desktop.digest_json(rows), native, app])
    return key, ref


def require_tools(policy, instance, target):
    runtime = instance.get("runtime-extensions", "").split(";")
    mounts = [m.split("=", 1)[1] for m in runtime if m.startswith(TOOLS + "=")]
    native = [m for m in runtime if m and m.partition("=")[0] not in (TOOLS, EXTENSION)]
    if target.get("launcher") != "umu":
        if mounts or any(m.startswith(I386) or m.partition("=")[0] in proton.PAYLOADS.values() for m in native):
            raise Refusal("Unexpected compatibility tools for this application.")
        return None
    if len(mounts) != 1 or not COMMIT.fullmatch(mounts[0]):
        raise Refusal("Missing or duplicate compatibility tools. Open Software Updates to continue.")
    commit, = mounts
    app = list(filter(None, instance.get("app-extensions", "").split(";")))
    withdrawn = set(policy["revoked"]).union(policy["retired"])
    if commit in withdrawn or any(m.partition("=")[2] in withdrawn for m in native + app):
        raise Refusal("A compatibility component was withdrawn. Open Software Updates to continue.")
    alias = desktop._real_path(construction.RUNTIME, "tools") / "pv"
    if not alias.is_symlink() or alias.readlink() != Path("../..") / proton.PV:
        raise Refusal("Invalid compatibility tools layout.")
    key, ref = tools_approval(target["provider"], target["runtime"], instance["runtime-commit"],
                              commit, desktop._real_path(construction.RUNTIME.parent, proton.PV), native=native, app=app)
    if policy["approved"].get(key) != ref:
        raise Refusal("Unapproved tools or graphics for this runtime. Open Software Updates to continue.")
    return key


def recorded_policy(receipt):
    if (set(receipt) != {"authority", "policy"} or receipt["policy"] is None
            or not isinstance(receipt["authority"], str) or not COMMIT.fullmatch(receipt["authority"])):
        raise desktop.DesktopError("invalid local runtime policy receipt")
    return receipt["policy"]


def _record(root, policy, authority, *, learn, operation=None):
    # Independent of the long-lived launch lock so a refused secondary
    # activation can durably inform an already-running owner. Never replace
    # the lock inode with the atomic receipt.
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(root, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        path = desktop._real_path(root, "runtime-policy.json")
        previous = None
        if path.exists():
            receipt = json.loads(path.read_bytes())
            previous = recorded_policy(receipt)
            if receipt["authority"] != authority:
                raise desktop.DesktopError("policy authority changed")
        elif any((root / name).exists() for name in
                 ("state.json", "prefix", "work.json", "origin.pending", "origin.json", "generations")):
            raise desktop.DesktopError("missing previously accepted runtime policy")
        accept_runtime_policy(policy, previous)
        if policy != previous:
            if not learn:
                raise desktop.DesktopError("runtime authorization changed during launch")
            desktop._write_state_record(path, dict(authority=authority, policy=policy))
            desktop._sync_directory(root.parent)
        if operation:
            return operation()
    finally:
        os.close(fd)


def authorize(root, parser):
    """Authenticate first, persist even a denial, then check actual mounts."""
    instance = parser["Instance"]
    mounts = instance.get("runtime-extensions", "").removesuffix(";").split(";")
    if (sum(m.startswith(EXTENSION + "=") for m in mounts) != 1
            or sum(m.startswith(TOOLS + "=") for m in mounts) > 1
            or any(not re.fullmatch(r"(?:" + "|".join(map(re.escape, (EXTENSION, TOOLS, *proton.PAYLOADS.values()))) +
                                    r"|org\.freedesktop\.Platform\.(?:Compat\.i386|GL(?:32)?\.[A-Za-z0-9_-]+))=[0-9a-f]{64}", m)
                   for m in mounts)):
        raise Refusal("Runtime authorization is missing or invalid. Open Software Updates to continue.")
    raw = construction._signed_bytes(POLICY)
    policy = json.loads(raw)
    if raw != construction.canonical(policy):
        raise desktop.DesktopError("noncanonical runtime policy")
    authority = construction.sha256_file(construction.DELIVERY.with_name("reviewer.gpg"))
    _record(root, policy, authority, learn=True)
    runtime = parser["Application"]["runtime"]
    ref = runtime.removeprefix("runtime/")
    match = REF.fullmatch(ref)
    if (not runtime.startswith("runtime/") or not match
            or not COMMIT.fullmatch(instance["app-commit"]) or not COMMIT.fullmatch(instance["runtime-commit"])
            or instance["arch"] != match["architecture"] or instance["branch"] != "stable"
            or any(not re.fullmatch(r"org\.freedesktop\.Platform\.(Compat\.i386|GL32\.[A-Za-z0-9_-]+)=[0-9a-f]{64}", m)
                   for m in instance.get("app-extensions", "").removesuffix(";").split(";") if m)):
        raise desktop.DesktopError("unsupported Flatpak instance")
    commit = instance["runtime-commit"]
    require_runtime(policy, ref, commit, existing=True)

    def check(*, existing=False, operation=None):
        require_runtime(policy, ref, commit, existing=existing)
        return _record(root, policy, authority, learn=False, operation=operation)

    return instance, policy, check
