"""Compile and verify a portable payload before constructing a private seed."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile

from artifact.bundle import create_bundle
from artifact.desktop import desktop_target, normalize_seed, validate_desktop_recipe
from artifact.revisions import identity, revision_fields
from artifact.storage import directory_fd, read_json
from core.capabilities import TARGET_FIELDS
from runtime.catalog import guest_machine
from runtime.shared_flatpak import REF, WINE_VERSION, flatpak_instance, proton, workspace
from runtime.shared_flatpak.extra_data import EXTRA, check_mount, https, verify_file
from builder.desktop_construction import preflight_sources, verify_staging
from builder.pipeline import compile_build_script
from core import media, windows_paths, wine_prefix
from core.manifest import Manifest
from core.media import _safe_stage_name, stage_media
from core.sources import sha256_file
from core.windows_paths import split_path
from runtime import desktop_launch as desktop
from runtime.desktop_launch import DesktopError, _sync_directory, digest_json

RUNTIME = Path("/usr/cage")
DELIVERY = Path("/app/share/cage/plan.json")
# Flatpak's /tmp can be a small per-user tmpfs. Compile the private disk
# path into the reviewed script. Never reuse an existing scratch tree.
SCRATCH = Path("/var/tmp/cage-first-launch")
# Preserve the bounds of existing signed deliveries with no reviewed inventory.
ZIP_LIMIT = 64 * 1024**2
EXPANDED_LIMIT = 256 * 1024**2
ENTRY_LIMIT = 4096
SCHEMA = "cage.flatpak-first-launch/v1"
SHA256 = re.compile("[0-9a-f]{64}")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _authorize(manifest, target, multiarch_for):
    execution = manifest.execution
    requests = manifest.permissions.get("requests", [])
    gpu = next((r for r in requests if r.get("class") == "gpu"), None)
    audio = next((r for r in requests if r["kind"] == "audio"), None)
    if manifest.schema_version == "cage.app/v1":
        required = [r for r in requests if r is not gpu and r is not audio]
        if audio and audio["access"] != "playback-and-capture":
            if audio["required"]:
                raise DesktopError("PulseAudio requires combined playback and capture access")
            audio = None
        if (execution["targets"] != ["flatpak"] or execution["environment"] != "local-desktop"
                or execution["fallbacks"] or manifest.runtime.wine_graphics != "xwayland"
                or (gpu and ("renderer" not in execution or gpu["hotplug"] != "startup-only"))
                or {r["kind"] for r in required} - {"multiarch"} != {"display"}
                or any(not r["required"] or r.get("backend", "x11") != "x11" for r in required)):
            raise DesktopError("shared construction requires local Flatpak X11 and only required capabilities")
        if not manifest.runtime_target and target["version"] != manifest.runtime.version:
            raise DesktopError("selected runtime target was not requested")
    requested = (any(r["kind"] == "multiarch" for r in requests)
                 or "flatpakMultiarchFor" in (manifest.runtime_target or {}))
    if multiarch_for != (manifest.desktop["id"] if requested else None):
        raise DesktopError("multiarch needs both a recipe request and matching publisher approval")
    if target.get("launcher") == "umu":
        if (not manifest.runtime_target or manifest.schema_version != "cage.app/v1"
                or requested != (target["architecture"] == "x86_64")):
            raise DesktopError("Proton requires an explicit target and AMD64 multiarch approval")
        # UMU needs the Flatpak spawn portal for its own nested runtime.
        # The restricted installer has no bus, so it cannot prepare Proton.
        if audio and audio["required"]:
            raise DesktopError("Proton setup cannot isolate required audio")
        audio = None
    grants = {"gpu": gpu} if gpu else {}
    if audio:
        grants["audio"] = audio
    return grants


def device_flags(plan):
    flags = ["--device=dri"] if plan.get("gpu") else []
    if "audio" in plan:
        flags.append("--socket=pulseaudio")
    return flags


def compile_plan(recipe, ref, commit, *, wine_version=None, mono=None, multiarch_for=None,
                 portable_size=None, portable_budget=None):
    """Compile on both sides. The shared runner replaces the eager SDK/base target."""
    match = REF.fullmatch(ref)
    if not match or not SHA256.fullmatch(commit):
        raise DesktopError("expected an exact shared runtime ref and commit")
    try:
        manifest = Manifest.from_dict(recipe).for_target(match["architecture"], wine_version=wine_version)
    except ValueError as exc:
        raise DesktopError(str(exc)) from exc
    if "resolutionRegistry" in manifest.desktop or "dpi" in manifest.desktop:
        raise DesktopError("desktop display defaults require eager construction")
    if (manifest.compatibility or not manifest.launch
            or manifest.runtime.network != "none"
            or not manifest.modules or manifest.modules[-1].type != "check"):
        raise DesktopError("construction requires an offline recipe and a pinned executable")
    if manifest.launch.env:
        from dataclasses import replace
        env = manifest.launch.env
        if mono is not None or not env.items() <= {("TZ", "UTC"), ("FEX_MONOHACKS", "0")}:
            raise DesktopError("unsupported portable launch environment")
        # The pipeline emits exports in insertion order. Match canonical signed JSON.
        manifest = replace(manifest, launch=replace(manifest.launch, env=dict(sorted(env.items()))))
    check = manifest.modules[-1].file
    if (not check or check.get("path") != manifest.launch.entrypoint or not check.get("exists", True)
            or not SHA256.fullmatch(check.get("sha256") or "")):
        raise DesktopError("construction requires a pinned launch executable")
    normalized = canonical(manifest.to_dict())
    if b"/opt/cage" in normalized or b"/workspace" in normalized:
        raise DesktopError("reserved construction path in recipe")
    if match["architecture"] == "aarch64" and (mono is not None or wine_version is not None):
        raise DesktopError("ARM shared construction requires the exact portable Wine/FEX target")
    if mono is not None:
        from runtime.shared_flatpak.chocolatey import compile_mono
        if wine_version is not None or portable_size is not None or portable_budget is not None:
            raise DesktopError("unexpected Wine or portable source substitution for Mono")
        plan, script = compile_mono(manifest, mono)
    else:
        plan, script = _portable(manifest, portable_size, portable_budget)
    umu = plan["target"].get("launcher") == "umu"
    if umu and wine_version is not None:
        raise DesktopError("cannot substitute Wine for Proton")
    fields = ("launcher",) if umu else ("wineVersionOutput", "wine", "wineserver")
    target = {key: plan["target"][key] for key in ("provider", "version", "graphics", *fields)}
    if wine_version is not None:
        if not WINE_VERSION.fullmatch(wine_version):
            raise DesktopError("unqualified Wine version")
        target.update(version=wine_version, wineVersionOutput="wine-" + wine_version)
    if match["architecture"] != plan["target"]["architecture"]:
        raise DesktopError("runtime target does not match the qualified Flatpak architecture")
    if manifest.execution:
        target.update({k: plan["target"][k] for k in TARGET_FIELDS - target.keys()})
    if manifest.runtime_target:
        target["windowsArchitecture"] = manifest.runtime_target["windowsArchitecture"]
    plan.update(_authorize(manifest, target, multiarch_for))
    if umu:
        target.update(wineDllDirectory="ge/files/lib/wine")
    elif match["architecture"] == "aarch64":
        from runtime.arm64ec import WINE_DLL_DIRECTORY, shared_target
        pin = shared_target(audio="audio" in plan)
        target.update(wineDllDirectory=WINE_DLL_DIRECTORY, payloadDigest=pin["payloadDigest"])
    approval = {"multiarchFor": multiarch_for} if multiarch_for is not None else {}
    plan.update(approval)
    plan.update(schemaVersion=SCHEMA, manifestDigest=hashlib.sha256(normalized).hexdigest(),
                target=dict(target, runtime=ref, commit=commit),
                buildScriptSha256=hashlib.sha256(script.encode()).hexdigest())
    envelope = dict(schemaVersion=SCHEMA, recipe=recipe, runtime=ref, commit=commit,
                    constructionDigest=digest_json(plan), **approval)
    if wine_version is not None:
        envelope["wineVersion"] = wine_version
    if portable_budget is not None:
        envelope["portableBudget"] = portable_budget
    if portable_size is not None:
        envelope["portableSize"] = portable_size
    if mono is not None:
        envelope["mono"] = mono
    return envelope, manifest, plan, script


def portable_inventory(path, archive):
    size = path.stat().st_size
    if not archive:
        return dict(size=size, expanded=size, entries=1)
    if not zipfile.is_zipfile(path):
        raise DesktopError("expected a ZIP archive")
    with zipfile.ZipFile(path) as z:
        items = z.infolist()
        return dict(size=size, expanded=sum(i.file_size for i in items), entries=len(items))


def _portable(manifest, size, budget):
    target = validate_desktop_recipe(manifest, shared=True)
    if target["architecture"] == "aarch64" and (not manifest.runtime_target or target["graphics"] != "x11"):
        raise DesktopError("shared ARM construction requires a declared X11 target")
    modules = [m.type for m in manifest.modules]
    if (len(manifest.sources) != 1 or modules not in (["files", "check"], ["files", "registry", "check"])
            or len(manifest.modules[0].mappings) != 1):
        raise DesktopError("expected one portable source, mapping and executable check")
    registry = manifest.modules[1] if len(modules) == 3 else None
    if registry and (registry.file or not registry.changes or registry.view != "default" or registry.user != "application"):
        raise DesktopError("expected inline registry changes for the application")
    source = manifest.sources[0]
    mapping = manifest.modules[0].mappings[0]
    archive = source.type == "archive"
    if (source.source or not source.path or "source" not in mapping or not SHA256.fullmatch(source.sha256 or "")
            or mapping.get("sha256") not in (None, source.sha256)):
        raise DesktopError("expected a single checksum-pinned portable input")
    plan = dict(target=target, inputs={mapping["source"]: source.id})
    if budget is not None:
        if (not isinstance(budget, dict) or set(budget) != {"size", "expanded", "entries"}
                or any(type(n) is not int or not 0 < n < 2**63 for n in budget.values())
                or (size is not None and budget["size"] != size)
                or (not archive and (budget["expanded"] != size or budget["entries"] != 1))):
            raise DesktopError("invalid portable construction budget")
        plan["portableBudget"] = budget
    if size is None:
        if (source.policy != "bring-your-own-files" or source.url or not archive
                or source.path != "sources/payload.zip" or mapping["source"] != "sources/local/media"
                or "exclude" in mapping):
            raise DesktopError("expected the local BYO ZIP or explicit portable acquisition")
    else:
        https(source.url)
        extension = "zip" if archive else "exe"
        if (source.policy != "redistributable" or type(size) is not int or not 0 < size <= (budget["size"] if budget else ZIP_LIMIT)
                or not re.fullmatch(r"sources/[A-Za-z0-9][A-Za-z0-9._-]{0,126}\." + extension, source.path)):
            raise DesktopError("expected one bounded, redistributable ZIP or executable")
        plan["downloads"] = [dict(name=Path(source.path).name, size=size, url=source.url, sha256=source.sha256)]

    drive, folder = split_path(mapping["target"])
    exe_drive, entrypoint = split_path(manifest.launch.entrypoint)
    if (drive != "C" or exe_drive != drive or len(folder) < 2 or len(entrypoint) < 3
            or folder[0] not in {"Program Files", "Program Files (x86)", "Games"}):
        raise DesktopError("portable files require a dedicated subdirectory of Program Files, Program Files (x86) or Games")
    if archive:
        directory = Path(mapping["source"]).parent
        if (mapping.get("mode") != "merge" or "sha256" in mapping
                or mapping["source"] != f"sources/{_safe_stage_name(directory.name)}/media"
                or directory == Path(source.path)
                or entrypoint[:len(folder)] != folder or len(entrypoint) == len(folder)):
            raise DesktopError("expected one staged ZIP merge containing the launch executable")
    elif (source.type != "files" or mapping["source"] != source.path or mapping.get("mode", "copy") != "copy"
          or "exclude" in mapping or mapping["target"] != manifest.launch.entrypoint
          or not mapping["target"].lower().endswith(".exe") or manifest.modules[-1].file["sha256"] != source.sha256):
        raise DesktopError("expected a direct copy of the pinned executable")

    if target.get("launcher") == "umu":
        from core.modules.registry import compile_reg
        # Bind the exact regedit input to the same build digest as Wine's script.
        return plan, compile_reg(registry.changes) if registry else ""
    operations, script = compile_build_script(manifest, settle_prefix=True)
    plan["operationsDigest"] = digest_json(operations)
    plan["helpers"] = {Path(m.__file__).name: sha256_file(Path(m.__file__))
                       for m in (media, windows_paths, wine_prefix)}
    script = script.replace("/opt/cage", str(SCRATCH / "bundle")).replace("/workspace", str(SCRATCH / "inputs"))
    return plan, script


def bind_revision(envelope, plan, counter):
    """Keep the recipe unchanged. Bind both delivery and construction to the counter."""
    plan.update(counter)
    envelope.update(counter, constructionDigest=digest_json(plan))


def verified_revision(value, manifest):
    counter = revision_fields(value)
    if counter and counter["inputsSha256"] != identity(manifest)[1]:
        raise DesktopError("revision does not match resolved recipe")
    return counter


def launch_plan(recipe, plan, updates):
    target = plan["target"].copy()
    # Preserve the construction digest of pre-v1 deployments.
    if "architecture" not in target:
        lock = desktop_target(target["provider"])
        target.update({k: lock[k] for k in TARGET_FIELDS - target.keys()})
    target["flatpakRef"] = target.pop("runtime")
    environment = {"WINEDLLOVERRIDES": "winemenubuilder.exe=d;mscoree=b;mshtml="} if "mono" in plan else {}
    environment.update(recipe["launch"].get("env", {}))
    options = {}
    if "renderer" in recipe.get("execution", {}):
        options["renderer"] = recipe["execution"]["renderer"]
    if "renderer" in options or "audio" in plan:
        options["permissions"] = device_flags(plan)
    counter = revision_fields(plan)
    if counter:
        # A same-version rebuild cannot silently change handlers or grants.
        options["activation"] = {k: recipe[k] for k in ("permissions", "entrypoints", "fileAssociations")
                                  if k in recipe}
    return dict(**options, format="flatpak", layout={"runtime": "/usr/cage"}, environment=environment,
                payloadSha256=plan.get("payloadSha256") or recipe["sources"][0]["sha256"],
                target=target, launch=recipe["launch"], constructionDigest=digest_json(plan),
                state={"managerVersion": 1}, desktop=dict(id=recipe["desktop"]["id"], updates=updates),
                application=dict(name=recipe["name"], version=recipe["version"], **counter))


def check_executable(root, relative, manifest):
    prefix = desktop._real_path(root, relative)
    if manifest and proton.lock(manifest.runtime.provider):
        prefix = desktop._real_path(prefix, "pfx")
    if (desktop._real_path(prefix, "dosdevices") / "c:").readlink() != Path("../drive_c"):
        raise desktop.DesktopError("changed application drive")
    exe = desktop.windows_path(prefix, manifest.launch.entrypoint)
    desktop._real_path(prefix, exe.relative_to(prefix))
    if not exe.is_file() or sha256_file(exe) != manifest.modules[-1].file["sha256"]:
        raise desktop.DesktopError("changed executable retained")
    if manifest.runtime_target:
        wine_prefix.registry_architecture(prefix, manifest.runtime_target["prefixArchitecture"])
    if manifest.execution:
        from compat.static_analysis import pe_file_machine
        if pe_file_machine(exe) != guest_machine(manifest.runtime_target):
            raise desktop.DesktopError("unqualified Windows executable architecture")
    return prefix


def compile_overlap(primary, plan, alternate_commit):
    """Bind one alternate deployment to this already compiled recipe and runtime ref."""
    if (not isinstance(alternate_commit, str) or not SHA256.fullmatch(alternate_commit)
            or alternate_commit == primary["commit"] or digest_json(plan) != primary["constructionDigest"]):
        raise DesktopError("invalid runtime overlap decision")
    alternate = dict(plan, target=dict(plan["target"], commit=alternate_commit))
    decision = dict(schemaVersion="cage.flatpak-runtime-overlap/v1",
                    primarySha256=hashlib.sha256(canonical(primary)).hexdigest(),
                    alternateCommit=alternate_commit, alternateDigest=digest_json(alternate),
                    allowAlternateMount=False, reusePrefixes=True)
    return decision, alternate


def verify_delivery(payload, info, approval=None):
    """Only called after checking detached signatures on the exact delivered bytes."""
    value = json.loads(payload)
    envelope, manifest, plan, script = compile_plan(
        value["recipe"], value["runtime"], value["commit"], wine_version=value.get("wineVersion"),
        mono=value.get("mono"), portable_size=value.get("portableSize"),
        portable_budget=value.get("portableBudget"), multiarch_for=value.get("multiarchFor"))
    if counter := verified_revision(value, manifest):
        bind_revision(envelope, plan, counter)
    if canonical(envelope) != payload:
        raise DesktopError("noncanonical delivery or construction digest mismatch")
    mounted = flatpak_instance(info)
    features = mounted.get("Context", "features", fallback="").split(";")
    granted = {f for f in features if f and not f.startswith("!")}
    expected = {"multiarch"} if "multiarchFor" in plan else set()
    if granted != expected or "network" in mounted.get("Context", "shared", fallback="").split(";"):
        raise DesktopError("mounted multiarch or network permissions differ from signed plan")
    installer = mounted.getboolean("Instance", "sandbox", fallback=False)
    sockets = mounted.get("Context", "sockets", fallback="").split(";")
    if "pulseaudio" in sockets:
        if installer or "audio" not in plan or "!pulseaudio" in sockets:
            raise DesktopError("unexpected PulseAudio socket")
    elif not installer and plan.get("audio", {}).get("required"):
        raise DesktopError("required PulseAudio socket is missing")
    devices = {d for d in mounted.get("Context", "devices", fallback="").split(";") if d and not d.startswith("!")}
    gpu = None if installer else plan.get("gpu")
    if devices - ({"dri"} if gpu else set()) or (gpu and gpu["required"] and not devices):
        raise DesktopError("mounted device permissions differ from signed plan")
    app = mounted["Application"]
    instance = mounted["Instance"]
    # Proton graphics mounts are authorized with the exact Tools deployment.
    if plan["target"].get("launcher") != "umu" and instance.get("app-extensions", "").strip(";"):
        raise DesktopError("unexpected mounted application extensions")
    commit = instance["runtime-commit"]
    compatible = None
    if approval is not None:
        expected, compatible = compile_overlap(envelope, plan, json.loads(approval)["alternateCommit"])
        if canonical(expected) != approval:
            raise DesktopError("runtime approval does not match the reviewed plan")
    if (app["name"] != manifest.desktop["id"] or app["runtime"] != "runtime/" + envelope["runtime"]
            or commit != plan["target"]["commit"]):
        raise DesktopError("mounted application or runtime mismatch")
    return manifest, plan, script, compatible


def _signed_bytes(path):
    payload = path.read_bytes()
    with tempfile.TemporaryDirectory(dir="/tmp") as home:
        subprocess.run(["/usr/bin/gpgv", "--homedir", home, "--keyring", DELIVERY.with_name("reviewer.gpg"),
                        str(path) + ".sig", "-"], input=payload, env={"PATH": "/usr/bin"},
                       check=True, timeout=15, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return payload


def authenticate(info):
    payload = _signed_bytes(DELIVERY)
    path = DELIVERY.with_name("overlap.json")
    approval = _signed_bytes(path) if path.exists() or path.with_suffix(".json.sig").exists() else None
    result = verify_delivery(payload, info, approval)
    plan = result[1]
    target = plan["target"]
    if "payloadDigest" in target:
        components = read_json(RUNTIME.parent / "share/cage/component-sources.json")
        if components["wine"]["inventorySha256"] != target["payloadDigest"]:
            raise DesktopError("mounted ARM Wine payload differs from the signed plan")
    if target.get("windowsArchitecture") == "i386":
        from compat.static_analysis import pe_file_machine
        modules = target.get("wineDllDirectory", "lib/wine")
        # Check the real extraction root. The signed /usr/cage/ge alias is
        # validated separately and must never bypass _real_path's link guard.
        root = RUNTIME.parent / "share/cage/ge/extra" if target.get("launcher") == "umu" else RUNTIME
        dll = desktop._real_path(root, modules + "/i386-windows/ntdll.dll")
        if not dll.is_file() or pe_file_machine(dll) != 0x14C:
            raise DesktopError("the mounted Wine runtime lacks i386 Windows modules")
    if "mono" in plan:
        from runtime.shared_flatpak.chocolatey import check_foundation
        check_foundation(plan)
    return result


def stage(payload, manifest, plan, scratch):
    workspace = scratch / "workspace"
    source = manifest.sources[0]
    if "downloads" in plan:
        if payload is not None:
            raise DesktopError("local substitution for extra-data is forbidden")
        check_mount(EXTRA, plan["downloads"])
        payload = EXTRA / plan["downloads"][0]["name"]
    snapshot = workspace / source.path
    snapshot.parent.mkdir(parents=True)
    if payload.is_symlink() or not payload.is_file():
        raise DesktopError("expected a regular portable input")
    with os.fdopen(os.open(payload, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as src:
        info = os.fstat(src.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise DesktopError("expected a regular file")
        budget = plan.get("portableBudget")
        limit = budget["size"] if budget else ZIP_LIMIT
        if info.st_size > limit or (budget and info.st_size != limit):
            raise DesktopError("portable input differs from reviewed size limit")
        with snapshot.open("xb") as dst:
            while chunk := src.read(1024 * 1024):
                if dst.tell() + len(chunk) > limit:
                    raise DesktopError("portable source exceeds reviewed size limit")
                dst.write(chunk)
    verify_file(snapshot, source.sha256)
    name, = plan["inputs"]
    staged = snapshot
    archive = source.type == "archive"
    actual = portable_inventory(snapshot, archive)
    if budget:
        if actual != budget:
            raise DesktopError("portable input differs from reviewed inventory")
    elif actual["entries"] > ENTRY_LIMIT or actual["expanded"] > EXPANDED_LIMIT:
        raise DesktopError("ZIP exceeds construction extraction limits")
    if archive:
        staged = Path(stage_media(snapshot, name=Path(name).parent.name, workspace=workspace)["stagedPath"])
    preflight_sources(manifest, workspace, plan=plan)
    inputs = scratch / "inputs"
    target = inputs / name
    target.parent.mkdir(parents=True)
    staged.rename(target)
    return inputs


def admit_construction(root, plan=None, *, umu=False, budget=None):
    """Budget an ordinary copy, even on reflink filesystems."""
    from artifact.storage import usage
    if plan is not None:
        umu = plan["target"].get("launcher") == "umu"
        budget = plan.get("portableBudget")
    mib = 1024 ** 2
    info = desktop.state_info(root, {})
    candidates = info["retainedCandidates"]
    if sum(usage(root / name)["allocatedBytes"] for name in candidates) >= 4 * 1024 * mib:
        raise DesktopError("Interrupted updates need review. Files retained.")
    # Never discount sparse files or assume a second filesystem has the same free space.
    extra = 0
    record = info["state"]
    if record:
        sources = {record["active"]}
        trial = desktop._real_path(root, "editor-trial.json")
        if trial.exists():
            name = json.loads(trial.read_bytes())["candidate"]
            if not isinstance(name, str) or not re.fullmatch("generations/[a-f0-9]{32}", name):
                raise DesktopError("Invalid recovery receipt. Files retained.")
            sources.add(name)
        else:
            # A cut after marking a prepared generation can precede the first
            # interactive trial. No application ever received this prefix.
            from runtime.shared_flatpak.retirement import unlaunched
            marked = [name for name in candidates
                      if not unlaunched(name)
                      and desktop._real_path(root, name + "/.cage-state.json").exists()]
            if marked:
                transaction = json.loads(desktop._real_path(root, "transaction.json").read_bytes())
                if (transaction.get("status") != "preparing" or marked != [transaction.get("candidate")]
                        or transaction.get("previous") != record["active"]):
                    raise DesktopError("Missing trial receipt. Review saved work before updating.")
        for name in sources:
            users = desktop._real_path(root, name + ("/pfx" if umu else "") + "/drive_c/users")
            if users.is_dir():
                size = usage(users, count_copies=True)
                extra += size["logicalBytes"] + 16384 * size["files"]
    scratch = SCRATCH.parent
    # The snapshot, extracted input and seed coexist with the next generation.
    payload = budget["expanded"] + 16384 * budget["entries"] if budget else 0
    work = 2560 * mib + (budget["size"] + 2 * payload if budget else 0)
    budgets = {root: 1280 * mib + extra + payload}
    if root.stat().st_dev == scratch.stat().st_dev:
        budgets[root] += work
    else:
        budgets[scratch] = work
    for directory, needed in budgets.items():
        if shutil.disk_usage(directory).free < needed + 128 * mib:
            raise DesktopError("Insufficient space before construction. Existing files retained.")


def share_wine_files(seed, runtime, target=None):
    lock = target or {}
    modules = runtime / lock.get("wineDllDirectory", "lib/wine")
    folders = (("system32", lock.get("architecture", "x86_64")), ("syswow64", "i386"))
    _share_files((modules / (arch + "-windows"), seed / "drive_c/windows" / folder, None)
                 for folder, arch in folders)


def share_portable_files(previous, seed, target, inventory):
    """Use only mapped files in the fresh Proton seed. Never import old bytes."""
    base = Path("pfx/drive_c", *split_path(target)[1])
    directories = {}
    for item in inventory:
        path = Path(item["path"])
        if item["type"] == "file" and path.is_relative_to(base) and ".." not in path.parts:
            directories.setdefault(path.parent, []).append(path.name)
    _share_files((previous / folder, seed / folder, names) for folder, names in directories.items())


def _share_files(directories):
    """Let Linux share equal extents without requiring shared storage."""
    import errno

    # Unlike FICLONE this compares bytes in the kernel before changing extents.
    for source, destination, names in directories:
        try:
            with directory_fd(source) as src, directory_fd(destination) as dst:
                if os.fstat(src).st_dev != os.fstat(dst).st_dev:
                    continue
                if names is None:
                    names = (n for n in os.listdir(src) if n.lower().endswith((".dll", ".exe", ".sys")))
                for name in names:
                    try:
                        original = os.stat(name, dir_fd=src, follow_symlinks=False)
                        copy = os.stat(name, dir_fd=dst, follow_symlinks=False)
                        if (not stat.S_ISREG(original.st_mode) or not stat.S_ISREG(copy.st_mode)
                                or copy.st_nlink != 1 or not copy.st_size or copy.st_size != original.st_size):
                            continue
                        flags = os.O_NOFOLLOW | os.O_NONBLOCK
                        with os.fdopen(os.open(name, flags | os.O_RDONLY, dir_fd=src), "rb") as a, \
                                os.fdopen(os.open(name, flags | os.O_RDWR, dir_fd=dst), "r+b") as b:
                            if (not os.path.samestat(original, os.fstat(a.fileno()))
                                    or not os.path.samestat(copy, os.fstat(b.fileno()))):
                                continue
                            _dedupe_ranges(a, b, copy.st_size)
                    except OSError as exc:
                        if exc.errno in (errno.ENOTTY, errno.EOPNOTSUPP, errno.EXDEV):
                            return
        except OSError:
            continue


def _dedupe_ranges(source, destination, size):
    import fcntl
    import struct

    # file_dedupe_range with one destination. Linux can shorten a successful
    # request. Keep mismatches local to one block-aligned window.
    offset = 0
    while offset < size:
        length = min(64 * 1024**2, size - offset)
        request = bytearray(struct.pack("=QQHHIqQQiI", offset, length, 1, 0, 0,
                                        destination.fileno(), offset, 0, 0, 0))
        fcntl.ioctl(source, 0xc0189436, request)  # FIDEDUPERANGE
        done, status = struct.unpack_from("=Qi", request, 40)
        if status == 1:  # FILE_DEDUPE_RANGE_DIFFERS
            offset += length
        elif status or not 0 < done <= length:
            return
        elif done < length and done % os.fstatvfs(source.fileno()).f_frsize:
            return  # Cannot resume at an unaligned offset.
        else:
            offset += done


@contextmanager
def prepared_seed(payload, manifest, plan, script, lock_fd, *, owner, check):
    """Keep the verified scratch seed alive only for the state transaction."""
    umu = plan and plan["target"].get("launcher") == "umu"
    admit_construction(owner, plan)
    # Publish the private work directory only after its matching receipt.
    if SCRATCH.is_symlink() or SCRATCH.exists():
        raise DesktopError("existing construction directory retained")
    staging = Path(tempfile.mkdtemp(dir=SCRATCH.parent, prefix=".cage-work-"))
    token = dict(nonce=os.urandom(16).hex(), inode=staging.stat().st_ino)
    desktop._write_state_record(staging / ".owner", token)
    desktop._write_state_record(owner / "work.json", token)
    staging.rename(SCRATCH)
    _sync_directory(SCRATCH.parent)
    try:
        if "mono" in plan:
            from runtime.shared_flatpak.chocolatey import build
            seed, inventory = build(manifest, plan, SCRATCH, lock_fd, check)
        else:
            seed = _build_portable(payload, manifest, plan, script, lock_fd, check, owner)
            # Proton links to the immutable tool inside the child namespace.
            inventory = desktop.inventory_tree(seed, state_snapshot=True) if umu else normalize_seed(seed)
        if not umu:
            share_wine_files(seed, RUNTIME, plan["target"])
        yield seed, inventory
    finally:
        if umu:
            proton.quiescent(owner)
        _discard_work(owner / "work.json")


def check_portable_architecture(inputs, inventory, expected, *, allow_il=False):
    from compat.static_analysis import anycpu_library, pe_file_machine

    for item in inventory:
        path = inputs / item["path"]
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(2) != b"MZ" and path.suffix.lower() not in {".exe", ".dll"}:
                continue
        machine = pe_file_machine(path)
        if machine != expected and not (allow_il and expected == 0x8664 and machine == 0x14C and anycpu_library(path)):
            raise DesktopError("unsupported portable application architecture")


def _build_portable(payload, manifest, plan, script, lock_fd, check, owner):
    inputs = stage(payload, manifest, plan, SCRATCH)
    inventory = desktop.inventory_tree(inputs)
    check_portable_architecture(inputs, inventory, guest_machine(manifest.runtime_target),
                                allow_il=manifest.launch.entrypoint.lower().endswith(".exe"))
    if plan["target"].get("launcher") == "umu":
        seed = SCRATCH / "compat"
        prefix = seed / "pfx"
        (prefix / "drive_c").mkdir(parents=True)
        (prefix / "dosdevices").mkdir()
        (prefix / "dosdevices/c:").symlink_to("../drive_c")
        # Ask the approved tool to initialize its own clean prefix before
        # recording the seed. No application or migrated data is present yet.
        env = os.environ.copy()
        command = proton.command(owner, seed, env)

        def setup(*args):
            with check(operation=lambda: subprocess.Popen(
                    [*command, *args], env=env, cwd=SCRATCH,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, pass_fds=(lock_fd,))) as child:
                if child.wait():
                    raise DesktopError("Proton prefix setup failed: " + Path(args[0]).name)
            proton.quiescent(owner)
            proton.check_setup(seed)
            check()

        setup("getcompatpath", "/")
        if script:
            # Only the clean tool prefix exists here. Never run a payload-supplied regedit.
            drive = desktop._real_path(prefix, "drive_c")
            editor = desktop._real_path(drive, "windows") / "regedit.exe"
            if not editor.is_file():
                raise DesktopError("Proton prefix is missing regedit")
            changes = drive / "cage-setup.reg"
            with changes.open("xb") as stream:
                stream.write(script.encode("utf-16"))
            setup(str(editor), "/S", r"C:\cage-setup.reg")
            changes.unlink()
        mapping, = manifest.modules[0].mappings
        windows_paths.copy_into_drive(prefix / "drive_c", split_path(mapping["target"])[1],
                                      inputs / mapping["source"], merge=mapping.get("mode") == "merge",
                                      exclusions=tuple(mapping.get("exclude", ())), sha256=mapping.get("sha256"))
        check_executable(SCRATCH, seed.name, manifest)
        return seed
    bundle = SCRATCH / "bundle"
    create_bundle(manifest, SCRATCH / "output", dry_run=False).rename(bundle)
    run = bundle / "build/run.sh"
    run.write_text(script)
    verify_staging(bundle, plan, inputs, inventory)
    if "audio" in plan:
        # Device and socket flags cover the entire outer sandbox, including wineboot.
        from runtime.shared_flatpak.chocolatey import isolated_build
        isolated_build(SCRATCH, lock_fd, check)
    else:
        env = portable_environment(SCRATCH, plan)
        env.update({k: os.environ[k] for k in ("DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR") if k in os.environ})

        def start():
            # Reserve stdin and stdout for the application, including its first invocation.
            return subprocess.Popen(["/usr/bin/bash", run], cwd=SCRATCH, env=env,
                                    stdin=subprocess.DEVNULL, stdout=2, pass_fds=(lock_fd,))

        with check(operation=start) as child:
            if child.wait():
                raise DesktopError("construction failed")
    verify_staging(bundle, plan, inputs, inventory)
    return bundle / "prefix"


def portable_environment(scratch, plan):
    home = scratch / "home"
    home.mkdir()
    env = dict(HOME=str(home), PATH=f"{RUNTIME}/bin:/usr/bin", LANG="C.UTF-8",
               CAGE_BUILD_PREFIX=str(scratch / "wine"), PYTHONSAFEPATH="1", WINEDEBUG="-all")
    if "wineDllDirectory" in plan["target"]:
        env["WINEDLLPATH"] = str(RUNTIME / plan["target"]["wineDllDirectory"])
    return env


def _discard_work(work, *, confirm=None):
    """Resume only our exact work tree. Keep both receipts through recursive deletion."""
    if not work.is_file():
        if work.exists() or SCRATCH.is_symlink() or SCRATCH.exists():
            raise DesktopError("unrecognized construction directory retained")
        return
    token = json.loads(work.read_bytes())
    if (not isinstance(token, dict) or set(token) != {"nonce", "inode"}
            or not isinstance(token["nonce"], str) or not re.fullmatch("[0-9a-f]{32}", token["nonce"])
            or type(token["inode"]) is not int):
        raise DesktopError("invalid work receipt")
    retired = SCRATCH.with_name(".cage-discard-" + token["nonce"])
    live = SCRATCH.is_symlink() or SCRATCH.exists()
    if live and (retired.is_symlink() or retired.exists()):
        raise DesktopError("ambiguous construction directories retained")
    tree = SCRATCH if live else retired
    if tree.is_symlink() or tree.exists():
        info = tree.lstat()
        marker = desktop._real_path(tree, ".owner")
        if (not stat.S_ISDIR(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o700
                or info.st_uid != os.getuid() or info.st_ino != token["inode"]):
            raise DesktopError("changed construction directory retained")
        # Only an empty retired directory may have lost its marker at the last unlink.
        if marker.is_file():
            if json.loads(marker.read_bytes()) != token:
                raise DesktopError("changed construction marker retained")
        elif live or any(tree.iterdir()):
            raise DesktopError("unrecognized construction directory retained")
        fd = os.open(tree, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            def verify(directory):
                if not os.path.samestat(info, os.fstat(fd)) or not os.path.samestat(info, directory.lstat()):
                    raise DesktopError("changed construction directory retained")
                if live or os.listdir(fd):
                    with os.fdopen(os.open(".owner", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)) as owner:
                        if json.load(owner) != token:
                            raise DesktopError("changed construction marker retained")

            if live:
                if confirm:
                    confirm()
                verify(SCRATCH)
                SCRATCH.rename(retired)
                _sync_directory(retired.parent)
            verify(retired)
            for name in os.listdir(fd):
                if name != ".owner":
                    if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                        shutil.rmtree(name, dir_fd=fd)
                    else:
                        os.unlink(name, dir_fd=fd)
            _sync_directory(retired)
            verify(retired)
            if ".owner" in os.listdir(fd):
                os.unlink(".owner", dir_fd=fd)
            if not os.path.samestat(info, retired.lstat()):
                raise DesktopError("changed construction directory retained")
        finally:
            os.close(fd)
        retired.rmdir()
    _sync_directory(retired.parent)
    work.unlink()
    _sync_directory(work.parent)


def _partial_proof(root, tree, identity):
    """The same inode moves from prefix.partial to prefix before the ledger commits."""
    proof = desktop._real_path(root, "partial.json")
    if proof.exists():
        record = read_json(proof)
        if (type(record.get("inode")) is not int or record["inode"] <= 0
                or record != dict(inode=record["inode"], identity=identity)
                or tree.exists() and record["inode"] != tree.lstat().st_ino):
            raise DesktopError("Unknown partial construction retained")
        return record


def _finish_construction(root, intent, proof):
    # Flushing a promoted prefix or removing a partial can take time.
    pending = root / "origin.pending"
    if read_json(pending) != intent or _partial_proof(root, root / "prefix", intent["identity"]) != proof:
        raise DesktopError("Changed construction receipts retained")
    if proof:
        (root / "partial.json").unlink()
    pending.unlink()
    _sync_directory(root)


def recover_construction(root, launch, confirm, *, app_commit, routes=()):
    """Under the lifecycle lock, reconcile an unlaunched seed without running its builder."""
    _discard_work(desktop._real_path(root, "work.json"), confirm=confirm)
    pending = desktop._real_path(root, "origin.pending")
    prefix = desktop._real_path(root, "prefix")
    receipt = desktop._real_path(root, "origin.json")
    partial = desktop._real_path(root, "prefix.partial")
    if not pending.exists():
        if partial.exists() or os.path.lexists(root / "partial.json"):
            raise DesktopError("Unknown partial construction retained")
        return
    intent = read_json(pending)
    original = intent.get("identity")
    if (not isinstance(original, dict) or not isinstance(original.get("seedDigest"), str)
            or not SHA256.fullmatch(original["seedDigest"])):
        raise DesktopError("invalid interrupted construction receipt")
    # A replacement must explicitly accept this exact origin. A longer path
    # cannot authorize skipping its mandatory intermediate.
    origins = [(launch, app_commit)]
    origins.extend((r["ancestors"][0], r["appCommits"][0]) for r in routes
                   if len(r["ancestors"]) == 1 and app_commit not in r["appCommits"])
    for contract, commit in origins:
        identity = desktop.plan_identity(dict(contract, seedDigest=original["seedDigest"]))
        if intent == dict(constructionDigest=contract["constructionDigest"], identity=identity, appCommit=commit):
            break
    else:
        raise DesktopError("interrupted construction belongs to a different release")
    if (any(os.path.lexists(root / name) for name in ("generations", "transaction.json", "editor-trial.json"))
            or prefix.exists() and partial.exists()):
        raise DesktopError("Ambiguous partial construction retained")
    proof = _partial_proof(root, prefix if prefix.exists() else partial, identity)
    if prefix.exists():
        if contract["target"].get("launcher") == "umu":
            state = desktop._real_path(root, "state.json")
            if (not desktop._has_drive(prefix, proton=True)
                    or read_json(prefix / ".cage-state.json") != identity
                    or receipt.exists() and read_json(receipt) != intent):
                raise DesktopError("changed initial Proton trial")
            # Only the original release can retry an unfinished trial. An
            # approved successor can finish cleanup after both records commit.
            if not state.exists():
                if commit != app_commit or not proof:
                    raise DesktopError("missing or changed initial trial receipt")
                return intent
            if not receipt.exists() or read_json(state) != identity:
                raise DesktopError("inconsistent initial trial")
            _finish_construction(root, intent, proof)
            return
        # The prefix may have been promoted before either external record was durable.
        marker = desktop._real_path(prefix, ".cage-state.json")
        inventory = [i for i in desktop.inventory_tree(prefix) if i["path"] != marker.name]
        if (json.loads(marker.read_bytes()) != identity or digest_json(inventory) != identity["seedDigest"]
                or (receipt.exists() and json.loads(receipt.read_bytes()) != intent)):
            raise DesktopError("interrupted prefix changed; data retained")
        desktop.initialize_state(prefix, inventory, root, identity)
        desktop._flush_tree(prefix)
        desktop._write_state_record(receipt, intent)
    else:
        if (receipt.exists() or os.path.lexists(root / "state.json")
                or commit != app_commit and not any(not r["ancestors"] for r in routes)):
            raise DesktopError("incomplete application state retained")
        if proof and not partial.exists():
            # An interrupted cleanup can leave only the receipt. Keep it
            # as evidence since its inode can no longer be verified.
            with directory_fd(root) as fd:
                workspace.publish(fd, "partial.json", ".initial-" + os.urandom(16).hex())
            proof = None
        elif partial.exists():
            info = partial.lstat()
            if proof:
                # The marker appears after the seed copy and before the durable rename.
                marker = desktop._real_path(partial, ".cage-state.json")
                if marker.exists() and read_json(marker) != identity:
                    raise DesktopError("Conflicting partial construction retained")
                shutil.rmtree(partial)
            elif (stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                  and stat.S_IMODE(info.st_mode) == 0o700 and not any(partial.iterdir())):
                # Interrupted between mkdir and the ownership receipt. Preserve the unproven inode.
                with directory_fd(root) as fd:
                    workspace.publish(fd, partial.name, ".initial-" + os.urandom(16).hex())
            else:
                raise DesktopError("Unknown partial construction retained")
        _sync_directory(root)
    _finish_construction(root, intent, proof)


def construct(payload, manifest, plan, script, root, launch, lock_fd, *, check, app_commit):
    with prepared_seed(payload, manifest, plan, script, lock_fd, owner=root, check=check) as (seed, inventory):
        desktop.migration_space(root, seed)
        identity = desktop.plan_identity(dict(launch, seedDigest=digest_json(inventory)))
        intent = dict(constructionDigest=launch["constructionDigest"], identity=identity, appCommit=app_commit)
        check(operation=lambda: desktop._write_state_record(root / "origin.pending", intent))
        umu = launch["target"].get("launcher") == "umu"
        desktop.initialize_state(seed, inventory, root, identity, durable=True, authorize=check, proton=umu)
        if umu:
            return intent
        proof = _partial_proof(root, root / "prefix", identity)
        desktop._write_state_record(root / "origin.json", intent)
        _finish_construction(root, intent, proof)
