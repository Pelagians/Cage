"""Passive native deployment and state inspection without a producer checkout."""
import configparser
import fcntl
import json
from pathlib import Path
import subprocess

import pytest

from cage.cli import main

APP = "org.Other.Editor"
REF = APP + "/x86_64/beta"
RUNTIME = "org.Other.Wine/x86_64/11"
COMMIT = "a" * 64


@pytest.fixture
def installed(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    for scope in ("user", "system"):
        root = tmp_path / scope
        monkeypatch.setenv("FLATPAK_" + scope.upper() + "_DIR", str(root))
        (root / "repo").mkdir(parents=True)
        (root / "repo/config").touch()
    apps, runtimes, calls = {}, {}, []

    def deployment(ref=REF, scope="user", shared=True):
        app = ref.split("/")[0]
        path = tmp_path / scope / "app" / ref / COMMIT
        apps[scope, ref] = path
        folder = path / "files/share/cage"
        folder.mkdir(parents=True)
        (path / "metadata").write_text(f"[Application]\nname={app}\nruntime={RUNTIME}\n"
            "command=cage-desktop-launch\n[Context]\nsockets=x11;\n[Environment]\nPRIVATE=secret\n")
        recipe = dict(schemaVersion="cage.app/v1", desktop=dict(id=app, name="Editor"), version="7",
                      runtime=dict(provider="wine", version="11.0"), permissions=dict(requests=[]))
        if shared:
            (folder / "plan.json").write_text(json.dumps(dict(schemaVersion="cage.flatpak-first-launch/v1",
                recipe=recipe, runtime=RUNTIME, commit="b"*64, constructionDigest="c"*64)))
        else:
            folder /= app
            folder.mkdir()
            (folder / "desktop.json").write_text(json.dumps(dict(schemaVersion="cage.desktop-export-plan/v0",
                format="flatpak", desktop=recipe["desktop"], application=dict(version="7"), recipe=recipe)))
            (folder / "manifest.cage.json").write_text(json.dumps(recipe))
        return path

    def native(command, **kwargs):
        assert command[0] == "flatpak" and command[1] in ("list", "info")
        calls.append(command)
        table = runtimes if "--runtime" in command or command[-1].startswith("runtime/") else apps
        if command[1] == "list":
            text = ""
            for scope, ref in table:
                if "--system" in command and scope != "system":
                    continue
                if scope not in ("user", "system"):
                    scope = f"system ({scope})"
                text += f"{ref}\telsewhere\t{scope}\n"
        else:
            scope = next((arg.split("=", 1)[1] for arg in command if arg.startswith("--installation=")),
                         "user" if "--user" in command else "system")
            path = table[scope, command[-1].split("/", 1)[1]]
            text = f"{path.name} {path}\n"
        return subprocess.CompletedProcess(command, 0, stdout=text)
    monkeypatch.setattr(subprocess, "run", native)
    return deployment, apps, runtimes, calls


def test_metadata_parsed_once_per_discovery(installed, tmp_path, monkeypatch, capsys):
    deploy, *_ = installed
    deploy()
    deploy("org.Other.Second/x86_64/beta", scope="system")
    for scope in ("user", "system"):
        overrides = tmp_path / scope / "overrides"
        overrides.mkdir()
        (overrides / "global").write_text("[Environment]\nSECRET=hidden\n")
    parsed = []
    read = configparser.ConfigParser.read_string

    def count(parser, data):
        parsed.append(data)
        return read(parser, data)

    monkeypatch.setattr(configparser.ConfigParser, "read_string", count)
    assert "hidden" not in json.dumps(cli(capsys, "apps", "list"))
    assert len(parsed) == 4
    (tmp_path / "user/overrides/global").write_text("[Context]\nsockets=wayland;\n")
    assert "wayland" in json.dumps(cli(capsys, "apps", "list"))


def cli(capsys, *args, status=0):
    assert main(list(args)) == status
    result = json.loads(capsys.readouterr().out)
    assert result["schemaVersion"]
    return result


def test_native_inventory_and_diagnostics(installed, tmp_path, capsys):
    deploy, apps, runtimes, calls = installed
    deploy()
    runtimes["system", RUNTIME] = tmp_path / "system/runtime" / RUNTIME / ("d"*64)
    deploy("org.Other.Second/x86_64/stable", "system", shared=False)
    other = deploy("org.Other.Plain/x86_64/beta")
    (other / "metadata").write_text("[Application]\nname=org.Other.Plain\ncommand=normal\n")
    (other / "files/share/cage/plan.json").unlink()
    overrides = tmp_path / "user/overrides"
    overrides.mkdir()
    (overrides / APP).write_text("[Context]\nsockets=!x11;\n")
    def snapshot():
        return {p: (p.stat().st_ino, p.stat().st_mtime_ns) for p in tmp_path.rglob("*")}
    before = snapshot()
    report = cli(capsys, "apps", "list")
    first, second = report["applications"]
    assert first["state"]["status"] == "uninitialized" and first["origin"] == "elsewhere"
    assert report["runtimeUsers"]["runtime/" + RUNTIME] == [APP, "org.Other.Second"]
    assert first["commit"] == COMMIT and first["ref"] == "app/" + REF
    assert first["permissions"]["effective"] is None and "!x11" in json.dumps(first["permissions"]["overrides"])
    assert "secret" not in json.dumps(report)
    assert first["runtime"]["deployments"][0]["commit"] == "d"*64
    assert second["installation"] == "system" and second["constructionProfile"] == "eager"
    assert len([c for c in calls if c[1]=="list"]) == 2
    assert len([c for c in calls if c[-1]=="runtime/"+RUNTIME]) == 1
    assert cli(capsys, "storage", "status", "--installed")["installed"] == report
    assert cli(capsys, "doctor", "--required-free-mib", "0", "--installed")["storage"]["installed"] == report
    assert before == snapshot()
    deploy(scope="system")
    assert cli(capsys, "apps", "inspect", APP, status=15)["issues"]
    (apps["user", REF] / "metadata").write_text("[Environment]\nsecret malformed line\n")
    assert "secret" not in json.dumps(cli(capsys, "apps", "list", status=15))
    assert cli(capsys, "apps", "inspect", APP, "--installation", "system")["applications"][0]["installation"] == "system"


@pytest.mark.parametrize("clean", [False, True])
def test_named_system_installation(installed, tmp_path, capsys, clean, monkeypatch):
    deploy, _, runtimes, calls = installed
    deploy(scope="private")
    runtimes["private", RUNTIME] = tmp_path / "private/runtime" / RUNTIME / ("d"*64)
    user = tmp_path / "absent"
    if clean:
        monkeypatch.setenv("FLATPAK_USER_DIR", str(user))
    for args in (["list"], ["inspect", APP, "--installation", "private"]):
        app, = cli(capsys, "apps", *args)["applications"]
        runtime, = app["runtime"]["deployments"]
        assert app["installation"] == runtime["installation"] == "private"
    assert all("--installation=private" in cmd for cmd in calls if cmd[1] == "info")
    assert not user.exists()


def test_busy_pending_and_retained(installed, tmp_path, capsys):
    deploy, apps, _, _ = installed
    deploy()
    root = tmp_path / ".var/app" / APP / "data" / APP
    root.mkdir(parents=True)
    with (root / "launch.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        assert cli(capsys, "apps", "inspect", APP)["applications"][0]["state"]["status"] == "busy"
    from runtime.shared_flatpak.policy import runtime_policy
    receipt = root / "runtime-policy.json"
    evidence = dict(policy=runtime_policy(1, [], approved={"b"*64: RUNTIME}, retired={}), authority="e"*64)
    receipt.write_text(json.dumps(evidence))
    for work in (root / "work.json", root / "partial.json"):
        work.write_text("{}")
        assert cli(capsys, "apps", "list")["applications"][0]["state"]["status"] == "recovery"
        assert cli(capsys, "doctor", "--installed", "--required-free-mib", "0", status=15)["problems"]
        work.unlink()
    (root / "prefix/drive_c").mkdir(parents=True)
    identity = dict(schemaVersion="cage.desktop-state/v1", runtimeDigest="c"*64, seedDigest="b"*64)
    for path in (root/"state.json", root/"prefix/.cage-state.json"):
        path.write_text(json.dumps(identity))
    assert cli(capsys, "apps", "list", status=15)["applications"][0]["state"]["status"] == "inconsistent"
    (root/"origin.json").write_text(json.dumps(dict(identity=identity, appCommit=COMMIT, constructionDigest="c"*64)))
    tx = root / "transaction.json"
    pending = dict(status="trial", action="update", previous="prefix", candidate="generations/"+"b"*32)
    tx.write_text(json.dumps(pending))
    broken = cli(capsys, "apps", "inspect", APP, status=15)["applications"][0]["state"]
    assert broken["status"] == "inconsistent" and "missing interrupted trial" in broken["error"]
    problems = cli(capsys, "doctor", "--installed", "--required-free-mib", "0", status=15)["problems"]
    assert sum("missing interrupted trial" in p for p in problems) == 1
    tx.write_text(json.dumps(dict(pending, status="preparing")))
    assert cli(capsys, "apps", "inspect", APP)["applications"][0]["state"]["status"] == "recovery"
    for invalid in (None, {}):
        if invalid is None:
            receipt.unlink()
        else:
            receipt.write_text(json.dumps(invalid))
        observed = cli(capsys, "apps", "inspect", APP, status=15)["applications"][0]["state"]
        assert observed["status"] == "inconsistent" and observed["recovery"]
    receipt.write_text(json.dumps(evidence))
    apps.clear()
    retained = cli(capsys, "apps", "list")
    assert not retained["applications"] and retained["retained"][0]["applicationId"] == APP
    assert (root/"transaction.json").exists()


@pytest.mark.parametrize("damage", ["digest", "scope", "policy"])
def test_damaged_local_receipt_blocks_healthy_report(installed, tmp_path, capsys, monkeypatch, damage):
    from types import SimpleNamespace
    from tests.test_shared_policy import installed as lifecycle, APP as app

    installed[0](app + "/x86_64/beta")
    data = tmp_path / ".var/app" / app / "data"
    data.mkdir(parents=True)
    with monkeypatch.context() as env:
        root, run = lifecycle.__wrapped__(data, env, SimpleNamespace())
        run("1"*64, COMMIT)
    path = root / ("runtime-policy.json" if damage == "policy" else "origin.json")
    receipt = json.loads(path.read_bytes())
    if damage == "digest":
        del receipt["constructionDigest"]
    else:
        receipt["extra"] = False
    path.write_text(json.dumps(receipt))
    before = path.read_bytes()
    result = cli(capsys, "doctor", "--installed", "--required-free-mib", "0", status=15)
    assert not result["healthy"] and len(result["problems"]) == 1
    assert result["storage"]["installed"]["applications"][0]["state"]["status"] == "inconsistent"
    assert path.read_bytes() == before


@pytest.mark.parametrize("damage", ["missing", "link", "malformed", "mismatch"])
def test_bad_deployments(installed, tmp_path, capsys, damage):
    deploy, *_ = installed
    plan = deploy() / "files/share/cage/plan.json"
    original = plan.rename(tmp_path / "outside")
    if damage == "link":
        plan.symlink_to(original)
    elif damage == "malformed":
        plan.write_text("[]")
    elif damage == "mismatch":
        plan.write_text(original.read_text().replace(APP, "org.Other.NotIt"))
    result = cli(capsys, "apps", "inspect", APP, status=15)
    assert result["issues"] and not result["applications"]


def test_unavailable_and_invalid(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    assert "Flatpak discovery unavailable" in cli(capsys, "apps", "list", status=15)["issues"][0]
    assert cli(capsys, "apps", "inspect", "../unsafe", status=15)["issues"] == ["invalid Cage application ID"]
    assert not list(tmp_path.iterdir())


def test_inaccessible_metadata_and_state(installed, tmp_path, capsys, monkeypatch):
    deploy, apps, *_ = installed
    deployment = deploy()
    apps["user", REF] = Path("/") / COMMIT
    assert cli(capsys, "apps", "list", status=15)["issues"]
    apps["user", REF] = deployment
    state = tmp_path / ".var/app" / APP / "data" / APP
    state.mkdir(parents=True)
    (state / "state.json").symlink_to(tmp_path / "foreign")
    item, = cli(capsys, "apps", "inspect", APP, status=15)["applications"]
    assert item["state"]["status"] == "inconsistent"
    def unreadable(path):
        raise PermissionError(str(path))
    monkeypatch.setattr(Path, "iterdir", unreadable)
    assert cli(capsys, "apps", "list", status=15)["issues"]


def test_only_current_home_alias(monkeypatch):
    from artifact.storage import home_path
    home = Path("/home/user/.var/app")
    monkeypatch.setattr(Path, "is_symlink", lambda p: True)
    for target in ("var/home", "/var/home", "/other"):
        monkeypatch.setattr(Path, "readlink", lambda p: Path(target))
        assert home_path(home) == (home if target == "/other" else Path("/var/home/user/.var/app"))
        assert home_path("/elsewhere/home") == Path("/elsewhere/home")


def test_shared_inspection_separates_deployed_and_committed_revisions(installed, tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace
    from artifact.components import check
    from artifact.revisions import identity
    from runtime.shared_flatpak import first_launch
    from tests.test_shared_policy import APP as app, REF as ref, installed as lifecycle, recipe

    path = installed[0](app + "/x86_64/beta")
    info = path / "files/share/cage/plan.json"
    (path / "metadata").write_text((path / "metadata").read_text().replace(RUNTIME, ref))
    data = tmp_path / ".var/app" / app / "data"
    data.mkdir(parents=True)
    raw, _ = recipe()
    envelope, manifest, plan, _ = first_launch.compile_plan(raw, ref, COMMIT)
    info.write_text(json.dumps(envelope))
    assert check(app, kind="flatpak")["revision"] is None
    first_launch.bind_revision(envelope, plan, dict(appRevision=1, inputsSha256=identity(manifest)[1]))
    info.write_text(json.dumps(envelope))
    before = check(app, kind="flatpak")
    assert before["revision"] == 1 and before["committedRevision"] is before["matchesActiveState"] is None
    assert not before["components"] and not before["updatesAvailable"] and not (data / app).exists()

    with monkeypatch.context() as env:
        root, run = lifecycle.__wrapped__(data, env, SimpleNamespace())
        first = run(COMMIT, COMMIT, revision=1)
        assert check(app, kind="flatpak")["matchesActiveState"]
        run("2"*64, COMMIT, first, revision=2, summary="Revised", status=1)
    raw["desktop"]["summary"] = "Revised"
    envelope, manifest, plan, _ = first_launch.compile_plan(raw, ref, COMMIT)
    first_launch.bind_revision(envelope, plan, dict(appRevision=2, inputsSha256=identity(manifest)[1]))
    info.write_text(json.dumps(envelope))
    installed[1]["user", app + "/x86_64/beta"] = path.rename(path.with_name("2"*64))
    before = (root / "state.json").read_bytes()
    observed, = cli(capsys, "apps", "list")["applications"]
    assert observed["appRevision"] == 2 and observed["state"]["appRevision"] == 1
    report = check(app, kind="flatpak")
    assert report["stateStatus"] == "recovery" and report["matchesActiveState"] is False
    assert report["revision"] == 2 and report["committedRevision"] == 1
    assert report["inputsSha256"] != report["committedInputsSha256"]
    assert (root / "state.json").read_bytes() == before
    envelope["inputsSha256"] = "0"*64
    (path.with_name("2"*64) / "files/share/cage/plan.json").write_text(json.dumps(envelope))
    assert cli(capsys, "apps", "inspect", app, status=15)["issues"]
