"""Disposable amd64 qualification. No listening service or credentials on the host."""
import argparse
import json
import runpy
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import monotonic

from builder.dependency_lock import AUTHORIZATION, compile_lock
from builder.powershell import prepare
from core.media import extract_archive
from core.modules.registry import compile_reg
from foundations import identity, producer, synchro
from foundations.runner_contracts import promoted_definitions

import os
import re
import time
from types import SimpleNamespace
from core.sources import sha256_file
from runtime import desktop_launch, container_state
from runtime.desktop_launch import state_info, plan_identity
from runtime.launcher import build_run_plan
from artifact import managed_launch, capability_runtime
ROOT = Path(os.environ["GITHUB_WORKSPACE"])
CAGE = [sys.executable, "-I", "-m", "cage"]
LIFECYCLE = Path(desktop_launch.__file__).resolve().parent


def recipe(root, target):
    from runtime.catalog import CANDIDATE_CHANNELS
    fixtures = runpy.run_path(str(ROOT/"scripts/qualify-ordinary-mono.py"))
    raw, = [r for name,r,_ in fixtures["fixture_paths"](ROOT,target["image"]) if name=="notepadplusplus"]
    raw['runtime'].update(version=target['version'],channel=CANDIDATE_CHANNELS[target['family']],wineGraphics='wayland')
    raw['build']['network']='none'
    raw['version']=fixtures['NOTEPAD']['version']
    raw['launch'].update(args=['-multiInst','-nosession','-noPlugin'],env={'WINEDEBUG':'+pid,+loaddll'})
    raw['desktop']=dict(id='org.example.Cage.MonoEditor',name='Cage Mono Editor',summary='Disposable editor test',
                        license='GPL-3.0-only',homepage='https://github.com/Pelagians/Cage',
                        categories=['Utility'],documentsDirectory='CageEditorTest',
                        updates=dict(profile='notepadplusplus/v1',settings=['drive_c/users/*/AppData/Roaming/Notepad++'],
                                     documents=['drive_c/users/*/Documents']))
    path=root/'editor.json'
    path.write_text(json.dumps(raw))
    return path


def preflight(root, definition):
    target=definition["target"]
    producer.ensure_runner_image(target, offline=True)
    stage=root/'preflight'
    stage.mkdir(mode=0o700)
    common,obs=producer.runner_preflight(stage,definition)
    print('Runner',obs['wineVersion'],obs['loaderMode'],definition['runnerFilesSha256'])
    code="""import runpy, json, shutil, subprocess, os
from pathlib import Path
root=Path(shutil.which("wine")).resolve().parent.parent
print("Image DISPLAY",os.getenv("DISPLAY"))
print("Registry libraries",subprocess.run(["find","/usr","/opt","-name","libxkbregistry.so*"],text=True,capture_output=True).stdout.splitlines())
print("Wine graphics files",sorted(str(p.relative_to(root)) for p in root.glob("lib*/wine/*/winewayland.*")))
print("Wayland inspection",json.dumps(runpy.run_path('/opt/cage-lifecycle/desktop_launch.py')['verify_wayland_driver']('wine')))
libraries=list(root.glob('lib*/wine/*-unix/winewayland.so'))
assert {lib.parent.name for lib in libraries}=={'i386-unix','x86_64-unix'}
import hashlib
expected={'x86_64-unix': '4120a9bb50269305eed0f17e5681565fe442ad1e1c94e3b39e56f70f3f1f3be7', 'i386-unix': 'f853c4021ae01a54fad2604abae83c5bca7a190860fdc4d26b8c938ed8a2e201'}
for library in libraries:
    assert hashlib.sha256(library.read_bytes()).hexdigest()==expected[library.parent.name]
    deps=subprocess.run(['ldd',str(library)],text=True,capture_output=True,
                        env=dict(os.environ,LD_LIBRARY_PATH=str(library.parent)))
    print('Driver resolved',library,[s.strip() for s in deps.stdout.splitlines() if 'libxkbregistry' in s])
    assert deps.returncode==0 and 'not found' not in deps.stdout and 'libxkbregistry.so.0 =>' in deps.stdout
"""
    subprocess.run(['podman','--remote=false','run',*common,'--volume',f'{LIFECYCLE}:/opt/cage-lifecycle:ro',
                    '--entrypoint','/usr/bin/python3',target['image'],'-I','-u','-c',code],check=True,timeout=60)


def run(*args, env=None, timeout=90):
    return subprocess.check_output(args, text=True, env=env, timeout=timeout).strip()


def write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def window(pattern):
    handles = run("xdotool", "search", "--onlyvisible", "--name", pattern).splitlines()
    if len(handles) != 1:
        raise RuntimeError(f"expected one window matching {pattern}, found {handles}")
    return handles[0]


def application_modules(trace):
    modules = {}
    for pid, name in re.findall(
        r'(?im)^([0-9a-f]+):[0-9a-f]+:trace:loaddll:build_module Loaded L"[^"\r\n]*\\([^"\\\r\n]+)"',
        trace,
    ):
        modules.setdefault(pid, set()).add(name.lower())
    applications = [loaded for loaded in modules.values() if "notepad++.exe" in loaded]
    assert len(applications) == 1, "expected exactly one Notepad++ Wine process in the loader trace"
    return applications[0]


def session(gui, command, label, document, evidence, env, *, compositor=None, compositor_window=None):
    wayland = compositor is not None
    offset = compositor.stat().st_size if wayland else 0
    expected = document.read_text() + label.replace("-", " ") + "\n"
    log = evidence / (label + ".log")
    with log.open("wb") as output:
        process = subprocess.Popen([*command, str(document)], env=env, stdout=output, stderr=subprocess.STDOUT)
        try:
            def rendered():
                if process.poll() is not None:
                    raise RuntimeError(f"{label}: application stopped before rendering ({process.returncode})")
                if not wayland:
                    return window(re.escape(document.name) + r".*Notepad\+\+")
                with compositor.open("rb") as source:
                    source.seek(offset)
                    observations = source.read().decode(errors="replace")
                if (re.search(r'\.set_title\("[^"]*' + re.escape(document.name) + r'[^"]*Notepad\+\+', observations)
                        and re.search(r"wl_surface[@#]\d+\.attach\(wl_buffer", observations)):
                    (evidence / (label + "-compositor.log")).write_text(observations)
                    return compositor_window
                return None

            handle = gui.wait_for(rendered, label + " application window", seconds=180)
            time.sleep(1)
            gui.focus_editor(handle)
            run("xdotool", "key", "--clearmodifiers", "ctrl+End")
            run("xdotool", "type", "--clearmodifiers", "--delay", "90", label.replace("-", " "))
            run("xdotool", "key", "--clearmodifiers", "Return", "ctrl+s")
            gui.wait_for(lambda: document.read_text() == expected, label + " exact saved text", seconds=25)
            # Invoke Notepad++ File > Exit. An outer window manager would
            # interpret Alt+F4 as closing the entire nested compositor.
            run("xdotool", "key", "--clearmodifiers", "--delay", "200", "alt+f", "End", "Return")
            assert process.wait(timeout=90) == 0, f"{label}: nonzero shutdown"
        finally:
            if process.poll() is None:
                # Clean up only this disposable launched process.
                process.terminate()
                process.wait(timeout=10)
    modules = application_modules(log.read_text(errors="replace"))
    loaded = modules & {"winewayland.drv", "winex11.drv"}
    assert loaded == ({"winewayland.drv"} if wayland else {"winex11.drv"}), (label, loaded)
    assert "libarm64ecfex.dll" not in modules, label
    return {"backend": "wayland" if wayland else "x11", "loadedDrivers": sorted(loaded),
            "savedSha256": sha256_file(document), "exitCode": 0}


def mono(root, plan, *, target, format):
    """Use public originals only. No private worker, prefix transfer or export."""
    from foundations.mono import prepare_inputs, producer as managed, source_xdt

    definition = managed.plan(plan)
    preflight(root,definition)
    lock = json.loads(source_xdt.RECIPE.read_bytes())
    public = {key: row for key, row in definition["dependencies"].items() if "acquisition" not in row}
    archives = [lock["sources"]["nuget"], *lock["submodules"].values(),
                dict(file="xdt.tar.gz", origin="https://github.com/dotnet/xdt",
                     revision=lock["xdtSourceRevision"], sha256=lock["xdtSourceArchiveSha256"])]
    for row in archives:
        origin = row["origin"].replace("github.com/", "codeload.github.com/")
        public[row["file"]] = dict(filename=row["file"], sha256=row["sha256"],
                                   origin=f"{origin}/tar.gz/{row['revision']}")
    for name, pin in lock["packages"].items():
        if name.startswith("cage.source.xdt."):
            continue
        package, *parts = name.removesuffix(".nupkg").rsplit(".", 3)
        public[name] = dict(filename=name, sha256=pin,
                            origin=f"https://api.nuget.org/v3-flatcontainer/{package}/{'.'.join(parts)}/{name}")
    producer.acquire(root, {"dependencies": public}, None, offline=False)
    vendor = root / "dependencies"
    prepare_inputs.prepare(vendor, root, None)
    source_xdt.ensure_sdk(lock["sdk"], offline=False)
    build = runpy.run_path(str(Path(__file__).with_name("build-source-xdt.py")))["build"]
    build(vendor / "xdt.tar.gz", vendor, root / "xdt")
    package, = (root / "xdt").glob("*.nupkg")
    package.rename(vendor / package.name)

    cache=root/'cache'
    cache.mkdir(mode=0o700)
    target=definition['target']
    path=recipe(root,target)
    actual=definition['constructionSha256']
    from foundations import service, cache as fc
    from core.manifest import load_manifest
    pinned,metrics=service.bind(load_manifest(path),definition,root=cache,authorization=None,inputs=vendor,offline=True,timeout=900)
    assert metrics['status']=='constructed' and metrics['downloadedBytes']==0
    profile=pinned.modules[0].install['runtimeArtifact']
    assert profile['runnerTarget']==target and profile['constructionSha256']==actual
    construction={k:v for k,v in definition.items() if k not in ('constructionSha256','requiredProofs','dependencies')}
    fc.read_verified(cache/actual, construction=construction, expected_profile=profile)
    checks=json.loads((cache/actual/fc.EVIDENCE).read_text())['checks']
    assert checks==dict.fromkeys(definition['requiredProofs'],True)
    print('Offline foundation',actual,metrics['downloadedBytes'],checks,profile['manifestSha256'])
    raw=json.loads(path.read_text())
    raw['runtime'].pop('foundation')
    raw['modules'][0]['install']['runtimeArtifact']=profile
    path.write_text(json.dumps(raw))
    assert load_manifest(path).to_dict()==pinned.to_dict()
    print('Recipe',sha256_file(path),target['candidateId'],target['sourceRevision'])
    args=[*CAGE,'build',str(path),'--output',str(root/'bundles'),'--engine','podman','--foundation-offline',
          '--foundation-cache-dir',str(cache),'--verified-chocolatey-inputs',
          '--timeout','900']
    with (root/'construction.log').open('w') as log:
        proc=subprocess.run(args,stdout=subprocess.PIPE,stderr=log,timeout=1800)
    if proc.returncode:
        print('Build failure',proc.stdout.decode(errors='replace')[-700:],
              (root/'construction.log').read_text(errors='replace')[-2900:])
        for f in (root/'bundles').glob('*/logs/*.log'):
            print(f.name,f.read_text(errors='replace')[-850:])
        raise RuntimeError('verified editor construction failed')
    bundle=Path(json.loads(proc.stdout)['bundle'])
    verified=json.loads(run(*CAGE,'bundle','verify',str(bundle)))
    assert verified['valid'] and verified['runnable']
    receipts=bundle/'metadata'
    foundation=json.loads((receipts/'foundation-manifest.json').read_bytes())
    assert foundation['constructionSha256']==actual
    packages=json.loads((receipts/'chocolatey-package-evidence.json').read_bytes())
    assert packages['status']=='passed' and len(packages['requested'])==2
    assert all(r['verifiedBeforeExecution'] for r in packages['requested'])
    for name in ('chocolatey-diagnostic','chocolatey-feature-policy','chocolatey-smoke'):
        assert json.loads((receipts/(name+'.json')).read_bytes())['status']=='passed'
    plan=container_state.managed_plan(bundle)
    assert plan['target']['image']==target['image']
    assert plan['state']['managerVersion']==1
    editor=bundle/'prefix/drive_c/Program Files/Notepad++/notepad++.exe'
    assert sha256_file(editor)=='a0b788cfb1afdfcefed09fc8cb1b36d3b4298e1c5fe551394edbc687b49fa9fb'
    print('Verified editor',sha256_file(editor),actual,plan['seedDigest'],sha256_file(receipts/'chocolatey-package-evidence.json'))
    (root/'session.json').write_text(json.dumps([str(bundle),target]))
    for name in ['docs','work','work/home','state']:
        (root/name).mkdir(mode=0o700)
    state=root/'state'/plan['desktop']['id']
    assert not state.exists()
    docs=root/'docs'
    format=target['family']
    document=docs/'proof.txt'
    document.write_text('original document\n')
    gui=SimpleNamespace(**runpy.run_path(str(ROOT/'scripts/test-flatpak.py')))
    socket=root/'socket'
    socket.mkdir(mode=0o700)
    env=dict(os.environ,XDG_RUNTIME_DIR=str(socket),WAYLAND_DISPLAY='wayland-0')
    wayland={k:v for k,v in env.items() if k not in ('DISPLAY','XAUTHORITY','WAYLAND_SOCKET')}
    compositor=root/'weston.log'
    with compositor.open("wb") as log:
        weston=subprocess.Popen(['weston','--no-config','--backend=x11-backend.so','--use-pixman',
              '--shell=kiosk-shell.so','--socket=wayland-0','--idle-time=0','--width=1280','--height=800'],
              env=dict(env,WAYLAND_DEBUG='server'),stdout=log,stderr=subprocess.STDOUT)
    try:
        gui.wait_for((socket/'wayland-0').is_socket, 'Wayland compositor',seconds=20)
        handle=re.search(r'x11 output \d+x\d+, window id (\d+)',compositor.read_text())[1]
        for label in ('first','restart'):
            result=session(gui,[sys.executable,'-I','-u',__file__,'child',str(root)],label,document,
                           root,wayland,compositor=compositor,compositor_window=handle)
            snapshot=state_info(state,plan_identity(plan))
            ledger=snapshot['state']
            active,=ledger['generations']
            assert active['identity']==plan_identity(plan) and active['prefix']==ledger['active']
            current=((state/ledger['active']).stat().st_ino,sha256_file(state/'state.json'))
            if label=='first': initial=current
            assert initial==current and not snapshot['retainedCandidates']
            assert 'Wayland socket verified' in (root/(label+'.log')).read_text(errors='replace')
            print('Wayland verified',format,label,result,current,repr(document.read_text()))
        assert container_state.managed_plan(bundle)==plan
        assert json.loads(run(*CAGE,'bundle','verify',str(bundle)))['valid']
        print('Unchanged seed and verified bundle',plan['seedDigest'])
        subprocess.run(['du','-sk',root],check=True)
    except Exception:
        print('Weston',compositor.read_text(errors='replace')[:800])
        print('Titles',[l[:150] for l in compositor.read_text(errors='replace').splitlines() if '.set_title(' in l][-8:])
        print('Document', repr(document.read_text()))
        for path in [root/'first.log',root/'restart.log']:
            if not path.is_file(): continue
            if path==compositor:continue
            lines=path.read_text(errors='replace').splitlines()
            print(path.name,'\n'.join(l[:350] for l in lines if 'loaddll' not in l)[-2400:])
            print('Native errors',[l[:225] for l in lines if any(why in l.lower() for why in ('libxkbregistry','err:', 'cannot open shared', 'failed to load', 'wayland socket verified'))][-15:])
            print('Driver trace',[l[:190] for l in lines if 'notepad++.exe' in l.lower() or 'winewayland.drv' in l.lower()][-6:])
        raise
    finally:
        weston.terminate()
        weston.wait(timeout=15)
    return actual


def child():
    assert not os.getenv('DISPLAY') and not os.getenv('XAUTHORITY')
    root=Path(sys.argv[2])
    bundle,target=json.loads((root/'session.json').read_bytes())
    producer.ensure_runner_image(target,offline=True)
    # Reuse Cage's complete v0 launch script, generation management and document mapping.
    # Only plan Selkies. The private test supplies a local socket without starting a network service.
    rp=build_run_plan(bundle,engine='podman',graphics='selkies',network='bridge',
                      files=[sys.argv[3]],writable_files=True,state_dir=root/'state')
    c=rp['container']
    assert c['image']==target['image'] and rp['verification']['runnable']
    assert c['environment']['CAGE_WINE_GRAPHICS']=='wayland' and 'container_state.py' in c['script']
    assert len(c['fileMounts'])==1 and rp['fileArguments'][0]['hostPath']==str(root/'docs/proof.txt')
    display=capability_runtime.wayland()
    managed_launch.verify_display_socket(display)
    directory='/tmp/cage-runtime-'+str(os.getuid())
    env={**c['environment'],'WAYLAND_DISPLAY':'wayland-0','XDG_RUNTIME_DIR':directory}
    assert not {'DISPLAY','XAUTHORITY','WAYLAND_SOCKET'}.intersection(env)
    args=['podman','--remote=false','run',*producer.RUNNER_OPTIONS,'--ipc=private','--pid=private','--uts=private',
          '--volume',str(root/'work')+':/work','--volume',c['bundleMount'],
          '--volume',str(root/'state')+':/var/lib/cage/state','--volume',c['fileMounts'][0],
          '--volume',f'{LIFECYCLE}:/opt/cage-lifecycle:ro',
          '--mount=type=tmpfs,destination='+directory+',tmpfs-mode=0700,U=true,nosuid,nodev,notmpcopyup',
          '--mount=type=bind,source='+display['socket']+',destination='+directory+'/wayland-0,ro=true']
    for k,v in env.items():
        args+=['--env',k+'='+v]
    check='set -eu; unset DISPLAY XAUTHORITY WAYLAND_SOCKET; test -z "${DISPLAY-}${XAUTHORITY-}${WAYLAND_SOCKET-}"; test -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"; test "$(id -u)" != 0; echo "Wayland socket verified"; export WINEDEBUG=+pid,+winediag,+module; '
    args+=['--entrypoint','/bin/bash',c['image'],'-c',check+c['script']]
    os.execvp(args[0],args)



def main():
    from foundations.mono import producer as managed
    from runtime.release_publish import gate
    from runtime.release_report import REQUIRED
    from runtime.catalog import published_repository
    print("Installed module",managed.__file__)
    directory=Path(os.environ['RUNNER_TEMP'])/'candidate'
    spec,report=gate(directory,os.environ['SOURCE'])
    imported=json.loads((directory/'evidence/import.json').read_bytes())
    assert imported['installedManifest']==report['manifest']==imported['transportManifest']
    assert report['configId']==imported['installedConfigId']
    assert report['archiveSha256']==imported['archiveSha256']
    assert imported['layers']==report['verifiedOCI']['layers']
    assert spec['source']=={'family': 'soda-experimental', 'platform': 'linux/amd64', 'repository': 'https://github.com/bottlesdevs/wine.git', 'sourceRevision': 'dcb4e370d61aa17887903fcf61cad1a9859dd09d', 'tag': 'soda-11.0-39-experimental', 'tagObject': 'dcb4e370d61aa17887903fcf61cad1a9859dd09d', 'version': '11.0-39'} and spec['binary']=={'assetId': 795791956, 'bundledMono': {'member': 'soda-11.0-39-experimental-x86_64/share/wine/mono/wine-mono-10.4.1-x86.msi', 'sha256': '071f4b2887e1c97a11d791ff3d65be9429eed6dec4c2708888bfd546ba358e23'}, 'filename': 'runner.tar.xz', 'releaseId': 459383098, 'sha256': '2183f6b5789c3c19b8aa6d843b7fdcf427261ac2973f1a012c9eb9502162b120', 'size': 223205664, 'url': 'https://github.com/bottlesdevs/wine/releases/download/soda-11.0-39-experimental/soda-11.0-39-experimental-x86_64.tar.xz'}
    assert {r['architecture'] for r in spec['dependencies'] if r['package']=='libxkbregistry0'}=={'amd64','i386'}
    print("Passed",REQUIRED,report['managedReceiptSha256'],len(imported['layers']))
    old='2e0a8441667f56ae8f7894c18d8cc8bb4618b29bf0403a2425a80be2a9512d2f'
    prior,=(d for d in promoted_definitions() if d['target']['family']=='soda-experimental' and managed.plan(d)['constructionSha256']==old)
    assert prior=={'runnerFilesSha256': '94104bcba649cd2bc731fc5ffe0549d84a54c6370b6016ebb5e1800bb5ca47f8', 'target': {'candidateId': '1af6d193d57821792752f47020f177beaed0fd97bcda419b51dbf0c65f5cf68c', 'configId': 'sha256:449256499284be67fbf0c084fed0e8c5efb2049c093a089b35364abd2bd5c5d4', 'family': 'soda-experimental', 'image': 'ghcr.io/pelagians/cage-soda-experimental@sha256:f63db8e86ed843653146eade02d764c30af125ef98eea473685763acaeb4b37f', 'loaderMode': 'split-unix', 'platform': 'linux/amd64', 'prefixArchitecture': 'win64', 'profile': 'bottles', 'schemaVersion': 'cage.foundation-runner-target/v1', 'sessionContract': 'cage.selkies-wayland/v1', 'sourceRevision': 'dcb4e370d61aa17887903fcf61cad1a9859dd09d', 'version': '11.0-39', 'windowsArchitectures': ['pe32', 'amd64'], 'wineVersion': '11.0'}}
    assert spec['selectionKey']=='ae24cba938a6c201d5b58649949ca3d0197876874d33e5305194492be4ae50dd'
    target=dict(prior['target'],image=published_repository("soda-experimental")+"@"+report['manifest'],configId=report["configId"],
                candidateId=spec["id"],sourceRevision=spec['source']['sourceRevision'])
    assert all(prior['target'][k]!=target[k] for k in ('candidateId','image','configId'))
    assert prior['target']['sourceRevision']==target['sourceRevision'] and target['version']==spec['source']['version']
    assert prior['runnerFilesSha256']=='94104bcba649cd2bc731fc5ffe0549d84a54c6370b6016ebb5e1800bb5ca47f8'
    plan=dict(prior,target=target)
    print('Exact carrier',target)
    producer.ensure_runner_image(target,offline=True)
    expected=managed.plan(plan)['constructionSha256']
    assert expected!=old
    print("Definition",expected)
    with TemporaryDirectory() as temporary:
        root=Path(temporary)/'stage'
        root.mkdir()
        assert mono(root,plan,target=None,format='oci')==expected


if __name__ == "__main__":
    child() if sys.argv[1:2]==["child"] else main()
