"""Run only inside a disposable offline namespace with a private Flatpak store.

Use an installed wheel, X11 and prepared, independently verified input trees.
The optional specialist pair stays out of public CI and production catalogues.
"""
import contextlib
import ctypes
from datetime import date
import json
import os
from pathlib import Path
import select
import shutil
import stat
import subprocess as sp
import tempfile
import threading
import time
import zipfile

from artifact import revision_ledger
from artifact.desktop import desktop_target
from artifact.installed import discover
from artifact.shared_flatpak import stage_application, stage_policy
from artifact.shared_runtime import stage_runtime
from core.manifest import Manifest
from compat.static_analysis import pe_file_machine
from runtime.catalog import host_architecture
from core.sources import sha256_file as sha
from runtime import desktop_launch as cage
from runtime.shared_flatpak.policy import EXTENSION, runtime_policy

root = Path.cwd()
home = Path.home()
arch = host_architecture(os.uname().machine)
lock = desktop_target("wine-arm64ec" if arch == "aarch64" else "wine")
ordinary = f"io.github.Pelagians.Cage.Wine/{arch}/11"
print("native", arch, "page size", os.sysconf("SC_PAGE_SIZE"), lock["id"], os.environ["STABLE_DIGEST"])
special = "io.github.Pelagians.Cage.Specialist/x86_64/11"
apps = ["org.example.Cage.ZipOne", "org.example.Cage.ZipTwo"]
specialist = Path("/inputs/r3/payload").is_dir()
archive = Path("/inputs/seven/7z.exe").is_file()
if specialist:
    apps.append("org.example.Cage.Special")
assert root == Path("/work") and home == root / "home"
home.mkdir()
for var in ("XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME",
            "XDG_CONFIG_HOME", "GNUPGHOME", "FLATPAK_SYSTEM_DIR", "FLATPAK_USER_DIR"):
    (root / var).mkdir(mode=0o700)
    os.environ[var] = str(root / var)
peak = 0


def sample():
    global peak
    while True:
        fs = os.statvfs(root)
        peak = max(peak, (fs.f_blocks - fs.f_bfree) * fs.f_frsize)
        time.sleep(.25)


def run(*args, failure=False):
    result = sp.run(args, stdout=sp.PIPE, stderr=sp.STDOUT, timeout=240, text=True, errors="replace")
    if bool(result.returncode) != failure:
        print(*args, result.returncode, result.stdout[-2000:])
        raise AssertionError("unexpected status")
    return result.stdout.strip()


def fp(cmd, *args, **options):
    return run("flatpak", cmd, "--user", *args, **options)


def sign(data):
    return sp.check_output(["gpg", "--batch", "-u", keys["reviewer"], "--detach-sign", "-o", "-"], input=data)


def export(repo, directory, ref):
    which = "app" if repo == "applications" else "runtime"
    flags = [] if which == "app" else ["--runtime", "--files=files"]
    key = "--gpg-sign=" + keys[repo]
    run("flatpak", "build-export", key, *flags, repo, directory, ref.split("/")[-1])
    run("flatpak", "build-update-repo", key, repo)
    result = run("ostree", "--repo=" + repo, "rev-parse", which + "/" + ref)
    print("exported", ref, result, run("du", "-sk", repo))
    return result


def publish_runtime(ref, source, version, pin):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = stage_runtime(Path(tmp) / "runtime", "/platform", source, ref,
                             platform_commit=lock["platformCommit"],
                             platform_digest=os.environ["PLATFORM_DIGEST"], wine_digest=pin,
                             wine_version=version, wine_source=lock["baseSource"] if ref == ordinary else "WineBuilder")
        return export("runners", path, ref)


def publish_decision(sequence, revoked, approved):
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        value = runtime_policy(sequence, sorted(revoked), approved=approved, retired={})
        path = stage_policy(Path(tmp) / "extension", ordinary, value, sign, reviewer=reviewer)
        print("policy", sequence, sum(item.stat().st_size for item in (path / "files").iterdir()))
        return export("runners", path, EXTENSION + f"/{arch}/1")


@contextlib.contextmanager
def planned(path, proposal):
    if proposal is None:
        yield
        return
    path.write_text(json.dumps(proposal))
    os.environ["CAGE_REVISION_PLAN"] = str(path)
    try:
        yield
    finally:
        del os.environ["CAGE_REVISION_PLAN"]


def publish_app(app, ref, commit, histories=(), *, reuse=None, version="1", adopt=False):
    exe = "C:/Program Files/Portable/" + program.name
    args = ["a", "-y", "C:/result.7z", "7z.exe"] if archive else ["-", r"C:\result.txt", "tested"]
    recipe = dict(schemaVersion="cage.app/v0", name="portable", version=version,
                  runtime=dict(provider="wine", version="11.0", network="none"),
                  desktop=dict(id=app, name="Cage " + app.split(".")[-1], summary="Test local application construction",
                               license="LGPL-2.1-or-later", homepage="https://www.7-zip.org/", documentsDirectory="Cage"),
                  launch=dict(entrypoint=exe, args=args),
                  sources=[dict(id="local", type="archive", policy="bring-your-own-files",
                                path="sources/payload.zip", sha256=sha(payload))],
                  modules=[dict(type="files", mappings=[dict(source="sources/local/media",
                                target="C:/Program Files/Portable", mode="merge")]),
                           dict(type="check", file=dict(path=exe, sha256=sha(program)))])
    wine_version = "11.22" if ref == special else None
    if not archive:
        recipe["execution"] = dict(runtimeTargets=[
            dict(architecture=row["architecture"], provider=row["provider"], version=row["version"],
                 windowsArchitecture="i386", prefixArchitecture="win64")
            for row in (desktop_target(), desktop_target("wine-arm64ec"))])
        amd, arm = recipe["execution"]["runtimeTargets"]
        amd["flatpakMultiarchFor"] = app
        if app == apps[1]:
            # Exercise explicit AMD64 Wine selection with ARM as the primary.
            recipe["runtime"].update(provider=arm["provider"], version=arm["version"])
            if arch == amd["architecture"]:
                wine_version = amd["version"]
        if ref == special:
            recipe["execution"]["runtimeTargets"].append(dict(amd, version=wine_version))
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        path = Path(tmp) / "app"
        proposal = revision_ledger.plan(Manifest.from_dict(recipe)) if adopt else None
        with planned(path.parent / "plan.json", proposal):
            contract = stage_application(path, recipe, ref, commit, histories=histories, sign=sign, reuse_commit=reuse,
                                         reviewer=reviewer, release_date=date.today(),
                                         updates=dict(profile="archive/v1", settings=[], documents=[]),
                                         multiarch_for=app if not archive and arch == "x86_64" else None,
                                         wine_version=wine_version)
        run("appstreamcli", "validate", "--no-net", path / "files/share/metainfo" / (app + ".metainfo.xml"))
        return contract, export("applications", path, app + f"/{arch}/stable")


def data(app):
    return home / ".var/app" / app / "data"


def inspect_app(app, expected, *, retained=False):
    state = data(app) / app

    def receipts():
        return [(p.name, p.stat().st_ino, p.stat().st_mtime_ns, sha(p)) for p in sorted(state.glob("*.json"))]

    before = state.exists(), receipts()
    report = json.loads(run("python3", "-m", "cage", "apps", "inspect", app))
    assert not report["issues"] and before == (state.exists(), receipts())
    item, = report["retained" if retained else "applications"]
    assert item["state"]["status"] == expected, item
    if not retained:
        assert item["commit"] == fp("info", "--show-commit", app)
        runtime, = item["runtime"]["deployments"]
        assert runtime["commit"] == fp("info", "--show-commit", runtime["ref"])
    print("inspected", app, expected, "retained" if retained else "installed")
    return item["state"]


def check_launch(app, deny=False, *, rollback=False):
    # Observe opens on BOTH actual executables across the sandbox bind mount.
    # Positive controls before and after denial exercise the same monitor.
    ref = fp("info", "--show-runtime", app)
    base = Path(fp("info", "--show-location", ref)) / "files/cage/bin"
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    assert fd >= 0
    try:
        for binary in ("wine", "wineserver"):
            assert libc.inotify_add_watch(fd, bytes(base / binary), 32) > 0
        state = data(app) / app
        before = snapshot(state) if deny else None
        if not deny and state.exists():
            # Preserve the structural checks without hashing successful launches.
            assert not state.is_symlink() and state.is_dir()
            for path in cage._members(state):
                mode = path.lstat().st_mode
                assert not mode & 0o6000 and (stat.S_ISREG(mode) or stat.S_ISDIR(mode) or stat.S_ISLNK(mode))
        if not state.exists() and not deny:
            inspect_app(app, "uninitialized")
            assert not select.select([fd], [], [], 0)[0], "inspection opened Wine"
            # The first Wine probe runs under the lifecycle lock, before wineboot.
            with sp.Popen(["flatpak", "run", "--user", app], stdout=sp.PIPE, stderr=sp.STDOUT,
                          text=True, errors="replace") as process:
                try:
                    assert select.select([fd], [], [], 120)[0]
                    assert discover(app)["applications"][0]["state"]["status"] == "busy"
                    output, _ = process.communicate(timeout=240)
                except BaseException:
                    process.kill()
                    raise
                assert process.returncode == 0, (app, process.returncode, output[-2000:])
                print("inspected", app, "busy during construction")
        else:
            output = fp("run", app, *(["--cage-rollback"] if rollback else []), failure=deny)
        try:
            events = os.read(fd, 65536)
        except BlockingIOError:
            events = b""
        print("launch", app, "open events", len(events) // 16, output[-320:])
        if deny:
            assert not events and before == snapshot(state)
            assert "compatibility runtime" in output or "Software Updates" in output
        else:
            assert events
            observed = inspect_app(app, "initialized")
            assert not select.select([fd], [], [], 0)[0], "inspection opened Wine"
            active = json.loads((state / "state.json").read_text())["active"]
            assert observed["activeGeneration"] == active
            drive = state / active / "drive_c"
            if archive:
                assert (drive / "result.7z").read_bytes().startswith(b"7z")
            else:
                assert (drive / "result.txt").read_bytes().strip() == b"tested"
                assert pe_file_machine(drive / "Program Files/Portable/portable.exe") == 0x14C
                grant = "multiarch" in fp("info", "--show-permissions", app)
                assert grant == (arch == "x86_64")
                print("PE32 GDI pixel readback, exit 0, multiarch", grant, app)
            return observed
    finally:
        os.close(fd)


def snapshot(state):
    if not state.exists():
        return []
    return [row for row in cage.inventory_tree(state, state_snapshot=True)
            if row["path"] not in {"runtime-policy.json", "launch.lock"}]


def commits():
    return {name: fp("info", "--show-commit", name) for name in [*apps, ordinary, *([special] if specialist else [])]}


def editor_proof():
    """Publish to private remotes only after exercising the installed editor."""
    import xml.etree.ElementTree as ET
    import gui

    inputs = Path("/inputs")
    recipe = json.loads((inputs / "editor.json").read_text())
    app = recipe["desktop"]["id"]
    state = data(app) / app
    ledger = state / "state.json"
    run("git", "init", "-q", "--bare", "qa.git")
    run("git", "init", "-q")
    run("git", "remote", "add", "origin", str(root / "qa.git"))
    wm = sp.Popen(["openbox"])
    ref = app + f"/{arch}/stable"

    def observe(deployed, committed, expected="initialized"):
        observed = inspect_app(app, expected)
        report = json.loads(run("python3", "-m", "cage", "components", "check", app, "--format", "flatpak"))
        assert report["revision"] == deployed and report["committedRevision"] == committed, report
        assert not report["updatesAvailable"] and not report["components"]
        assert report["matchesActiveState"] is (None if committed is None else deployed == committed)
        print("editor metadata", report)
        return observed

    def stage(recipe, proposal, history):
        source, = recipe["sources"]
        archive = inputs / Path(source["path"]).name
        # Use Flatpak's verified local extra-data cache in the disconnected store.
        cache = Path(os.environ["FLATPAK_USER_DIR"]) / "extra-data" / source["sha256"]
        cache.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(archive, cache / archive.name)
        path = Path(tempfile.mkdtemp(dir=root)) / "app"
        with planned(path.parent / "plan.json", proposal):
            launch = stage_application(path, recipe, ordinary, stable, histories=history, sign=sign,
                                       reviewer=reviewer, release_date=date.today(),
                                       updates=recipe["desktop"]["updates"], portable=archive)
        run("bash", "/proof/compose-flatpak-catalog.sh", path / "files", app)
        for key in ("appRevision", "inputsSha256"):
            assert launch["application"][key] == proposal[key]
        return launch, path

    saved = ""
    zoom = None

    def edit(label, revision, count, *, interrupt=False, rollback=False):
        nonlocal saved, zoom
        before = ledger.read_bytes() if ledger.exists() else None
        process = sp.Popen(["flatpak", "run", "--user", app, *(["--cage-rollback"] if rollback else [])])
        def opened():
            assert process.poll() is None, f"launcher exited {process.returncode}"
            dialog = sp.run(["xdotool", "search", "--onlyvisible", "--name", "^Create new file$"],
                            capture_output=True, text=True)
            if not dialog.returncode:
                assert not saved
                gui.command("xdotool", "windowactivate", "--sync", dialog.stdout.splitlines()[-1])
                gui.command("xdotool", "key", "--clearmodifiers", "alt+y")
                return
            handle = gui.window()
            if "proof.txt" in gui.command("xdotool", "getwindowname", handle):
                return handle

        handle = gui.wait_for(opened, label, seconds=180)
        # Check migration before sending any editor input. An interrupted
        # trial has its own private document, never the retry's source.
        relative = "drive_c/users/Public/Documents/proof.txt"
        prefix = state / "prefix"
        if count > 1:
            assert ledger.read_bytes() == before
            prefix = state / json.loads(before)["active"]
            transaction = json.loads((state / "transaction.json").read_text())
            if transaction["status"] == "trial":
                assert (prefix / relative).read_bytes() == saved.encode(), "committed document changed"
                prefix = state / transaction["candidate"]
        document = prefix / relative
        if saved:
            assert document.read_bytes() == saved.encode(), (label, "before edit", document.read_bytes())
            print("editor before input", label, prefix, saved, flush=True)

        gui.focus_editor(handle)
        # Deliberately overwrite the disposable trial. On retry, collapse
        # any selection and append at the end of this single-line proof.
        gui.command("xdotool", "key", "--clearmodifiers", "ctrl+a" if interrupt else "End")
        gui.command("xdotool", "type", "--clearmodifiers", "--delay", "15", "update" if interrupt else label)

        def dirty():
            return gui.command("xdotool", "getwindowname", handle).startswith("*")

        gui.wait_for(dirty, "editor received input")
        gui.command("xdotool", "key", "--clearmodifiers", "ctrl+s")
        gui.wait_for(lambda: not dirty(), "save")
        expected = "update" if interrupt else saved + label
        assert document.read_bytes() == expected.encode(), (label, "after edit", document.read_bytes())
        if interrupt:
            run("flatpak", "kill", app)
            assert process.wait(timeout=60) != 0 and ledger.read_bytes() == before
            observe(2, 1, "recovery")
            return
        saved = expected
        if zoom is None:
            gui.command("xdotool", "key", "--clearmodifiers", "alt+v")
            gui.command("xdotool", "key", "--delay", "80", "Home", *(["Down"] * 6), "Right", "Home", "Return")
        gui.close_application()
        assert process.wait(timeout=60) == 0
        record = json.loads(ledger.read_text())
        assert len(record["generations"]) == count
        assert prefix == state / record["active"]
        assert document.read_bytes() == saved.encode(), document.read_bytes()
        config, = prefix.glob("drive_c/users/*/AppData/Roaming/Notepad++/config.xml")
        actual = ET.parse(config).find(".//GUIConfig[@name='ScintillaPrimaryView']").attrib["zoom"]
        assert actual != "0" and zoom in (None, actual)
        zoom = actual
        exe = prefix / "drive_c/Program Files/Notepad++/notepad++.exe"
        assert sha(exe) == recipe["modules"][-1]["file"]["sha256"]
        observed = observe(revision, revision)
        assert observed["appCommit"] == fp("info", "--show-commit", app)
        assert stable == fp("info", "--show-commit", ordinary)
        print("editor GUI", label, recipe["version"], revision, prefix, count, sha(exe), sha(document),
              saved, "zoom", zoom, "runtime", stable, "app", observed["appCommit"])
        return ledger.read_bytes()

    def publish(proposal, changed=True):
        result = revision_ledger.publish(Manifest.from_dict(recipe), proposal)
        assert result["changed"] is changed
        print("editor Git", result)
        return result["commit"]

    first = json.loads((inputs / "plan.json").read_text())
    assert revision_ledger.plan(Manifest.from_dict(recipe), initialize=True) == first
    one, path = stage(recipe, first, [])
    base = export("applications", path, ref)
    fp("install", "-y", "applications", app)
    fp("update", "--appstream", "applications")
    assert app in fp("search", "--columns=application", "Notepad").split()
    print("signed catalogue search", arch, app)
    observe(1, None, "uninitialized")
    initial = edit("first", 1, 1)
    assert edit("reopen", 1, 1) == initial
    publish(first)

    recipe["desktop"]["summary"] += " (revised)"
    second = revision_ledger.plan(Manifest.from_dict(recipe))
    assert second["appRevision"] == 2 and first["inputsSha256"] != second["inputsSha256"]
    history = [([one], [base])]
    two, path = stage(recipe, second, history)
    assert ledger.read_bytes() == initial and fp("info", "--show-commit", app) == base
    candidate = export("applications", path, ref)
    fp("update", "-y", app)
    observe(2, 1)
    edit("interrupted", 2, 2, interrupt=True)
    updated = edit("update", 2, 2)
    tip = publish(second)

    # A fresh publisher reproduces the package contract. Skip exporting a duplicate.
    run("git", "clone", "-q", "--no-checkout", "qa.git", "repeat")
    with contextlib.chdir(root / "repeat"):
        repeat = revision_ledger.plan(Manifest.from_dict(recipe))
        assert repeat == dict(second, baseCommit=tip)
        assert stage(recipe, repeat, history)[0] == two
        assert publish(repeat, changed=False) == tip
    assert edit("repeat", 2, 2) == updated
    fp("update", "-y", "--commit=" + base, app)
    observe(1, 2)
    edit("rollback", 1, 3, rollback=True)
    assert run("git", "--git-dir=qa.git", "rev-parse", "cage-revisions") == tip
    fp("update", "-y", "--commit=" + candidate, app)
    edit("reapply", 2, 4)

    recipe = json.loads((inputs / "next.json").read_text())
    next_plan = revision_ledger.plan(Manifest.from_dict(recipe))
    assert next_plan["appRevision"] == 1 and next_plan["key"] != first["key"]
    _, path = stage(recipe, next_plan, [([one, two], [base, candidate])])
    export("applications", path, ref)
    fp("update", "-y", app)
    observe(1, 2)
    edit("version", 1, 5)
    publish(next_plan)
    wm.terminate()
    wm.wait(timeout=10)


# Ubuntu's Flatpak queries system services even for a private user install.
# Supply only a disposable bus inside the test PID and network namespaces.
# The outer namespace has no host bus, and ends all test processes on exit.
if shutil.which("dbus-daemon"):
    address = "unix:path=/run/test-bus"
    sp.run(["dbus-daemon", "--session", "--fork", "--address=" + address], check=True)
    os.environ["DBUS_SYSTEM_BUS_ADDRESS"] = address

threading.Thread(target=sample, daemon=True).start()
# Flatpak 1.14 opens an existing system directory without initializing it.
run("ostree", "init", "--repo=FLATPAK_SYSTEM_DIR/repo", "--mode=bare-user-only")
assert not fp("list") and not fp("remotes") and not run("flatpak", "list", "--system")
display = sp.Popen(["/tools/Xvfb", ":87", "-screen", "0", "1280x800x24", "-nolisten", "tcp", "-ac"],
                   env={**os.environ, "LD_LIBRARY_PATH": "/tools"})
keys = {}
for name in ("applications", "runners", "reviewer"):
    run("gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
        "--quick-gen-key", name + " <test@example.org>", "rsa2048", "sign", "1d")
    rows = run("gpg", "--with-colons", "--list-keys", name)
    keys[name] = next(line.split(":")[9] for line in rows.splitlines() if line.startswith("fpr:"))
    run("gpg", "--output", name + ".gpg", "--export", keys[name])
reviewer = (root / "reviewer.gpg").read_bytes()
payload = root / "payload.zip"
# A privately prepared archive fixture can exercise an independent payload.
program = Path("/inputs/seven/7z.exe") if archive else Path("/inputs/portable.exe")
if not archive:
    assert pe_file_machine(program) == 0x14C
    print("PE32 GDI pixel probe", sha(program))
with zipfile.ZipFile(payload, "w") as zipped:
    for file in ([program, program.with_name("7z.dll")] if archive else [program]):
        zipped.writestr(zipfile.ZipInfo(file.name), file.read_bytes())
stable = publish_runtime(ordinary, "/stable", lock["version"], os.environ["STABLE_DIGEST"])
approved = {stable: ordinary}
if specialist:
    r3 = publish_runtime(special, "/inputs/r3/payload", "11.22", os.environ["R3_DIGEST"])
    approved[r3] = special
first = publish_decision(1, [], approved)
contracts = {}
for app in apps:
    ref, commit = (ordinary, stable) if app in apps[:2] else (special, r3)
    contracts[app] = publish_app(app, ref, commit)
for repo in ("runners", "applications"):
    fp("remote-add", "--gpg-import=" + repo + ".gpg", repo, (root / repo).as_uri())
for i, app in enumerate(apps):
    fp("install", "-y", "applications", app)
    if i == 0:
        assert fp("info", "--show-commit", EXTENSION) == first
        assert special.split("/")[0] not in fp("list", "--runtime")
    print(fp("list", "--columns=ref,origin,active"))
    data(app).mkdir(parents=True, exist_ok=True)
    shutil.copyfile(payload, data(app) / "payload.zip")
    check_launch(app)
    state = data(app) / app
    ledger = (state / "state.json").read_bytes()
    drive = state / json.loads(ledger)["active"] / "drive_c"
    (drive / ("result.7z" if archive else "result.txt")).unlink()
    (data(app) / "payload.zip").unlink()
    check_launch(app)
    assert (state / "state.json").read_bytes() == ledger
    shutil.copyfile(payload, data(app) / "payload.zip")
    (data(app) / "document.txt").write_text("retained")
    print(run("du", "-sk", data(app), "FLATPAK_USER_DIR"), "peak", peak)
if not specialist:
    survivor, removed = apps[:2]
    assert data(survivor).resolve() != data(removed).resolve()
    fp("uninstall", "-y", removed)
    assert fp("info", "--show-commit", ordinary) == stable
    check_launch(survivor)
    fp("install", "-y", "applications", removed)
    check_launch(removed)
if Path("/inputs/editor.json").exists():
    editor_proof()
    # Upgrade the exact original unnumbered package, then run its own launcher
    # for rollback. The next signed platform update starts from that legacy app.
    legacy = apps[1]
    original_contract, original_commit = contracts[legacy]
    publish_app(legacy, ordinary, stable, [([original_contract], [original_commit])], adopt=True)
    fp("update", "-y", legacy)
    assert check_launch(legacy)["appRevision"] == 1
    fp("update", "-y", "--commit=" + original_commit, legacy)
    assert "appRevision" not in check_launch(legacy, rollback=True)
    assert check_launch(legacy)["appCommit"] == original_commit
    print("legacy adoption and rollback", original_commit)
# Consecutive signed platform deployments reuse the original Wine payload.
# Each one names both its immediate application predecessor and its physical builder.
app = apps[0]
state = data(app) / app
prefix = state / "prefix"
document = data(app) / "document.txt"
original = (prefix.stat().st_ino, document.stat().st_ino, sha(document), sha(state / "origin.json"),
            sha(prefix / ".cage-state.json"))
builder = stable
sizes = []
for sequence in (2, 3):
    ref = "runtime/" + ordinary
    run("flatpak", "build-commit-from", "--force", "--src-ref=" + ref,
        "--gpg-sign=" + keys["runners"], "runners", ref)
    stable = run("ostree", "--repo=runners", "rev-parse", ref)
    assert stable not in approved
    approved[stable] = ordinary
    publish_decision(sequence, [], approved)
    for app_id in apps[:2]:
        contract, previous = contracts[app_id]
        contracts[app_id] = publish_app(app_id, ordinary, stable, [([contract], [previous])], reuse=builder)
    if sequence == 2:
        # A policy-approved runtime is still wrong for an older signed app.
        fp("update", "-y", EXTENSION, ordinary)
        check_launch(apps[0], deny=True)
    fp("update", "-y", EXTENSION, ordinary, *apps[:2])
    for app_id in apps[:2]:
        observed = check_launch(app_id)
        assert observed["constructionIdentity"] != observed["deploymentIdentity"]
        assert observed["appCommit"] == contracts[app_id][1]
    assert original == (prefix.stat().st_ino, document.stat().st_ino, sha(document), sha(state / "origin.json"),
                        sha(prefix / ".cage-state.json"))
    ledger = (state / "state.json").read_bytes()
    generations = json.loads(ledger)["generations"]
    assert len(generations) == 1 and generations[0]["deployment"]["appCommit"] == contracts[app][1]
    sizes.append(len(ledger))
    print("reuse", stable, original, sizes, run("du", "-sk", prefix, document, state / "state.json"))
assert sizes[0] == sizes[1]
contract, previous = contracts[app]
publish_app(app, ordinary, stable, [([contract], [previous])], version="2")
fp("update", "-y", app)
check_launch(app)
assert len(json.loads((state / "state.json").read_bytes())["generations"]) == 2
old = commits()
victim = apps[-1]
denied = [r3 if specialist else stable]
permitted = {c: ref for c, ref in approved.items() if c not in denied}
second = publish_decision(4, denied, permitted)
fp("update", "-y", EXTENSION)
assert commits() == old and fp("info", "--show-commit", EXTENSION) == second
for app in reversed(apps):
    check_launch(app, deny=app == victim or not specialist)
assert json.loads((data(victim) / victim / "runtime-policy.json").read_bytes())["policy"]["sequence"] == 4
fp("update", "-y", "--commit=" + first, EXTENSION)
check_launch(victim, deny=True)
fp("uninstall", "-y", victim)
inspect_app(victim, "initialized", retained=True)
fp("uninstall", "-y", EXTENSION)
fp("install", "-y", "--no-related", "applications", victim)
assert EXTENSION not in fp("list", "--runtime")
check_launch(victim, deny=True)
fp("install", "-y", "runners", EXTENSION)
check_launch(victim, deny=True)
if specialist:
    r4 = publish_runtime(special, "/inputs/r4/payload", "11.22", os.environ["R4_DIGEST"])
    fp("update", "-y", special)
    check_launch(victim, deny=True)
    publish_decision(5, denied, {**permitted, r4: special})
    fp("update", "-y", EXTENSION)
    check_launch(victim, deny=True)
    contract, predecessor = contracts[victim]
    publish_app(victim, special, r4, [([contract], [predecessor])])
    fp("update", "-y", victim)
    check_launch(victim)
    fp("update", "-y", "--commit=" + r3, special)
    check_launch(victim, deny=True)
    fp("update", "-y", special)
    check_launch(victim)
assert all((data(app) / "document.txt").read_text() == "retained" for app in apps)
print("PASSED", run("du", "-sk", "FLATPAK_USER_DIR", home, "runners", "applications"), "peak", peak)
