"""Offline coverage for the scheduled translator qualification and PR boundary."""
from dataclasses import asdict, replace
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
import yaml

from runtime import direct3d_updates as updates
from tests.probes.direct3d_check import check

ROOT = Path(__file__).resolve().parents[1]
BASE = "b" * 40


def test_failed_release_preserves_prepared_inputs_and_diagnostics(tmp_path):
    # Stop at the Action CLI boundary, after validating the prepared recipe.
    # No compiler, network or desktop session is needed.
    script = ROOT / "tests/smoke-direct3d.sh"
    prepared = tmp_path / "prepared"
    compiler = tmp_path / "x86_64-w64-mingw32-gcc"
    compiler.write_text("#!/bin/sh\nprintf MZ > direct3d.exe\n")
    compiler32 = tmp_path / "i686-w64-mingw32-gcc"
    compiler32.write_text("#!/bin/sh\nprintf MZ32 > direct3d32.exe\n")
    cli = tmp_path / "cage"
    cli.write_text('#!/bin/sh\necho "$HOME" >&2\necho build-diagnostic\nexit 13\n')
    for tool in (cli, compiler, compiler32):
        tool.chmod(0o700)
    env = dict(os.environ, PATH=f"{tmp_path}:{Path(sys.executable).parent}:{os.environ['PATH']}",
               CAGE_TEST_SCRATCH=str(tmp_path), CAGE_TEST_KEEP="0")
    subprocess.run(["bash", script, "--prepare-release", prepared, "1"], env=env, cwd=tmp_path, check=True)
    files = {p.name: p.read_bytes() for p in prepared.iterdir()}
    env["CAGE_REVISION_PLAN"] = str(prepared / "proof.json")
    result = subprocess.run(["bash", script, "--release", prepared, "1", "--target", "flatpak"],
                            env=env, cwd=tmp_path, capture_output=True, text=True)
    assert result.returncode and "r1-build exited 13" in result.stdout
    evidence, = (tmp_path / "dist/qualification").iterdir()
    claim = json.loads((evidence / "qualification.log").read_text().splitlines()[0])
    assert str(Path(claim["root"]) / "work/home") in result.stdout
    assert not Path(claim["root"]).exists()
    assert (evidence / "r1-build.json").read_bytes() == b"build-diagnostic\n"
    assert (evidence / "proof.json").read_bytes() == files["proof.json"]
    assert {p.name: p.read_bytes() for p in prepared.iterdir()} == files


def release(project, version):
    repo, ext = updates.SOURCES[project]
    name = f"{project}-{version}.{ext}"
    url = f"https://github.com/{repo}/releases/download/v{version}/{name}"
    return replace(updates.RELEASES[project], version=version, url=url, sha256="1" * 64,
                   tag_object="2" * 40, revision="3" * 40)


def pair(*projects):
    return {p: asdict(release(p, "999.10") if p in projects else r) for p, r in updates.RELEASES.items()}


def upstream(monkeypatch, candidate):
    asset = dict(name=candidate.url.split("/")[-1], state="uploaded", size=candidate.size,
                 digest="sha256:" + candidate.sha256, browser_download_url=candidate.url)
    row = dict(tag_name="v" + candidate.version, draft=False, prerelease=False, assets=[asset])
    monkeypatch.setattr(updates, "api", lambda endpoint: row)
    ref = f"refs/tags/v{candidate.version}"
    tags = f"{candidate.tag_object}\t{ref}\n{candidate.revision}\t{ref}^{{}}\n"
    monkeypatch.setattr(updates.subprocess, "check_output", lambda *_a, **_kw: tags)
    return row


@pytest.mark.parametrize("name", updates.SOURCES)
def test_release_tags_assets_and_numeric_order(name, monkeypatch):
    assert updates.version_key("3.10") > updates.version_key("3.9.99")
    assert updates.version_key("4.1") == updates.version_key("4.1.0")
    candidate = release(name, "999.10")
    upstream(monkeypatch, candidate)
    assert updates.latest(name) == replace(candidate, files={})


@pytest.mark.parametrize("fault", ["draft", "prerelease", "unstable", "downgrade", "tag", "archive",
                                   "missing", "duplicate", "url", "hash", "size", "status"])
def test_reject_unstable_or_unverifiable_input(monkeypatch, fault):
    current = updates.RELEASES["dxvk"]
    candidate = {"tag": replace(current, tag_object="1" * 40),
                 "archive": replace(current, sha256="2" * 64),
                 "downgrade": release("dxvk", "1.0")}.get(fault, release("dxvk", "999.10"))
    row = upstream(monkeypatch, candidate)
    asset = row["assets"][0]
    if fault in ("draft", "prerelease"):
        row[fault] = True
    if fault == "unstable":
        row["tag_name"] += "-rc1"
    if fault == "duplicate":
        row["assets"].append(asset)
    if fault == "missing":
        row["assets"].clear()
    asset.update({"url": dict(browser_download_url="https://example.org/bad"),
                  "hash": dict(digest=None), "size": dict(size=updates.MAX_ARCHIVE + 1),
                  "status": dict(state="new")}.get(fault, {}))
    with pytest.raises(ValueError):
        updates.latest("dxvk")


@pytest.mark.parametrize("changed", [(), ("dxvk",), ("vkd3d-proton",), tuple(updates.SOURCES)])
def test_discover_only_new_pairs_and_append_pins(monkeypatch, changed):
    expected = pair(*changed)
    monkeypatch.setattr(updates, "latest", lambda p: replace(updates.Release(**expected[p]), files={}))
    inspect = Mock(side_effect=lambda p, _: updates.Release(**expected[p]))
    monkeypatch.setattr(updates, "inspect", inspect)
    monkeypatch.setattr(updates, "already_proposed", lambda _: False)
    assert updates.discover() == (expected if changed else None)
    assert inspect.call_count == len(changed)
    before = json.loads(updates.CATALOG.read_text())
    after = updates.catalog_for(expected, recheck=True)
    for name, rows in before.items():
        assert after[name] == rows + ([expected[name]] if name in changed else [])
    monkeypatch.setattr(updates, "already_proposed", lambda _: True)
    assert updates.discover() is None
    assert updates.discover(rehearsal=True) == expected


def test_cannot_stage_tampered_digest_or_replace_a_pin(monkeypatch):
    candidate = pair("dxvk")
    monkeypatch.setenv("DIRECT3D_ID", updates.identity(candidate))
    candidate["dxvk"]["sha256"] = "0" * 64
    monkeypatch.setenv("DIRECT3D_PAIR", json.dumps(candidate))
    monkeypatch.setattr("sys.argv", ["updates", "stage"])
    with pytest.raises(ValueError, match="identity"):
        updates.main()
    candidate["dxvk"]["version"] = updates.RELEASES["dxvk"].version
    with pytest.raises(ValueError, match="invalid"):
        updates.catalog_for(candidate)
    candidate = pair("dxvk")
    candidate["dxvk"]["files"]["unexpected.dll"] = "0" * 64
    with pytest.raises(ValueError, match="invalid"):
        updates.catalog_for(candidate)


@pytest.mark.parametrize("fault", ["", "duplicate", "retry", "diverged", "race", "base", "moved", "fork", "dispatch", "ref"])
def test_only_qualified_data_reaches_a_new_update_pr(monkeypatch, fault):
    candidate = pair("dxvk")
    branch = updates.branch_for(candidate)
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/fork" if fault == "fork" else updates.REPOSITORY)
    monkeypatch.setenv("GITHUB_REF", "refs/heads/topic" if fault == "ref" else "refs/heads/main")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_dispatch" if fault == "dispatch" else "schedule")
    monkeypatch.setenv("GITHUB_SHA", BASE)
    monkeypatch.setenv("GITHUB_RUN_ID", "123")
    monkeypatch.setattr(updates, "latest", lambda p: replace(updates.Release(**candidate[p]), files={}))
    if fault == "moved":
        monkeypatch.setattr(updates, "latest", lambda p: release(p, "999.11"))
    posts = []

    def github(endpoint, **data):
        prefix = "repos/Pelagians/Cage/"
        assert endpoint.startswith(prefix)
        path = endpoint.removeprefix(prefix)
        if data:
            posts.append((path, data))
            return {"sha": "new-" + path, "html_url": "https://example.org/pr"}
        return {
            f"pulls?state=all&head=Pelagians:{branch}&base=main": [1] if fault == "duplicate" else [],
            "git/ref/heads/main": {"object": {"sha": "stale" if fault == "base" else BASE}},
            "git/ref/heads/" + branch: {"object": {"sha": "other" if fault == "race" else
                                                  "prior" if fault == "retry" else "new-git/commits"}},
            "git/commits/" + BASE: {"tree": {"sha": "base-tree"}},
            "git/matching-refs/heads/" + branch: [dict(ref="refs/heads/" + branch, object=dict(sha="prior"))]
            if fault in ("retry", "diverged") else [],
            "git/commits/prior": dict(sha="prior", tree=dict(sha="other" if fault == "diverged" else "new-git/trees"),
                                      parents=[dict(sha=BASE)]),
        }[path]

    monkeypatch.setattr(updates, "api", github)
    if fault == "race":
        with pytest.raises(ValueError, match="branch changed"):
            updates.propose(candidate)
        assert not any(path == "pulls" for path, _ in posts)
        return
    if fault in ("diverged", "base", "moved", "fork", "dispatch", "ref"):
        with pytest.raises(ValueError):
            updates.propose(candidate)
        assert all(path == "git/trees" for path, _ in posts)
        return
    updates.propose(candidate)
    if fault == "duplicate":
        assert not posts
        return
    assert [path for path, _ in posts] == (["git/trees", "pulls"] if fault == "retry" else
                                           ["git/trees", "git/commits", "git/refs", "pulls"])
    tree = posts[0][1]
    assert tree["base_tree"] == "base-tree"
    entry, = tree["tree"]
    assert entry["path"] == "core/modules/direct3d.json"
    assert json.loads(entry["content"]) == updates.catalog_for(candidate)
    if fault != "retry":
        assert posts[1][1]["parents"] == [BASE]
        assert posts[2][1]["ref"] == "refs/heads/" + branch
    pr = posts[-1][1]
    assert pr["base"] == "main" and pr["head"] == branch
    assert "/actions/runs/123" in pr["body"]


def test_writer_requires_success_of_every_carrier():
    def workflow(name):
        return yaml.safe_load((ROOT / f".github/workflows/{name}.yml").read_text())

    jobs = workflow("direct3d")["jobs"]
    assert all("write" not in job.get("permissions", {}).values() for job in jobs.values())
    matrix = jobs["qualify"]["strategy"]["matrix"]
    assert matrix == {"runner": ["ubuntu-24.04", "ubuntu-24.04-arm"], "target": ["oci", "flatpak", "appimage"]}
    assert "continue-on-error" not in jobs["qualify"]
    assert jobs["confirm"]["needs"] == ["discover", "qualify"]
    assert "needs.qualify.result == 'success'" in jobs["confirm"]["if"]
    writer = workflow("containers")["jobs"]["propose-direct3d"]
    assert writer["needs"] == "direct3d"
    for guard in ("github.event_name == 'schedule'", "needs.direct3d.result == 'success'",
                  "needs.direct3d.outputs.qualified != ''"):
        assert guard in writer["if"]
    assert all("download-artifact" not in step.get("uses", "") for step in writer["steps"])


def test_smoke_verifies_exact_versions_paths_adapter_and_results():
    d = updates.RELEASES["dxvk"].version
    v = ".".join(map(str, updates.version_key(updates.RELEASES["vkd3d-proton"].version)))
    markers = [*(f"info:  Game: {exe}.exe\ninfo:  DXVK: {d}\ninfo:  Creating device:\n"
                 "info:  llvmpipe (LLVM):\ninfo:    Driver   : llvmpipe 26"
                 for exe in ["direct3d", "direct3d32"]), f"vkd3d-proton - applicationVersion: {v}.", "DXGI adapter: llvmpipe (LLVM)",
               "D3D9 PE32 adapter: llvmpipe", "D3D9 PE64 adapter: llvmpipe", "PE32 child exit 0",
               *(rf"D3D9 PE{width} blue pixel + present OK C:\windows\{folder}\d3d9.dll "
                 + updates.RELEASES["dxvk"].files[f"x{width}/d3d9.dll"]
                 for width, folder in [(32, "syswow64"), (64, "system32")]),
               "D3D11 red pixel + present OK", "D3D12 green pixel + present OK",
               *(rf"C:\windows\system32\{x}.dll" for x in ("dxgi", "d3d11", "d3d12", "d3d12core"))]
    log = "\n".join(markers)
    check(log)
    files = updates.RELEASES["dxvk"].files
    for wrong in [files["x64/d3d9.dll"], "WineD3D"]:
        with pytest.raises(ValueError):
            check(log.replace(files["x32/d3d9.dll"], wrong))
    for marker in markers:
        with pytest.raises(ValueError):
            check(log.replace(marker, ""))
    with pytest.raises(ValueError):
        check(log.replace(f"DXVK: {d}", f"DXVK: {d}1"))
