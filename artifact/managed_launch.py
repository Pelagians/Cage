"""Trusted v1 import and launch adapters. Artifact code runs only after confinement."""
from __future__ import annotations

import ctypes
import ctypes.util
from contextlib import contextmanager, nullcontext
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import struct
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from artifact import releases as r
from artifact import capability_runtime as policy
from runtime.appimage_runtime import materialize, MATERIALIZER_ABI, interpreter_slot, INTERPRETER_PLACEHOLDER
from runtime.desktop_launch import inventory_tree, verify_inventory, digest_json

BLOCKED_SYSCALLS = ('ptrace','process_vm_readv','process_vm_writev','mount','umount2','pivot_root','setns','unshare',
                   'open_by_handle_at','name_to_handle_at','bpf','perf_event_open','keyctl','add_key','request_key',
                   'init_module','finit_module','delete_module','kexec_load','kexec_file_load','reboot','swapon','swapoff',
                   'iopl','ioperm','userfaultfd')


def oci_seccomp():
    return {'defaultAction':'SCMP_ACT_ALLOW','architectures':['SCMP_ARCH_X86_64','SCMP_ARCH_X86','SCMP_ARCH_X32'],
            'syscalls':[{'names':list(BLOCKED_SYSCALLS),'action':'SCMP_ACT_ERRNO','errnoRet':1}]}


def state_root(record, release):
    app = release['manifest']['application']['id'];kind = release['entry']['format']
    data = Path(os.environ.get('XDG_DATA_HOME', Path.home()/'.local/share'))
    if kind == 'flatpak':return Path.home()/'.var/app'/app/'data'/app
    if kind == 'appimage':return data/'cage/appimage'/app
    return Path(record['stateDirectory'])/app


def _tool(name):
    path = shutil.which(name)
    if not path:raise r.ReleaseError('missing sandbox prerequisite: ' + name)
    return path


def squash_offset(package):
    """Locate a bounded type-2 SquashFS superblock, without invoking the artifact."""
    package = Path(package)
    with package.open('rb') as handle:
        header = handle.read(min(package.stat().st_size,64*1024**2))
    if header[:4] != b'\x7fELF' or header[8:11] != b'AI\x02':
        raise r.ReleaseError('managed import requires a type-2 ELF AppImage')
    offsets=[];start=0
    while (offset:=header.find(b'hsqs',start)) >= 0:
        start=offset+4
        if len(header)-offset < 96:continue
        block=header[offset:offset+96]
        compression=struct.unpack_from('<H',block,20)[0]
        major,minor=struct.unpack_from('<HH',block,28)
        used=struct.unpack_from('<Q',block,40)[0]
        if major==4 and minor==0 and compression in range(1,7) and 96 < used <= package.stat().st_size-offset:
            offsets.append(offset)
    if len(offsets)!=1:raise r.ReleaseError('missing or ambiguous AppImage SquashFS identity')
    return offsets[0]


def _appimage_package(release):
    return Path(release['directory']) / release['entry']['package']['name']


def _appimage_metadata(release, appdir):
    entry = release['entry']
    metadata = appdir / 'usr/share/cage' / entry['plan']['desktop']['id']
    if r.parse(r.small(metadata/'desktop.json')) != entry['plan']:
        raise r.ReleaseError('imported AppImage plan differs from signed release')
    if digest_json(r.parse(r.small(metadata/'manifest.cage.json'))) != entry['recipeDigest']:
        raise r.ReleaseError('imported recipe differs from signed release')
    launcher = r.regular(appdir/'usr/libexec/desktop_launch.py')
    if r.hash_file(launcher) != entry['plan']['state']['launcherSha256']:
        raise r.ReleaseError('AppImage desktop launcher differs from signed release')
    closure = r.parse(r.small(metadata/'native-dependencies.json'))
    private = r.parse(r.small(appdir/'usr/libexec/private-runtime.json'))
    if (private != closure['privateRuntime'] or digest_json({'privateRuntime':private,'libraries':closure['libraries']}) != entry['plan']['runtimeClosureDigest']):
        raise r.ReleaseError('private runtime closure identity differs')
    verify_inventory(appdir/'usr/lib/cage-native', closure['libraries'])
    return private


def import_appimage(release, folder):
    """Use patched host SquashFS tools; never execute the artifact's mount code."""
    entry=release['entry'];source=_appimage_package(release)
    if r.hash_file(r.regular(source)) != entry['package']['sha256']:raise r.ReleaseError('AppImage package changed')
    destination=Path(folder)/'imports'/release['digest'];ready=destination/'inventory.json';appdir=destination/'app'
    if ready.exists():
        verify_inventory(appdir,r.parse(r.small(ready,64*1024**2)))
        return appdir
    if destination.exists():raise r.ReleaseError('interrupted AppImage import retained; move it aside before retrying')
    extractor=_tool('unsquashfs')
    version=subprocess.run([extractor,'-version'],capture_output=True,text=True,check=False)
    match=re.search(r'unsquashfs version (\d+)\.(\d+)(?:\.(\d+))?',version.stdout+version.stderr)
    if version.returncode not in (0,1) or not match or tuple(int(v or 0) for v in match.groups()) < (4,6,1):
        raise r.ReleaseError('trusted extraction requires host squashfs-tools >= 4.6.1')
    offset=squash_offset(source)
    destination.mkdir(parents=True,mode=0o700)
    # Restore the sealed modes even under a restrictive caller umask. Only the
    # extractor's umask changes; its output is inside the private destination.
    # Extraction is unprivileged and the inventory still rejects set-ID files.
    subprocess.run([extractor,'-no-progress','-no-xattrs','-processors','1','-o',str(offset),'-d',str(appdir),str(source)],
                   check=True,capture_output=True,text=True,umask=0)
    inventory=inventory_tree(appdir)
    _appimage_metadata(release, appdir)
    _write(ready,inventory)
    return appdir


def _mount_snapshot(mountpoint, mountinfo):
    # The kernel escapes whitespace and backslashes in path fields.
    encoded = re.sub(r'[ \t\n\\]', lambda match: '\\%03o' % ord(match[0]), str(mountpoint))
    matches = []
    for line in mountinfo.splitlines():
        mount, separator, filesystem = line.partition(' - ')
        fields, details = mount.split(), filesystem.split()
        if separator and len(fields) >= 6 and len(details) == 3 and fields[4] == encoded:
            matches.append((fields[0], fields[3], set(fields[5].split(',')), *details))
    if len(matches) > 1:
        raise r.ReleaseError('stacked AppImage mounts refused')
    return matches[0] if matches else None


def _owned_fuse(snapshot, name):
    if snapshot is None:
        return False
    _, root, _, kind, source, superblock = snapshot
    return (root == '/' and kind == 'fuse.squashfuse' and source == name
            and f'user_id={os.getuid()}' in superblock.split(','))


@contextmanager
def mount_appimage(release):
    """Mount only verified SquashFS bytes using a foreground host-owned daemon."""
    mount_tool, unmount_tool = _tool('squashfuse'), _tool('fusermount3')
    if not Path('/dev/fuse').is_char_device() or not os.access('/dev/fuse', os.R_OK | os.W_OK):
        raise r.ReleaseError('managed AppImage FUSE requires accessible /dev/fuse')
    source = _appimage_package(release)
    mountinfo = Path('/proc/self/mountinfo')
    with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as archive:
        descriptor = archive.fileno()
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise r.ReleaseError('managed AppImage must be a regular archive')
        if hashlib.file_digest(archive, 'sha256').hexdigest() != release['entry']['package']['sha256']:
            raise r.ReleaseError('AppImage package changed')
        snapshot = os.fstat(descriptor)
        fd_path = Path(f'/proc/self/fd/{descriptor}')
        offset = squash_offset(fd_path)
        # Use explicit cleanup: TemporaryDirectory must never recurse into a
        # mounted image, even when mounting or unmounting fails.
        mountpoint = Path(tempfile.mkdtemp(prefix='cage-appimage-fuse-'))
        name = 'cage-' + uuid4().hex
        daemon = None
        mounted_id = None
        try:
            options = f'ro,nosuid,nodev,auto_unmount,subtype=squashfuse,fsname={name},offset={offset}'
            # libfuse's unmount helper follows the daemon. Bind the foreground
            # daemon to this launcher even when Python cannot run finally.
            guardian = (
                'import ctypes, os, signal, sys\n'
                'if ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0) or os.getppid() != int(sys.argv[1]):\n'
                '    raise SystemExit(1)\n'
                'os.execv(sys.argv[2], sys.argv[2:])\n'
            )
            daemon = subprocess.Popen([sys.executable, '-I', '-c', guardian, str(os.getpid()),
                                       mount_tool, '-f', '-o', options, str(fd_path), str(mountpoint)],
                                      pass_fds=(descriptor,), stdin=subprocess.DEVNULL, start_new_session=True)
            deadline = time.monotonic() + 15
            while True:
                if daemon.poll() is not None:
                    raise r.ReleaseError('squashfuse exited before managed mount readiness')
                current = _mount_snapshot(mountpoint, mountinfo.read_text())
                if current is not None:
                    if (not _owned_fuse(current, name) or not {'ro', 'nosuid', 'nodev'} <= current[2]
                            or {'allow_other', 'allow_root'} & set(current[5].split(','))):
                        raise r.ReleaseError('unexpected AppImage FUSE mount identity or permissions')
                    mounted_id = current[0]
                    break
                if time.monotonic() >= deadline:
                    raise r.ReleaseError('squashfuse did not mount the AppImage')
                time.sleep(0.05)
            private = _appimage_metadata(release, mountpoint)
            archive.seek(0)
            if (hashlib.file_digest(archive, 'sha256').hexdigest() != release['entry']['package']['sha256']
                    or os.fstat(descriptor).st_ctime_ns != snapshot.st_ctime_ns):
                raise r.ReleaseError('AppImage package changed during mount')
            yield mountpoint, private
        finally:
            try:
                current = _mount_snapshot(mountpoint, mountinfo.read_text())
                if _owned_fuse(current, name) and mounted_id in (None, current[0]):
                    unmount = subprocess.run([unmount_tool, '-u', str(mountpoint)], timeout=10)
                    if unmount.returncode and _mount_snapshot(mountpoint, mountinfo.read_text()) == current:
                        r.command([unmount_tool, '-uz', str(mountpoint)], timeout=10)
            finally:
                if daemon is not None and daemon.poll() is None:
                    daemon.terminate()
                    try:
                        daemon.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        daemon.kill()
                        daemon.wait()
                if _mount_snapshot(mountpoint, mountinfo.read_text()) is not None:
                    raise r.ReleaseError('AppImage mount retained at ' + str(mountpoint))
                mountpoint.rmdir()


@contextmanager
def _managed_sigterm():
    """Unwind the mount after the confined command stops on SIGTERM."""
    def interrupt(signum, frame):
        raise SystemExit(128 + signum)

    previous = signal.signal(signal.SIGTERM, interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _write(path, value):
    from runtime.desktop_launch import _write_state_record
    _write_state_record(path,value)


def verify_transform(source, prepared, manifest):
    """Check that only the reserved PT_INTERP bytes changed in each native ELF."""
    for item in manifest['files']:
        relative=Path(item['path']);before=Path(source)/relative;after=Path(prepared)/relative
        raw=bytearray(after.read_bytes())
        if item['interpreter']:
            slot=interpreter_slot(before)
            if not slot:raise r.ReleaseError('missing reserved interpreter')
            start,size=slot
            expected=os.fsencode(Path('/app')/manifest['loader'])+b'\0'
            if bytes(raw[start:start+size]) != expected.ljust(size,b'\0'):
                raise r.ReleaseError('unpermitted private interpreter transformation')
            raw[start:start+size]=os.fsencode(INTERPRETER_PLACEHOLDER)+b'\0'
        if hashlib.sha256(raw).hexdigest()!=item['sha256']:
            raise r.ReleaseError('prepared ELF changed outside its permitted interpreter slot')


def seccomp_fd():
    """Host-generated syscall filter passed to Bubblewrap, never artifact BPF."""
    library=ctypes.util.find_library('seccomp')
    if not library:raise r.ReleaseError('host libseccomp unavailable')
    lib=ctypes.CDLL(library,use_errno=True)
    lib.seccomp_init.argtypes=[ctypes.c_uint32];lib.seccomp_init.restype=ctypes.c_void_p
    lib.seccomp_syscall_resolve_name.argtypes=[ctypes.c_char_p];lib.seccomp_syscall_resolve_name.restype=ctypes.c_int
    lib.seccomp_rule_add.argtypes=[ctypes.c_void_p,ctypes.c_uint32,ctypes.c_int,ctypes.c_uint]
    lib.seccomp_export_bpf.argtypes=[ctypes.c_void_p,ctypes.c_int]
    lib.seccomp_release.argtypes=[ctypes.c_void_p]
    context=lib.seccomp_init(0x7fff0000)
    if not context:raise r.ReleaseError('cannot initialize syscall baseline')
    output=tempfile.TemporaryFile()
    try:
        for name in BLOCKED_SYSCALLS:
            number=lib.seccomp_syscall_resolve_name(name.encode())
            if number>=0 and lib.seccomp_rule_add(context,0x50001,number,0)!=0:raise r.ReleaseError('cannot build syscall baseline')
        if lib.seccomp_export_bpf(context,output.fileno())!=0:raise r.ReleaseError('cannot export syscall baseline')
        output.seek(0)
        return output
    except BaseException:
        output.close();raise
    finally:lib.seccomp_release(context)


def environment(release, effective):
    return {**effective.get('graphics', {}), 'CAGE_MANAGED_V1':'1','CAGE_POLICY_DIGEST':effective['digest'],
            'CAGE_WINE_DRIVES':json.dumps({x['wineDrive']:x['host'] for x in effective['paths'] if x['granted'] and x['wineDrive']},sort_keys=True),
            'CAGE_EXPECTED_FILES':json.dumps([{'path':x['host'],'device':x['device'],'inode':x['inode']} for x in effective['paths'] if x['granted'] and 'inode' in x]
                                           +(effective.get('native') or {}).get('mountIdentities',[]),sort_keys=True),
            'CAGE_EXPECTED_FLATPAK_COMMIT':release['entry'].get('flatpakCommit','')}


def verify_display_socket(display):
    if display.get('backend') == 'wayland':
        info=Path(display['socket']).lstat()
        if (info.st_dev,info.st_ino)!=(display['device'],display['inode']):
            raise r.ReleaseError('compositor socket changed after inspection; reinspect')


def bubblewrap_args(release, appdir, prepared, root, effective, filter_fd, files=(), action=None):
    plan=release['entry']['plan'];app=plan['desktop']['id'];home=Path.home();data=Path(os.environ.get('XDG_DATA_HOME',home/'.local/share'))
    args=[_tool('bwrap'),'--die-with-parent','--new-session','--unshare-user','--unshare-pid','--unshare-ipc','--unshare-uts',
          '--cap-drop','ALL','--clearenv','--proc','/proc','--tmpfs','/tmp','--tmpfs','/run',
          '--dir',str(home),'--dir',str(data),'--ro-bind',str(appdir),'/app','--ro-bind',str(prepared),'/run/cage/native',
          '--bind',str(root),str(data/'cage/appimage'/app),'--seccomp',str(filter_fd),'--chdir',str(home)]
    if not policy.grants(effective['capabilities'],'network'):args+=['--unshare-net']
    if policy.all_devices(effective['capabilities']):
        args+=['--dev-bind','/dev','/dev','--tmpfs','/dev/shm']
        for source in ('/sys','/run/udev'):
            if not Path(source).is_dir():raise r.ReleaseError('required live device enumeration metadata unavailable: '+source)
            args+=['--ro-bind',source,source]
    else:
        from runtime.launcher import is_render_node_path
        args+=['--dev','/dev']
        for node in effective.get('renderNodes', []):
            if not is_render_node_path(node):
                raise r.ReleaseError('invalid render node')
            args+=['--dev-bind',node,node]
    for source in ('/etc/resolv.conf','/etc/hosts','/etc/nsswitch.conf','/etc/ssl/certs','/etc/localtime'):
        if Path(source).exists():args+=['--ro-bind',source,source]
    # No host passwd/group/NSS modules, bus sockets, home, Cage ledger or caches.
    for entry in effective['paths']:
        if entry['granted']:args += ['--ro-bind' if entry['access']=='read-only' else '--bind',entry['host'],entry['host']]
    env={'HOME':str(home),'XDG_DATA_HOME':str(data),'XDG_CONFIG_HOME':str(root/'home/config'),
         'XDG_CACHE_HOME':str(root/'home/cache'),'PATH':'/run/cage/native/usr/wine/bin',
         'USER':os.environ.get('USER','cage'),'LANG':os.environ.get('LANG','C.UTF-8'),
         'LC_CTYPE':'C.UTF-8','LOCPATH':'/run/cage/native/usr/lib/cage-native/locale',**environment(release,effective)}
    if effective['display']:
        display=effective['display'];verify_display_socket(display)
        if display.get('backend') == 'wayland':
            args+=['--perms','0700','--dir','/run/cage/wayland','--ro-bind',display['socket'],'/run/cage/wayland/wayland-0']
            env.update(XDG_RUNTIME_DIR='/run/cage/wayland',WAYLAND_DISPLAY='wayland-0')
        else:
            args+=['--ro-bind',display['socket'],display['socket'],'--ro-bind',display['authority'],'/run/cage/Xauthority']
            env.update(DISPLAY=display['display'],XAUTHORITY='/run/cage/Xauthority')
    for name,value in env.items():args+=['--setenv',name,value]
    args+=['/run/cage/native/usr/python/bin/python3','-I','/app/usr/libexec/desktop_launch.py','/app/usr/share/cage/'+app+'/desktop.json']
    if action:args+=['--cage-'+action]
    return args+['--',*map(str,files)]


def container_args(record, release, effective, files=(), action=None, *, seccomp_profile=None):
    if seccomp_profile is None:raise r.ReleaseError('host-generated OCI syscall profile required')
    engine=_tool('podman')
    info=json.loads(r.command([engine,'--remote=false','info','--format=json'],capture_output=True,text=True).stdout)
    if not info.get('host',{}).get('security',{}).get('rootless') or info['host'].get('ociRuntime',{}).get('name')!='crun':
        raise r.ReleaseError('v1 OCI requires local rootless Podman/crun')
    if os.environ.get('CONTAINER_HOST') or os.environ.get('CONTAINER_CONNECTION'):
        raise r.ReleaseError('remote container resources remain unsupported')
    state=Path(record['stateDirectory']);(state/'home').mkdir(parents=True,exist_ok=True)
    args=[engine,'--remote=false','run','--rm','--pull=never','--userns=keep-id','--user',f'{os.getuid()}:{os.getgid()}',
          '--group-add=keep-groups','--cap-drop=ALL','--security-opt=no-new-privileges','--read-only',
          '--security-opt=seccomp='+str(seccomp_profile),
          '--ipc=private','--pid=private','--uts=private','--network='+('host' if policy.grants(effective['capabilities'],'network') else 'none'),
          '--tmpfs=/tmp:rw,nosuid,nodev','--tmpfs=/run:rw,nosuid,nodev','--tmpfs=/var/tmp:rw,nosuid,nodev',
          '--mount=type=bind,source='+str(state)+',destination=/var/lib/cage/state',
          '-e','PUID='+str(os.getuid()),'-e','PGID='+str(os.getgid()),'-e','CAGE_SESSION_MODE=desktop']
    if policy.all_devices(effective['capabilities']):
        args+=['--mount=type=bind,source=/dev,destination=/dev','--tmpfs=/dev/shm:rw,nosuid,nodev,notmpcopyup']
        if not Path('/run/udev').is_dir():raise r.ReleaseError('required host udev enumeration metadata unavailable')
        args+=['--mount=type=bind,source=/run/udev,destination=/run/udev,ro=true']
    else:
        from runtime.launcher import device_args
        args += device_args(effective.get('renderNodes', []))
    for entry in effective['paths']:
        if entry['granted']:
            if any(c in entry['host'] for c in (',',':')):raise r.ReleaseError('container mount path cannot safely represent delimiters')
            args+=['--mount=type=bind,source='+entry['host']+',destination='+entry['host']+(',ro=true' if entry['access']=='read-only' else '')]
    env=environment(release,effective)
    if effective['display']:
        display=effective['display'];verify_display_socket(display)
        if display.get('backend') == 'wayland':
            directory='/tmp/cage-runtime-'+str(os.getuid())
            # Podman applies U to this new tmpfs as the selected container user;
            # raw uid/gid tmpfs options are rejected by supported Podman 4.9.
            args+=['--mount=type=tmpfs,destination='+directory+',tmpfs-mode=0700,U=true,nosuid,nodev,notmpcopyup',
                   '--mount=type=bind,source='+display['socket']+',destination='+directory+'/wayland-0,ro=true']
            env.update(WAYLAND_DISPLAY='wayland-0',CAGE_WINE_GRAPHICS='wayland')
        else:
            args+=['--mount=type=bind,source='+display['socket']+',destination='+display['socket']+',ro=true',
            '--mount=type=bind,source='+display['authority']+',destination=/tmp/cage-xauthority,ro=true']
        # XCB's FamilyLocal cookie lookup uses gethostname(). Keep that name
        # in a private UTS namespace; no host networking or UTS sharing is needed.
            args+=['--hostname='+os.uname().nodename]
            env.update(DISPLAY=display['display'],XAUTHORITY='/tmp/cage-xauthority')
    for name,value in env.items():args+=['-e',name+'='+value]
    args+=[release['entry']['imageId']]
    if action:args+=['--cage-'+action]
    return args+['--',*map(str,files)]


def prepare_graphics(effective, kind):
    from runtime.desktop_launch import renderer_mode
    from runtime.launcher import render_nodes
    plan = effective['capabilities']
    gpu = policy.gpu_grant(plan)
    requested = plan['contract']['execution'].get('renderer')
    if requested is None:
        if 'CAGE_RENDERER' in os.environ:
            raise r.ReleaseError('renderer override requires an opted-in recipe')
        return
    mode = renderer_mode(os.environ.get('CAGE_RENDERER', requested))
    allowed = bool(gpu)
    if kind == 'flatpak':
        devices = effective['native']['policy'].get('Context', {}).get('devices', '')
        allowed = allowed and 'dri' in devices.split(';')
    else:
        # A required device is a separate contract even for software GL.
        effective['renderNodes'] = render_nodes() if gpu and (gpu['required'] or mode != 'software') else []
        allowed = bool(effective['renderNodes'])
    if gpu and gpu['required'] and not allowed:
        raise r.ReleaseError('required GPU grant unavailable')
    if not allowed and mode == 'hardware':
        raise r.ReleaseError('hardware rendering requires a granted and accessible GPU')
    effective['graphics'] = {'CAGE_RENDERER': mode, 'CAGE_GPU_ALLOWED': '1' if allowed else '0'}
    if os.environ.get('CAGE_GRAPHICS_DIAGNOSTICS') == '1':
        effective['graphics']['CAGE_GRAPHICS_DIAGNOSTICS'] = '1'


def launch(record, release, folder, root, *, files=(), action=None, accepted=None, appimage_mode='extract'):
    if appimage_mode != 'extract' and (appimage_mode != 'fuse' or release['entry']['format'] != 'appimage'):
        raise r.ReleaseError('managed FUSE selection requires an AppImage')
    effective=policy.prepare(release,root,accepted=accepted,create=True)
    kind=release['entry']['format'];app=release['manifest']['application']['id']
    if action != 'state-info':
        prepare_graphics(effective, kind)
    for name in files:
        path=Path(name).resolve()
        if not any(x['granted'] and (path==Path(x['host']) or Path(x['host']) in path.parents) for x in effective['paths']):
            raise r.ReleaseError('document is outside approved filesystem grants')
    if kind=='flatpak':
        from artifact.updates import _ref
        from runtime import capability_guard
        env=environment(release,effective)
        # The native runtime's isolated Python evaluates host Cage's guard
        # before importing any /app code. A publisher cannot replace this guard
        # in its artifact to hide a concurrent Flatseal permission change.
        code=Path(capability_guard.__file__).read_text()+'\ncheck(json.loads('+repr(json.dumps(release['entry']['plan']))+'))\n'
        code+='import runpy, sys\nsys.argv = '+repr(['/app/libexec/cage-desktop-launch.py','/app/share/cage/'+app+'/desktop.json',
                *(['--cage-'+action] if action else []),'--',*map(str,files)])+'\nrunpy.run_path(sys.argv[0], run_name="__main__")\n'
        display=effective['display']
        if display:verify_display_socket(display)
        args=['flatpak','run','--user','--commit='+release['entry']['flatpakCommit'],'--runtime-commit='+release['entry']['plan']['target']['platformCommit'],
              '--command=/usr/bin/python3',*['--env='+k+'='+v for k,v in env.items()],_ref({'plan':release['entry']['plan']}),'-I','-c',code]
        return r.command(args,stdin=subprocess.DEVNULL)
    if kind=='oci':
        with tempfile.TemporaryDirectory(prefix='cage-seccomp-') as directory:
            profile=Path(directory)/'profile.json';profile.write_text(json.dumps(oci_seccomp(),sort_keys=True))
            return r.command(container_args(record,release,effective,files,action,seccomp_profile=profile),stdin=subprocess.DEVNULL)
    if release['entry']['plan'].get('materializerABI')!=MATERIALIZER_ABI:raise r.ReleaseError('unsupported materializer ABI')
    if appimage_mode == 'fuse':
        payload = mount_appimage(release)
    else:
        appdir = import_appimage(release, folder)
        payload = nullcontext((appdir, _appimage_metadata(release, appdir)))
    with (_managed_sigterm() if appimage_mode == 'fuse' else nullcontext()), payload as (appdir, private), \
            tempfile.TemporaryDirectory(prefix='cage-native-') as temporary, seccomp_fd() as filter_file:
        prepared=Path(temporary)
        materialize(appdir,prepared,private,namespace_root='/app')
        verify_transform(appdir,prepared,private)
        state=state_root(record,release);state.mkdir(mode=0o700,parents=True,exist_ok=True)
        return r.command(bubblewrap_args(release,appdir,prepared,state,effective,filter_file.fileno(),files,action),pass_fds=(filter_file.fileno(),),stdin=subprocess.DEVNULL)
