import hashlib
import json
from pathlib import Path
import struct
import subprocess
from unittest.mock import patch

import pytest

from builder.dependency_lock import compile_lock, observed_dependencies, read_document, read_lock, staged_inputs
from builder.bottles_import import import_bottles
from builder.executor import execute_inside_container
from core.manifest import Manifest, ManifestError
from core.modules import CheckModule


IMAGE = 'ghcr.io/pelagians/cage-wine@sha256:' + 'a' * 64
CONFIG = 'b' * 64
CATALOG_HASH = 'c' * 64


def definition(name):
    return {'operations': [{'type': 'files', 'mappings': [{'content': name, 'target': f'C:/{name}.txt'}]}],
            'verify': [{'type': 'check', 'file': {'path': f'C:/{name}.txt',
                                                 'sha256': hashlib.sha256(name.encode()).hexdigest()}}]}


def recipe(*refs, arch='win64'):
    modules = [{'type': 'dependency', 'ref': ref} if isinstance(ref, str) else ref for ref in refs]
    return {'schemaVersion': 'cage.app/v0', 'name': 'deps-test', 'version': '1', 'modules': modules,
            'runtime': {'provider': 'wine', 'version': '11.0', 'image': IMAGE},
            'compatibility': {'arch': arch}, 'build': {'network': 'none'}}


def catalog(**rows):
    return {'schemaVersion': 'cage.dependency-catalog/v1', 'dependencies': rows}


def test_prerequisites_and_servicing_remain_at_their_recipe_positions(tmp_path):
    old, new, support = 'framework@1/x86', 'framework@2/x86', 'support@1/neutral'
    entries = catalog(**{old: {**definition('early'), 'requires': [support]},
                         new: {**definition('upgrade'), 'requires': [support], 'replaces': [old]},
                         support: definition('support')})
    app = definition('app')['operations'][0]
    checks = patch.object(CheckModule, 'build', autospec=True, side_effect=CheckModule.build)
    with checks as build:
        result = compile_lock(recipe(old, app, new), entries, CATALOG_HASH, CONFIG, tmp_path)
        expected = sum(op['type'] == 'check' for op in result['manifest']['modules'])
        assert build.call_count == expected
    assert [row['dependency'] for row in result['dependencyEvents']] == [support, old, new]
    assert result['manifest']['modules'][5]['mappings'][0]['content'] == 'app'
    assert result['dependencyEvents'][-1]['replaces'] == old
    path = tmp_path/'locked.json'
    path.write_text(json.dumps(result))
    with checks as build:
        manifest, config, inputs, events = read_lock(path, hashlib.sha256(path.read_bytes()).hexdigest(), tmp_path, None)
        assert build.call_count == expected
    assert config == CONFIG and not inputs
    assert events == result['dependencyEvents']
    assert len(manifest.modules) == 9
    for key in ('operationsSha256', 'history'):
        path.write_text(json.dumps({**result, key: None}))
        with pytest.raises(ManifestError, match='operation contract changed'):
            read_lock(path, hashlib.sha256(path.read_bytes()).hexdigest(), tmp_path, None)


@pytest.mark.parametrize('reason', ['cycle', 'conflicting', 'unresolved', 'AMD64', 'unsupported'])
def test_bad_graph_or_operations_are_refused(tmp_path, reason):
    a, b = 'a@1/x86', 'b@1/amd64'
    entries = {a: definition('one'), b: definition('two')}
    raw = recipe(a, b)
    if reason == 'cycle':
        entries[a]['requires'] = [b]
        entries[b]['requires'] = [a]
    elif reason == 'conflicting':
        entries[a]['conflicts'] = [b]
    elif reason == 'unresolved':
        entries[a]['requires'] = ['missing@0/x86']
    elif reason == 'AMD64':
        raw = recipe(a, b, arch='win32')
    else:
        entries[a]['operations'] = [{'type': 'script', 'run': 'exit 1'}]
    with pytest.raises(ManifestError, match=reason):
        compile_lock(raw, catalog(**entries), CATALOG_HASH, CONFIG, tmp_path)


def test_each_source_is_hashed_once_per_lock_pass(tmp_path):
    from core import sources

    source = tmp_path / 'input.txt'
    source.write_bytes(b'input')
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    ref = 'local@1/neutral'
    entry = definition('input')
    entry['sources'] = [dict(id='fixture', type='files', path=source.name, sha256=digest, policy='synthetic-fixture')]
    mapping = entry['operations'][0]['mappings'][0]
    del mapping['content']
    mapping.update(source=source.name, sha256=digest)
    with patch.object(sources, 'sha256_file', wraps=sources.sha256_file) as hashed:
        lock = compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
        hashed.assert_called_once_with(source)
        path = tmp_path / 'lock.json'
        path.write_text(json.dumps(lock))
        hashed.reset_mock()
        read_lock(path, hashlib.sha256(path.read_bytes()).hexdigest(), tmp_path, None)
        hashed.assert_called_once_with(source)

    def changed_after_first_read(path):
        observed = hashlib.sha256(path.read_bytes()).hexdigest()
        path.write_bytes(b'changed')
        return observed

    with (patch.object(sources, 'sha256_file', changed_after_first_read),
          pytest.raises(ManifestError, match='sha256 mismatch')):
        compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
    source.write_bytes(b'input')
    mapping['sha256'] = '0' * 64
    with pytest.raises(ManifestError, match='sha256 mismatch'):
        compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)


def test_exact_inputs_and_authorized_staging(tmp_path):
    exe = tmp_path/'fixture.exe'
    data = bytearray(96)
    data[:2] = b'MZ'
    struct.pack_into('<I4x', data, 60, 64)
    data[64:68] = b'PE\0\0'
    struct.pack_into('<H', data, 68, 0x14C)
    exe.write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    entry = definition('ok')
    entry['operations'] = [{'type': 'install', 'source': exe.name, 'sha256': digest, 'settleWine': True,
                            'timeout': 30, 'environment': {'WINEDLLOVERRIDES': 'probe=n'}}]
    entry['sources'] = [{'id': 'fixture', 'type': 'installer', 'path': exe.name, 'sha256': digest,
                         'policy': 'bring-your-own-installer'}]
    ref = 'local@1/x86'
    value = compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
    lock = tmp_path/'lock.json'
    lock.write_text(json.dumps(value))
    key = hashlib.sha256(lock.read_bytes()).hexdigest()
    with pytest.raises(ManifestError, match='authorization'):
        read_lock(lock, key, tmp_path, None)
    grant = tmp_path/'use.json'
    grant.write_text(json.dumps({'schemaVersion': 'cage.dependency-use-authorization/v1', 'lockSha256': key,
                                 'operation': 'install-and-run-on-linux-wine', 'reviewReference': 'test only'}))
    _, _, inputs, _ = read_lock(lock, key, tmp_path, grant)
    with staged_inputs(tmp_path, inputs) as workspace:
        assert [p.name for p in workspace.iterdir()] == [exe.name]
        assert (workspace/exe.name).read_bytes() == data

    def change_during_probe(path):
        path.write_bytes(b'changed')
        return 'x86'

    with (patch('builder.dependency_lock._file_machine', change_during_probe),
          pytest.raises(ManifestError, match='verification failed')):
        compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
    with pytest.raises(ManifestError, match='verification failed'):
        read_lock(lock, key, tmp_path, grant)
    with pytest.raises(ManifestError, match='changed while staging'):
        with staged_inputs(tmp_path, inputs):
            pytest.fail('modified bytes reached the build workspace')
    with pytest.raises(ManifestError, match='document SHA-256 mismatch'):
        read_document(lock, expected='d'*64)


def test_workspace_hash_is_not_post_install_evidence(tmp_path):
    ref = 'local@1/neutral'
    entry = definition('ok')
    entry['verify'][0]['file']['path'] = 'original-install-input.exe'
    with pytest.raises(ManifestError, match='prefix file'):
        compile_lock(recipe(ref), catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)


@pytest.mark.parametrize("damage", ["none", "completed", "receipt-only", "missing", "duplicate", "wrong-type", "skipped", "failed",
                                    "reordered", "missing-service", "restart", "code-bool", "requested-int", "completed-str"])
def test_dependency_evidence_matches_locked_plan(tmp_path, damage, monkeypatch):
    from builder.pipeline import build_plan

    ref = 'local@1/neutral'
    lock = compile_lock(recipe(ref), catalog(**{ref: definition('ok')}), CATALOG_HASH, CONFIG, tmp_path)
    path = tmp_path / 'lock.json'
    path.write_text(json.dumps(lock))
    manifest, *_ = read_lock(path, hashlib.sha256(path.read_bytes()).hexdigest(), tmp_path, None)
    steps = [dict(id=p['id'], moduleIndex=p.get('moduleIndex'), moduleType=p.get('moduleType'),
                  attempted=True, success=True) for p in build_plan(manifest)]
    i = next(i for i, step in enumerate(steps) if step['moduleIndex'])
    if damage in {"completed", "receipt-only", "missing-service", "restart", "code-bool", "requested-int", "completed-str"}:
        plan = build_plan(manifest)
        restart = 'receipt-only' if damage == 'receipt-only' else 'wine-reboot'
        plan[i].update(moduleType='windows-service', metadata={'restart': restart})
        monkeypatch.setattr('builder.dependency_lock.build_plan', lambda _: plan)
        steps[i]['moduleType'] = "windows-service"
        if damage != "missing-service":
            steps[i]['windowsService'] = dict(expectedState=True, windowsVersionRestored=True,
                                              windowsCode=3010, restartRequested=True,
                                              restartCompleted=damage not in ("restart", "receipt-only"))
            if damage == "code-bool":
                steps[i]['windowsService'].update(windowsCode=False, restartRequested=False)
            if damage == "requested-int":
                steps[i]['windowsService'].update(restartRequested=1)
            if damage == "completed-str":
                steps[i]['windowsService'].update(restartCompleted="no")
    elif damage == "missing":
        del steps[i]
    elif damage == "duplicate":
        steps.insert(i, steps[i])
    elif damage == "reordered":
        steps[i:i+2] = reversed(steps[i:i+2])
    elif damage == "wrong-type":
        steps[i]['moduleIndex'] = True
    elif damage == "failed":
        steps[i]['success'] = False
    elif damage == "skipped":
        steps[i]['attempted'] = False
    (tmp_path / 'metadata').mkdir()
    (tmp_path / 'metadata/step-evidence.json').write_text(json.dumps({'steps': steps}))
    args = tmp_path, lock['dependencyEvents'], CATALOG_HASH, manifest
    if damage in {"none", "completed", "receipt-only"}:
        assert observed_dependencies(*args)['dependencies'][0]['operationIds'] == [
            'module-1-step-1', 'module-2-step-1']
    else:
        with pytest.raises(ManifestError, match="complete observed operations"):
            observed_dependencies(*args)


def test_bottles_import_refuses_unknown_actions_even_with_valid_review(tmp_path):
    manifest = tmp_path / 'local.json'
    manifest.write_text(json.dumps({'Steps': [{'action': 'set_windows', 'version': 'win7'}]}))
    review = tmp_path / 'review.json'
    review.write_text(json.dumps({'schemaVersion': 'cage.bottles-import-review/v1',
                                  'manifestSha256': hashlib.sha256(manifest.read_bytes()).hexdigest(),
                                  'ref': 'fixture@1/x86', 'installerBindings': {},
                                  'verify': definition('fixture')['verify']}))
    with pytest.raises(ManifestError, match='unsupported Bottles action'):
        import_bottles(manifest, review, hashlib.sha256(review.read_bytes()).hexdigest())


def test_missing_or_wrong_local_runner_cannot_start_locked_build(tmp_path, monkeypatch):
    manifest = Manifest.from_dict(recipe())
    for stdout, returncode, message in (
        ('', 1, 'cannot inspect'),
        (json.dumps([{'Digest': IMAGE.split('@')[1], 'Id': 'wrong', 'Os': 'linux',
                      'Architecture': 'amd64'}]), 0, 'differs'),
    ):
        def inspect(args, **kwargs):
            assert args == ['podman', 'image', 'inspect', IMAGE]
            result = subprocess.CompletedProcess(args, returncode, stdout)
            result.check_returncode()
            return result

        monkeypatch.setattr(subprocess, 'run', inspect)
        with pytest.raises(ManifestError, match=message):
            execute_inside_container(manifest, tmp_path, engine='podman', image_ref=IMAGE,
                                     locked_image_config=CONFIG)


def test_standalone_powershell_uses_verified_win64_lock(tmp_path, monkeypatch):
    from zipfile import ZipFile

    from builder.powershell import prepare
    from foundations import synchro

    def pe(machine):
        return b"MZ".ljust(60, b"\0") + struct.pack("<I4sH", 64, b"PE\0\0", machine) + bytes(18)

    def pin(file):
        return hashlib.sha256(file.read_bytes()).hexdigest()

    inputs = tmp_path / "originals"
    inputs.mkdir()
    for key, (system, machine, _) in synchro.WRAPPERS.items():
        file = inputs / synchro.dependencies()[key]["filename"]
        file.write_bytes(pe(machine))
        monkeypatch.setitem(synchro.WRAPPERS, key, (system, machine, pin(file)))
    archive = inputs / synchro.POWERSHELL["filename"]
    with ZipFile(archive, "w") as package:
        package.writestr("pwsh.exe", pe(0x8664))
    monkeypatch.setitem(synchro.POWERSHELL, "sha256", pin(archive))
    monkeypatch.setattr(synchro, "PWSH_SHA256", hashlib.sha256(pe(0x8664)).hexdigest())
    data = prepare(tmp_path, inputs, offline=True)
    ref, = data["dependencies"]
    workspace = tmp_path / "dependencies"
    lock = compile_lock(recipe(ref), data, CATALOG_HASH, CONFIG, workspace)
    assert len(lock["inputs"]) == 3
    assert [m["type"] for m in lock["manifest"]["modules"]] == ["extract", "files", "registry"] + ["check"] * 3
    with pytest.raises(ManifestError, match="win32"):
        compile_lock(recipe(ref, arch="win32"), data, CATALOG_HASH, CONFIG, workspace)
    desktop = recipe(ref)
    desktop.update(runtime=dict(provider="wine", version="11.0", network="none", wineGraphics="xwayland"),
                   desktop=dict(id="org.example.Probe", name="Probe", summary="Test PowerShell",
                                license="MIT", homepage="https://example.org/", documentsDirectory="Probe"),
                   launch=dict(entrypoint="C:/Program Files/PowerShell/7/pwsh.exe"))
    with pytest.raises(ManifestError, match="cleared"):
        compile_lock(desktop, data, CATALOG_HASH, None, workspace, target="flatpak")
    for source in data["dependencies"][ref]["sources"]:
        source["policy"] = "synthetic-fixture"
    for target in ("flatpak", "appimage"):
        lock = compile_lock(desktop, data, CATALOG_HASH, None, workspace, target=target)
        assert lock["desktopConstruction"]["format"] == target
    (workspace / "powershell32.exe").write_bytes(pe(0x8664))
    with pytest.raises(ManifestError, match="verification failed"):
        compile_lock(recipe(ref), data, CATALOG_HASH, CONFIG, workspace)


def test_catalog_and_standalone_services_each_get_one_architecture_check(tmp_path):
    pin = hashlib.sha256(b"fixture").hexdigest()
    names = ("catalog.exe", "direct.exe", "payload.msi")
    for name in names:
        (tmp_path / name).write_bytes(b"fixture")
    product = "{11000000-0000-0000-0000-000000000000}"
    service = dict(type="windows-service", architecture="x86", sha256=pin, productCode=product)
    ref = "fixture@1/x86"
    entry = definition("fixture")
    entry["operations"] = [dict(service, source="catalog.exe", action="msi-install",
                                payload="payload.msi", payloadSha256=pin)]
    raw = recipe(ref, dict(service, source="direct.exe", action="msi-remove"))
    raw["sources"] = [dict(id=name, path=name, type="installer", policy="synthetic-fixture", sha256=pin)
                      for name in names]
    responses = {"suminfo": "Template: Intel;1033\n", "export": f"ProductCode\t{product}\n"}
    with (patch("builder.dependency_lock._file_machine", return_value="x86") as machine,
          patch("shutil.which", return_value="/usr/bin/msiinfo"),
          patch("subprocess.check_output", side_effect=lambda cmd, **kw: responses[cmd[1]]) as msi):
        compile_lock(raw, catalog(**{ref: entry}), CATALOG_HASH, CONFIG, tmp_path)
    assert [call.args[0].name for call in machine.call_args_list] == ["catalog.exe", "direct.exe"]
    assert [call.args[0][1] for call in msi.call_args_list] == ["suminfo", "export"]


def test_servicing_sources_match_integrity_and_path_audit(tmp_path):
    from core.sources import audit_manifest_sources, verify_manifest_sources

    pin = hashlib.sha256(b"fixture").hexdigest()
    for name in ("helper.exe", "setup.exe"):
        (tmp_path / name).write_bytes(b"fixture")
    service = dict(type="windows-service", architecture="x86", source="helper.exe", sha256=pin, payloadSha256=pin)
    for action, payload, expected in (("exe", "setup.exe", ["setup.exe", "helper.exe"]),
                                      ("com-register", "C:/installed.dll", ["helper.exe"])):
        manifest = Manifest.from_dict(recipe(dict(service, action=action, payload=payload)))
        for inspect in (verify_manifest_sources, audit_manifest_sources):
            result = inspect(manifest, workspace=tmp_path)
            assert result["valid"] and [item["source"] for item in result["items"]] == expected
