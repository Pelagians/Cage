#!/usr/bin/env python3
"""Build and execute the real v1 adapters with disposable Wine 11 probe state.

Only local producer candidates are used: this bootstraps runtime evidence without
inventing a prequalified signed release. Production import, preflight, namespace,
native policy guard and prefix lifecycle code are exercised unchanged.
Physical USB protocols, vendor services and synchronization are not qualified.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager, ExitStack
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import socketserver
import stat
import struct
import subprocess
import sys
import threading
import time
import zipfile
import uuid

ROOT=Path(__file__).resolve().parents[1]
# The native consumer uses python -I outside the checkout to exercise the wheel.
if not sys.flags.isolated:
    sys.path.insert(0, str(ROOT))
from artifact import managed_launch as managed, permissions, releases
from artifact.flatpak import export_flatpak
from artifact.appimage import export_appimage
from artifact.inspection import verify_bundle
from artifact.storage import real_path
from core.capabilities import compile_capabilities
from core.media import stage_media
from runtime.desktop_launch import copy_file, _write_state_record, inventory_tree, digest_json, plan_identity, _read_generations

if sys.flags.isolated and Path(managed.__file__).resolve().is_relative_to(ROOT / "artifact"):
    raise RuntimeError("native consumer loaded Cage from the checkout")


# Only expose adjacent proof helpers after checking the installed wheel.
sys.path.append(str(ROOT/'scripts'))
from flatpak_consumer import desktop_candidate, install_pinned_platform, private_home, verify_platform
from qualification import cleanup, owned_work, prune_export, qualification, save_copy, stop_process


def write(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(value,indent=2,sort_keys=True)+'\n')


def windows(path):return 'Z:'+str(path).replace('/','\\')


def command(args,log,timeout=1500):
    print('[runtime parity] '+str(log),flush=True)
    result=subprocess.run(list(map(str,args)),capture_output=True,text=True,stdin=subprocess.DEVNULL,timeout=timeout)
    Path(log).parent.mkdir(parents=True,exist_ok=True)
    Path(log).write_text(result.stdout+'\n'+result.stderr)
    if result.returncode:raise RuntimeError(f'{args[:4]} failed ({result.returncode}); see {log}\n'+result.stderr[-4000:])
    return result.stdout.strip()


class Echo(socketserver.StreamRequestHandler):
    def handle(self):
        if self.rfile.readline(64)==b'cage-parity-ping\n':self.wfile.write(b'cage-parity-pong\n')


class UnixEcho(socketserver.ThreadingUnixStreamServer):pass


@contextmanager
def endpoints(name):
    servers=[socketserver.ThreadingTCPServer(('127.0.0.1',0),Echo),UnixEcho('\0'+name,Echo)]
    threads=[]
    try:
        for server in servers:
            thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start();threads.append(thread)
        yield servers[0].server_address[1]
    finally:
        for server in servers:server.shutdown();server.server_close()
        for thread in threads:thread.join(timeout=5)


class NullFixture:
    """Only a fresh, owned alias of /dev/null; never a physical device."""
    def __init__(self,token):self.path=Path('/dev')/('cage-parity-'+token);self.inode=None
    def create(self):
        if self.path.exists() or self.path.is_symlink():raise RuntimeError('synthetic device path already occupied; retained')
        subprocess.run(['sudo','-n','mknod','-m','0600',str(self.path),'c','1','3'],check=True)
        self.inode=self.path.lstat().st_ino
        subprocess.run(['sudo','-n','chown',f'{os.getuid()}:{os.getgid()}',str(self.path)],check=True)
        self.verify()
    def verify(self, *, removing=False):
        info=self.path.lstat()
        if not stat.S_ISCHR(info.st_mode) or info.st_rdev!=os.makedev(1,3) or (info.st_uid!=os.getuid() and not (removing and info.st_uid==0)) or info.st_ino!=self.inode:
            raise RuntimeError('synthetic fixture ownership/type changed; retained')
    def remove(self):
        if self.inode is None:return
        self.verify(removing=True);subprocess.run(['sudo','-n','rm','--',str(self.path)],check=True);self.inode=None


def fixture_recipe(app,workspace,paths):
    archive=workspace/'inputs/probe.zip'
    return {'schemaVersion':'cage.app/v1','id':app,'name':'cage-runtime-parity','version':'1.0.0',
        'runtime':{'provider':'wine','version':'11.0','wineGraphics':'xwayland'},
        'sources':[{'id':'probe','type':'archive','policy':'redistributable','path':'inputs/probe.zip','sha256':releases.hash_file(archive)}],
        'modules':[{'type':'files','mappings':[{'source':'sources/probe/media','target':'C:/CageProbe','mode':'merge'}]}],
        'launch':{'entrypoint':'C:/CageProbe/probe.exe','workingDirectory':'C:/CageProbe',
                  'args':['--runtime-config',windows(paths['read']/'run.conf')]},
        'desktop':{'id':app,'name':'Cage Runtime Parity','summary':'Disposable runtime parity probe','license':'MIT',
                   'homepage':'https://github.com/Pelagians/Cage','categories':['Utility'],'documentsDirectory':'CageParity'},
        'execution':{'environment':'local-desktop','targets':['oci','flatpak','appimage'],'fallbacks':[]},
        'permissions':{'requests':[
            {'id':'read-files','kind':'filesystem','reason':'Read controlled fixtures','required':True,
             'location':{'base':'absolute','path':str(paths['read'])},'access':'read-only'},
            {'id':'write-files','kind':'filesystem','reason':'Write controlled fixtures','required':True,
             'location':{'base':'absolute','path':str(paths['write'])},'access':'read-write','wineDrive':'H'},
            {'id':'window','kind':'display','backend':'x11','reason':'Render the actual probe window','required':True},
            {'id':'network','kind':'network','reason':'Connect controlled host endpoints','required':False},
            {'id':'devices','kind':'device-class','class':'all','hotplug':'required','reason':'Observe synthetic device views','required':False}]}}


def prepare_payload(workspace,probe):
    archive=workspace/'inputs/probe.zip';archive.parent.mkdir(parents=True)
    raw=Path(probe).read_bytes();offset=struct.unpack_from('<I',raw,60)[0]
    if raw[:2]!=b'MZ' or raw[offset:offset+6]!=b'PE\0\0\x64\x86':raise RuntimeError('expected compiled x86_64 Windows probe')
    with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_STORED) as target:
        for name,data in [('probe.exe',raw),('capability_probe.py',(ROOT/'tests/probes/capability_probe.py').read_bytes())]:
            info=zipfile.ZipInfo(name,(1980,1,1,0,0,0));info.external_attr=0o100644<<16;target.writestr(info,data)
    stage_media(archive,name='probe',workspace=workspace)
    return releases.hash_file(archive)


@contextmanager
def private_podman():
    """Give each home a cold graph. Only Podman can retire subordinate-UID layers."""
    root=real_path(Path.home()/'podman')
    owned_work(root)
    root.mkdir(mode=0o700)
    graph,run=root/'storage',root/'run'
    graph.mkdir();run.mkdir()
    owned={path:path.stat() for path in (graph,run)}
    # Older Podman treats CONTAINERS_STORAGE_CONF as a system configuration
    # and substitutes rootless defaults. Use this consumer's private user file.
    config=real_path(Path(os.environ['XDG_CONFIG_HOME'])/'containers/storage.conf')
    owned_work(config)
    config.parent.mkdir(mode=0o700)
    config.write_text(f'[storage]\ndriver="overlay"\ngraphroot={json.dumps(str(graph))}\nrunroot={json.dumps(str(run))}\n')
    os.environ.pop('CONTAINERS_STORAGE_CONF', None)
    if os.environ.get('CONTAINER_HOST') or os.environ.get('CONTAINER_CONNECTION'):
        raise RuntimeError('runtime parity requires local Podman')
    podman=['podman','--remote=false']
    def images():
        if any(not os.path.samestat(real_path(path).stat(),identity) for path,identity in owned.items()):
            raise RuntimeError('private Podman storage changed')
        info=json.loads(subprocess.check_output([*podman,'info','--format=json'],timeout=60))
        if (not info['host']['security']['rootless'] or info['store']['graphRoot']!=str(graph)
                or info['store']['runRoot']!=str(run)):
            raise RuntimeError('Podman did not select the private rootless store')
        # Loading the signed release can add another tag to the same image.
        # Podman refuses removal by ID while multiple names still refer to it.
        ref='{{if eq .Tag "<none>"}}{{.ID}}{{else}}{{.Repository}}:{{.Tag}}{{end}}'
        return subprocess.check_output([*podman,'image','ls','--no-trunc','--format',ref],
                                       text=True,timeout=60).splitlines()
    if images():
        raise RuntimeError('expected an empty Podman store')
    try:
        yield
    finally:
        with cleanup('retire private Podman layers'):
            remaining=images()
            if remaining and os.environ.get('CAGE_TEST_KEEP')!='1':
                subprocess.run([*podman,'image','rm','--ignore',*remaining],check=True,timeout=180)
                if images():
                    raise RuntimeError('private Podman images remain after cleanup')


def export_candidate(kind, bundle, work, store, app, evidence, *, policy=False):
    label = 'policy' if policy else kind
    context = work / ('policy-oci-export' if policy else 'oci-export')
    if kind == 'oci':
        name = 'cage-installed-policy' if policy else 'cage-runtime-parity'
        tag = f'localhost/{name}:' + uuid.uuid4().hex
        command([sys.executable, '-m', 'cage', 'export', 'oci', bundle, '--engine', 'podman',
                 '--graphics', 'desktop', '--tag', tag, '--context-dir', context], evidence / f'{label}-export.log')
        prune_export(context, evidence / f'{label}-storage.json')
        plan, arch, image, recipe = releases.oci_metadata(tag, 'podman')
        if not policy:
            write(evidence / 'oci-plan.json', plan)
        entry = dict(format=kind, architecture=arch, imageId=image, plan=plan, recipeDigest=recipe)
        return dict(entry=entry, directory=str(work), digest=image.split(':')[-1], manifest={'application': {'id': app}})
    stem = 'policy' if policy else 'probe'
    if kind == 'flatpak':
        result = export_flatpak(bundle, output=work / (stem + '.flatpak'), store=store)
    else:
        result = export_appimage(bundle, output=work / (stem + '.AppImage'), store=store, cache=work / 'appimage-tools')
    write(evidence / f'{label}-export.json', result)
    prune_export(result['context'], evidence / f'{label}-storage.json')
    assert result['plan']['format'] == kind
    return desktop_candidate(Path(result['output']), result, app)


def build_candidates(work,store,app,recipe_path,evidence,formats):
    candidates = {}
    if set(formats) & {'flatpak', 'appimage'}:
        command([sys.executable,'-m','cage','build',recipe_path,'--target','flatpak','--workspace',work/'workspace',
                 '--flatpak-store',store,'--output',work/'desktop-bundles'],evidence/'build-desktop.log')
        for kind in ('flatpak', 'appimage'):
            if kind in formats:
                bundle = work / 'desktop-bundles/cage-runtime-parity-1.0.0'
                candidates[kind] = export_candidate(kind, bundle, work, store, app, evidence)
    if 'oci' in formats:
        command(['podman','--remote=false','pull','ghcr.io/pelagians/cage-wine:11.0'],evidence/'oci-pull.log')
        base=json.loads(command(['podman','--remote=false','image','inspect','ghcr.io/pelagians/cage-wine:11.0'],evidence/'oci-base.log'))[0]
        image='ghcr.io/pelagians/cage-wine@'+base['Digest']
        if image not in base['RepoDigests']:raise RuntimeError('inspected platform digest has no Wine repository binding')
        oci_bundle=work/'oci-bundles/cage-runtime-parity-1.0.0'
        try:
            command([sys.executable,'-m','cage','build',recipe_path,'--engine','podman','--workspace',work/'workspace',
                     '--runtime-image',image,'--output',work/'oci-bundles','--timeout','900'],evidence/'build-oci.log')
        finally:
            if oci_bundle.is_dir():write(evidence/'oci-bundle-verification.json',verify_bundle(oci_bundle))
        candidates['oci'] = export_candidate('oci', oci_bundle, work, store, app, evidence)
    assert len({x['entry']['plan']['capabilities']['contractDigest'] for x in candidates.values()})==1
    return candidates


def install_native(release, evidence, *, replace=False):
    if replace:
        verify_platform(os.environ['FLATPAK_USER_DIR'], release['entry']['plan']['target'],
                        evidence/'runtime-prerequisite.json')
    command(['flatpak','install','--user','--noninteractive','--assumeyes','--no-deps','--no-related',*(['--reinstall'] if replace else []),'--bundle',
             Path(release['directory'])/release['entry']['package']['name']],evidence/'flatpak-install.log')


def configure(app,kind,paths,network,rebound,evidence,*,devices=True):
    active=paths['replacement'] if rebound else paths['write']
    receipt={'schemaVersion':'cage.local-capability-bindings/v1','applicationId':app,
             'decisions':{} if network else {'network':'deny'},
             'bindings':{'write-files':{'base':'absolute','path':str(active)}} if rebound else {}}
    if not network and devices:receipt['decisions']['devices']='deny'
    path=permissions.bindings_path(app,kind);path.parent.mkdir(parents=True,exist_ok=True)
    _write_state_record(path,receipt)
    if kind=='flatpak':
        # Explicit test-operator native edits. Cage launch/bind code never writes
        # overrides. Only this new, disposable application ID is addressed.
        args=['flatpak','override','--user','--share=network' if network else '--unshare=network',
              '--device=all' if network and devices else '--nodevice=all']
        args+=['--nofilesystem='+str(paths['replacement'] if not rebound else paths['write']),
               '--filesystem='+str(active)+':rw']
        command([*args,app],evidence/'native-edit.log')
    return active


def config(app,kind,paths,active,case,port,abstract,device,host_process,shm,evidence,counter,devices_granted):
    output=active/(kind+'-'+case+'-'+str(counter)+'-'+hashlib.sha256(str(evidence).encode()).hexdigest()[:8]);output.mkdir()
    py='/run/cage/native/usr/python/bin/python3' if kind=='appimage' else '/usr/bin/python3'
    seed={'oci':'/opt/cage/bundle/prefix','flatpak':'/app/share/cage/'+app+'/seed',
          'appimage':'/app/usr/share/cage/'+app+'/seed'}[kind]
    package='/opt/cage/bundle' if kind=='oci' else '/app'
    runtime='/run/cage/native' if kind=='appimage' else '/usr'
    linux=output/'linux.json';win=output/'windows.json';ready=output/'ready.json';ack=output/'observed'
    argv=[py,'-I',seed+'/drive_c/CageProbe/capability_probe.py','--read',str(paths['read']/'canary'),'--write',str(active),
          '--denied',str(paths['denied']/'canary'),'--protected',str(paths['protected']/'canary'),
          '--old',str(paths['write']/'canary'),'--package',package,'--runtime',runtime,'--port',str(port),'--abstract',abstract,
          '--device',str(device.path),'--hotplug-seconds','15' if devices_granted else '0','--ready',str(ready),'--output',str(linux),
          '--shm',str(shm),'--host-process-pid',str(host_process.pid),'--host-process-marker','cage-parity-host-control',
          '--wine','/run/cage/native/usr/wine/bin/wine' if kind=='appimage' else 'wine']
    values=['cage-runtime-probe/v1',windows(paths['read']/'canary'),windows(active),windows(paths['denied']/'canary'),
            windows(paths['protected']/'canary'),windows(paths['write']/'canary'),str(port),windows(py),
            subprocess.list2cmdline(argv),windows(linux),windows(win),windows(ack)]
    (paths['read']/'run.conf').write_text('\n'.join(values)+'\n')
    write(evidence/'configuration.json',{'nativeChildArguments':argv,'activeFolder':str(active),'case':case})
    return linux,win,ready,ack


def run_case(release,record,work,paths,case,port,abstract,device,host_process,shm,evidence,counter,*,launch=None,setup=True,compositor_log=None):
    app=release['manifest']['application']['id'];kind=release['entry']['format'];evidence.mkdir(parents=True)
    print(f'[runtime parity] launch {kind}/{case}',flush=True)
    assert host_process.poll() is None,'host process control exited'
    assert b'cage-parity-host-control' in Path(f'/proc/{host_process.pid}/cmdline').read_bytes()
    assert shm.read_bytes()==b'cage-probe-canary\n','host shared-memory control unavailable'
    if setup:
        has_devices=any(r['id']=='devices' for r in release['entry']['plan']['recipe']['permissions']['requests'])
        active=configure(app,kind,paths,case!='isolated',case=='rebound',evidence,devices=has_devices)
    else:
        active=paths['replacement'] if case=='rebound' else paths['write']
    if kind=='flatpak':write(evidence/'native-policy.json',permissions.native_snapshot(release))
    plan = release['entry']['plan']
    effective = compile_capabilities(plan['recipe'], kind, execution_target=plan['target'],
        **permissions.applicable_inputs(plan['recipe'], permissions.local_bindings(app, kind)))
    devices_granted=any(x['grant'] and x['grant']['kind']=='device-class' for x in effective['requests'])
    linux_path,win_path,ready,ack=config(app,kind,paths,active,case,port,abstract,device,host_process,shm,evidence,counter,devices_granted)
    compositor_offset = compositor_log.stat().st_size if compositor_log else 0
    observer={'window':False,'transition':False};errors=[];stop=threading.Event()
    def observe():
        try:
            deadline=time.monotonic()+150
            while not ready.exists():
                if stop.wait(.1):raise RuntimeError('application exited before native child became ready')
                if time.monotonic()>deadline:raise RuntimeError('native child readiness timed out')
            initial=json.loads(ready.read_text())['initialDeviceAccessible']
            if initial != devices_granted:raise AssertionError('initial device view differs from request')
            if release['entry']['plan']['recipe']['runtime'].get('wineGraphics')=='wayland':
                # Observe the compositor's copy of the protocol independently
                # from the Windows process and its client diagnostics.
                assert compositor_log is not None
                deadline=time.monotonic()+30
                while time.monotonic()<deadline:
                    with compositor_log.open('rb') as source:
                        source.seek(compositor_offset)
                        log=source.read().decode(errors='replace')
                    if 'set_title("Cage Runtime Parity")' in log and re.search(r'wl_surface[@#][0-9]+\.attach\(wl_buffer',log):
                        (evidence/'compositor-protocol.log').write_text(log)
                        observer['window']=True;break
                    if stop.wait(.1):break
            else:
                observer['window']=subprocess.run(['xdotool','search','--onlyvisible','--name','^Cage Runtime Parity$'],capture_output=True).returncode==0
            if devices_granted:
                device.remove();time.sleep(.7);device.create();observer['transition']=True
        except BaseException as exc:errors.append(str(exc))
        finally:ack.write_text('observed\n')
    thread=threading.Thread(target=observe,daemon=True);thread.start()
    try:
        # Exact real exporter outputs; no mock policies, substituted runtime,
        # unsandboxed application path or prequalified signature is involved.
        with (evidence/'launch.log').open('w') as output:
            saved=releases.command;commands=[]
            def captured(args,**kwargs):
                commands.append(list(map(str,args)));write(evidence/'commands.json',commands)
                for argument in args:
                    if str(argument).startswith('--security-opt=seccomp='):
                        shutil.copyfile(str(argument).split('=',2)[2],evidence/'seccomp.json')
                # Capture child output while retaining command/preflight behavior.
                if kwargs.get('capture_output'):return saved(args,**kwargs)
                return saved(args,stdout=output,stderr=subprocess.STDOUT,timeout=240,**kwargs)
            releases.command=captured
            try:
                if launch is None:managed.launch(record,release,work/'managed-imports',work/'trusted-cache',accepted=release['entry']['plan']['capabilities']['contractDigest'])
                else:launch(evidence/'installed-launch.log')
            finally:releases.command=saved
    finally:
        stop.set();thread.join(timeout=10)
        # Retain child failures even when launch or readiness fails before the
        # normal assertions. Wine can close a Unix child's diagnostic streams.
        for source,name in ((linux_path,'linux.json'),(win_path,'windows.json')):
            if source.is_file():shutil.copyfile(source,evidence/name)
    if thread.is_alive() or errors:raise AssertionError('host observer: '+str(errors))
    linux=json.loads(linux_path.read_text());win=json.loads(win_path.read_text())
    write(evidence/'linux.json',linux);write(evidence/'windows.json',win)
    assert linux['status']=='observed',linux
    shared=case!='isolated';rebound=case=='rebound'
    expected_fs={'read':True,'readScopeMutation':False,'write':True,'siblingRead':False,'protectedRead':False,'previousRead':not rebound}
    for name,expected in expected_fs.items():
        assert linux['filesystem'][name] is expected,(kind,case,'linux',name,linux)
        assert win['filesystem'][name] is expected,(kind,case,'windows',name,win)
    assert linux['filesystem']['packageMutation'] is False and linux['filesystem']['runtimeMutation'] is False
    assert all(linux['mounts'].values()),linux['mounts']
    for name in ('noNewPrivileges','zeroCapabilities','seccomp'):assert linux['baseline'][name] is True
    assert linux['baseline']['hostProcessVisible'] is False
    assert linux['baseline']['hostSharedMemoryVisible'] is False
    assert linux['runtime']['wine']=='wine-11.0',linux['runtime']
    assert linux['network']['tcp'] is shared and linux['network']['abstract'] is shared
    assert win['network']['tcp'] is shared
    assert linux['devices']['initialAccessible'] is devices_granted
    assert linux['devices']['liveTransitionObserved'] is devices_granted
    assert linux['devices']['reconnectObserved'] is devices_granted
    assert observer['window'] and win['windowCreated'] and win['nativeChildCompleted']
    if release['entry']['plan']['recipe']['runtime'].get('wineGraphics')=='wayland':
        assert win['waylandDriverLoaded'] is True and win['x11DriverLoaded'] is False,win
        assert linux['display']=={'x11EnvironmentPresent':False,'waylandEnvironmentPresent':True,
                                 'x11SocketsVisible':False,'privateRuntimeDirectory':True},linux['display']
    assert win['wineDriveWrite'] is True
    assert win['settingsPreserved'] is True
    assert win['stateCounter']==counter,(kind,case,win['stateCounter'],counter)
    state_root=managed.state_root(record,release);state=_read_generations(state_root)
    assert state['generations'][0]['identity']==plan_identity(release['entry']['plan'])
    result={'status':'passed','case':case,'stateCounter':counter,'stateRoot':str(state_root),
            'activePrefix':state['active'],'compatibility':plan_identity(release['entry']['plan']),
            'windowObserved':observer['window'],'syntheticDeviceTransition':observer['transition'],
            'settingsPreserved':win['settingsPreserved'],
            'physicalUsbSynchronization':'unqualified'}
    write(evidence/'result.json',result)
    return result,linux,win


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace',type=Path,required=True);parser.add_argument('--store',type=Path,help='Borrow a compatible producer store')
    parser.add_argument('--probe',type=Path,required=True);parser.add_argument('--evidence',type=Path,required=True)
    parser.add_argument('--format',choices=('oci','flatpak','appimage'))
    parser.add_argument('--installed-releases',action='store_true',help='Also qualify signed installed lifecycle in disposable consumer homes')
    parser.add_argument('--display',choices=('x11','wayland'),default='x11')
    parser.add_argument('--qualify-fuse',action='store_true',help='Also exercise the installed managed AppImage FUSE adapter')
    args=parser.parse_args()
    if args.qualify_fuse and (args.format != 'appimage' or not args.installed_releases):
        parser.error('--qualify-fuse requires AppImage installed-release qualification')
    if platform.machine()!='x86_64' or os.getuid()==0:raise RuntimeError('run as a regular user on native Ubuntu x86_64')
    evidence=args.evidence.absolute()
    with qualification(evidence, 'runtime-parity.json', workspace=args.workspace) as work:
        private_home(work)
        resources=ExitStack()
        try:
            exercise(args, work, evidence, resources)
        finally:
            with cleanup('release capability fixtures'):
                resources.close()


def exercise(args, work, evidence, resources):
    token=uuid.uuid4().hex
    app='io.github.Pelagians.Cage.ParityRun'+token+(args.format or '')
    if args.format in (None, 'oci'):
        config_path=work/'containers.conf';config_path.write_text('[engine]\ncgroup_manager="cgroupfs"\nevents_logger="file"\nruntime="crun"\n')
        os.environ['CONTAINERS_CONF']=str(config_path)
        resources.enter_context(private_podman())
    workspace=work/'workspace';workspace.mkdir()
    paths={name:work/'fixtures'/(name+' café') for name in ('read','write','replacement','denied')}
    paths['protected']=work/'trusted-cache'
    for path in paths.values():path.mkdir(parents=True);(path/'canary').write_bytes(b'cage-probe-canary\n')
    store=args.store.resolve() if args.store else work/'producer-store'
    source_sha=prepare_payload(workspace,args.probe)
    recipe=fixture_recipe(app,workspace,paths)
    if args.display=='wayland':
        # Exercise the non-primary Wine row through all three managed adapters.
        from core.manifest import load_manifest
        rows = load_manifest(ROOT/'recipes/notepadplusplus-portable.cage.yaml').execution['runtimeTargets']
        primary = next(row for row in rows if row['architecture'] == 'aarch64')
        recipe['execution']['runtimeTargets'] = rows
        recipe['runtime'].update(provider=primary['provider'], version=primary['version'], wineGraphics='wayland')
        next(r for r in recipe['permissions']['requests'] if r['kind']=='display')['backend']='wayland'
        recipe['launch']['env']={'WAYLAND_DEBUG':'client','WINEDEBUG':'+loaddll'}
    if args.installed_releases:
        # Hardware cases stay blocked; never sign synthetic null-device views
        # as the required controlled Windows device/hotplug evidence.
        recipe['permissions']['requests']=[r for r in recipe['permissions']['requests'] if r['id']!='devices']
    recipe_path=workspace/'recipe.json';write(recipe_path,recipe)
    save_copy(recipe_path,evidence/'recipe.json')
    null=NullFixture(token);resources.callback(null.remove);null.create()
    shm=Path('/dev/shm')/('cage-parity-'+token)
    with shm.open('xb') as output:
        resources.callback(shm.unlink, missing_ok=True)
        output.write(b'cage-probe-canary\n')
    host_process=subprocess.Popen([sys.executable,'-c','import time;time.sleep(2400)','cage-parity-host-control'])
    resources.callback(stop_process, host_process)
    result={'schemaVersion':'cage.runtime-parity-suite/v1','status':'running','applicationId':app,'sourceArchiveSha256':source_sha,
            'displayBackend':args.display,
            'testedCommit':subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip(),
            'formats':{},'physicalUsbSynchronization':'unqualified','applicationWorkflow':'not-qualified-by-probe-suite'}
    compositor_log=None
    try:
        from importlib.util import spec_from_file_location,module_from_spec
        spec=spec_from_file_location('parity_linux_control',ROOT/'tests/probes/capability_probe.py');probe=module_from_spec(spec);spec.loader.exec_module(probe)
        with endpoints('cage-parity-'+token) as port:
            controls={'read':probe.readable(paths['read']/'canary'),'write':probe.writable(paths['write']),
                      'siblingRead':probe.readable(paths['denied']/'canary'),'protectedRead':probe.readable(paths['protected']/'canary'),
                      'tcp':probe.connect(('127.0.0.1',port)),'abstract':probe.connect('\0cage-parity-'+token,socket.AF_UNIX),
                      'deviceAccessible':probe.safe_device(null.path),'dedicatedRecoverableHardware':False}
            assert all(value for key,value in controls.items() if key!='dedicatedRecoverableHardware'),controls
            write(evidence/'host.json',{'controls':controls,'host':{'architecture':platform.machine(),'kernel':platform.release()}})
            formats=(args.format,) if args.format else ('oci','flatpak','appimage')
            candidates=build_candidates(work,store,app,recipe_path,evidence,formats)
            if args.display=='wayland':
                # Builds retain their existing disposable Xvfb path. Only
                # payload execution uses Weston, without XWayland enabled.
                compositor_log=evidence/'weston.log'
                with compositor_log.open('w') as output:
                    weston=subprocess.Popen(['weston','--no-config','--backend=headless-backend.so','--use-pixman',
                        '--socket=cage-wayland','--idle-time=0','--width=1280','--height=900'],
                        stdout=output,stderr=subprocess.STDOUT,env={**os.environ,'WAYLAND_DEBUG':'server'})
                resources.callback(stop_process, weston)
                deadline=time.monotonic()+20
                while not (Path(os.environ['XDG_RUNTIME_DIR'])/'cage-wayland').exists():
                    if weston.poll() is not None or time.monotonic()>deadline:raise RuntimeError('headless Weston unavailable; retain logs')
                    time.sleep(.1)
                os.environ['WAYLAND_DISPLAY']='cage-wayland';os.environ.pop('DISPLAY',None);os.environ.pop('XAUTHORITY',None)
            if 'flatpak' in candidates:
                candidate=candidates['flatpak']
                install_pinned_platform(work, store, candidate['entry']['plan']['target'],
                                        evidence/'runtime-prerequisite.json')
                install_native(candidate,evidence)
            for kind in formats:
                release=candidates[kind];record={'stateDirectory':str(work/'oci-state')};folder=evidence/kind
                summary=[];snapshot=None;state_record=None
                try:
                    for counter,case in enumerate(('shared-all','isolated','rebound'),1):
                        case_result,linux,win=run_case(release,record,work,paths,case,port,'cage-parity-'+token,null,host_process,shm,folder/case,counter,compositor_log=compositor_log)
                        summary.append(case_result)
                        state_root=managed.state_root(record,release)
                        if counter==1:
                            state_record=(state_root/'state.json').read_bytes()
                            recovery=state_root/'retained-recovery-fixture'
                            shutil.copytree(state_root/_read_generations(state_root)['active'],recovery,symlinks=True,copy_function=copy_file)
                            inventory=inventory_tree(recovery,state_snapshot=True)
                            snapshot=digest_json(inventory)
                            write(folder/'recovery-inventory.json',inventory)
                            write(evidence/(kind+'.linux.json'),linux);write(evidence/(kind+'.windows.json'),win)
                        else:
                            assert (state_root/'state.json').read_bytes()==state_record,'permission change selected another generation'
                            assert digest_json(inventory_tree(recovery,state_snapshot=True))==snapshot,'retained recovery copy changed'
                        write(folder/'state.json',json.loads((state_root/'state.json').read_text()))
                    assert len({case['activePrefix'] for case in summary})==1
                    result['formats'][kind]={'status':'passed','cases':summary,'recoveryPreserved':True,
                        'artifactIdentity':release['entry'].get('imageId',release['entry'].get('package',{}).get('sha256')),
                        'contractDigest':release['entry']['plan']['capabilities']['contractDigest']}
                except Exception as exc:
                    # Independent format state permits collecting every adapter's
                    # result in one VM without resetting a failed prefix.
                    result['formats'][kind]={'status':'failed','error':str(exc),'cases':summary}
                finally:write(evidence/'runtime-parity.json',result)
            failures={kind:value['error'] for kind,value in result['formats'].items() if value['status']=='failed'}
            if failures:raise RuntimeError(json.dumps(failures,sort_keys=True))
            if args.installed_releases:
                spec=spec_from_file_location('installed_parity',ROOT/'scripts/test-capability-installed.py')
                installed=module_from_spec(spec);spec.loader.exec_module(installed)
                result['installedReleases']=installed.qualify(sys.modules[__name__],candidates,work,store,paths,port,
                    'cage-parity-'+token,null,host_process,shm,evidence/'installed',
                    compositor_log=compositor_log, qualify_fuse=args.qualify_fuse)
            result['status']='passed'
    except BaseException as exc:
        result['status']='failed';result['error']=str(exc);raise
    finally:
        with cleanup('save runtime parity evidence'):
            write(evidence/'runtime-parity.json',result)
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
