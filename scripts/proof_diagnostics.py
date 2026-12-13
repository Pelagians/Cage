"""Failure-only ownership, shutdown and storage diagnostics for Wine proofs."""
from contextlib import contextmanager
from pathlib import Path
import fcntl
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from runtime.desktop_launch import (inventory_tree, _read_generations, lifecycle_lock,
                                    digest_json, plan_identity, prepare_generation)
spec = importlib.util.spec_from_file_location('gui', ROOT / 'scripts/test-flatpak.py')
gui = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gui)


def proof_container_processes(container_state):
    """Resolve host PIDs only after matching this proof's private state mount."""
    matched = []; pids = []
    containers = subprocess.check_output(
        ['podman', 'ps', '--all', '--filter', 'volume=/var/lib/cage/state', '--format', '{{.ID}}'],
        text=True, timeout=10).splitlines()
    for container in containers:
        details = json.loads(subprocess.check_output(['podman', 'inspect', container], text=True, timeout=10))[0]
        if not any(mount.get('Source') == str(container_state) and mount.get('Destination') == '/var/lib/cage/state'
                   for mount in details.get('Mounts', [])):continue
        state = details.get('State', {})
        matched.append({'id': container, 'state': state})
        for key in ('Pid', 'ConmonPid'):
            pid = state.get(key)
            if isinstance(pid, int) and pid > 0:pids.append(pid)
        if state.get('Running', True):
            output = subprocess.check_output(['podman', 'top', container, 'hpid'], text=True, timeout=10)
            pids.extend(int(pid.strip()) for pid in output.splitlines() if pid.strip().isdigit())
    return matched, sorted(set(pids))


@contextmanager
def shutdown_trace(destination, executable, container_state, *, capture_kill=False, launcher=None):
    """Opt-in CI observer: attach after save, detach before failure diagnostics.

    Trace the owned Wine processes, not the Podman client (which proxies signals).
    No runtime image, application environment or exit status is changed.
    """
    if os.environ.get('CAGE_TEST_TRACE_SHUTDOWN') != '1':
        yield
        return
    if os.environ.get('GITHUB_ACTIONS') != 'true' or container_state is None or not shutil.which('strace'):
        raise RuntimeError('shutdown tracing requires CI, strace and a private container state mount')
    containers, pids = proof_container_processes(container_state)
    targets = []; names = set(); owned = []
    for pid in pids:
        try:
            root = Path('/proc') / str(pid)
            name = (root / 'comm').read_text().strip().casefold()
            status = (root / 'status').read_text()
        except OSError:continue
        # strace prefixes use host PIDs, but kill()/tgkill() arguments use the
        # traced container's PID namespace. Retain both to identify the victim.
        namespace_pids = next((list(map(int, line.split()[1:])) for line in status.splitlines()
                               if line.startswith('NSpid:')), [])
        owned.append({'hostPid': pid, 'comm': name, 'namespacePids': namespace_pids})
        if name in {Path(executable).name[:15].casefold(), 'wineserver', 'wineserver64'}:
            # A nonzero exit can remove /proc before failure collection. Retain
            # the mapping needed to resolve syscall IPs from this exact process.
            owned[-1]['maps'] = (root / 'maps').read_text()[:1024 * 1024]
            owned[-1]['startTime'] = (root / 'stat').read_text().rsplit(')', 1)[1].split()[19]
            targets.append(pid); names.add(name)
    if (len(containers) != 1 or Path(executable).name[:15].casefold() not in names
            or not names.intersection({'wineserver', 'wineserver64'})):
        raise RuntimeError('cannot identify this proof application and Wine server for shutdown tracing')
    record = {'container': containers[0]['id'], 'targets': targets, 'processes': owned, 'ownerUid': os.getuid()}
    command = ['sudo', '-n', 'strace', '-f', '-ttt', '-T', '-i', '-e', 'trace=%process,%signal,%desc,%memory,futex',
               '-o', str(destination.with_suffix('.log')), *[arg for pid in targets for arg in ('-p', str(pid))]]
    if capture_kill:
        if os.uname().machine != 'aarch64':raise RuntimeError('native sampling requires ARM CI')
        applications = [p for p in owned if p['comm'] == Path(executable).name[:15].casefold()]
        servers = [p for p in owned if p['comm'] in ('wineserver', 'wineserver64')]
        if len(applications) != 1 or len(servers) != 1:raise RuntimeError('native capture requires one application and Wine server')
        record.update(diagnosticOnly=True, observerChangesTiming=True)
        attached_file = destination.with_name(destination.name + '-attached')
        command = ['sudo', '-n', 'env', 'GITHUB_ACTIONS=true', sys.executable,
                   str(ROOT / 'scripts/capture-owned-shutdown.py'),
                   str(destination.with_suffix('.json')), executable, str(destination)]
    destination.with_suffix('.json').write_text(json.dumps(record, indent=2) + '\n')
    with destination.with_name(destination.name + '-attach.log').open('w') as output:
        trace = subprocess.Popen(command,
                                 stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            def attached():
                if trace.poll() is not None:raise RuntimeError('shutdown tracer exited before attachment')
                for pid in targets:
                    status = (Path('/proc') / str(pid) / 'status').read_text()
                    if '\nTracerPid:\t0\n' in '\n' + status:return False
                return not capture_kill or attached_file.exists()
            gui.wait_for(attached, 'shutdown tracer attached to private Wine processes', seconds=25 if capture_kill else 10)
            yield
        finally:
            if capture_kill:
                destination.with_name(destination.name + '-outcome.json').write_text(json.dumps(
                    {'exitCode': launcher.poll() if launcher is not None else None}) + '\n')
            # The new process group contains only diagnostic tools. Attached Wine
            # processes retain their own groups; SIGINT detaches the observer.
            if trace.poll() is None:
                result = subprocess.run(['sudo', '-n', 'kill', '-INT', '--', '-' + str(trace.pid)],
                                        capture_output=True, timeout=10)
                if result.returncode and trace.poll() is None:
                    raise RuntimeError('could not detach the private shutdown tracer')
                trace.wait(timeout=45 if capture_kill else 10)


def proof_lock_processes(state):
    """Find this private proof's detached lease holders without reading environments."""
    state = Path(state); lock = state / 'launch.lock'
    if state.is_symlink() or lock.is_symlink():
        raise RuntimeError('proof lifecycle lock must not be linked')
    identity = lock.lstat()
    if not stat.S_ISREG(identity.st_mode) or identity.st_uid != os.getuid():
        raise RuntimeError('proof lifecycle lock must be an owned regular file')
    found = []
    for root in Path('/proc').iterdir():
        if not root.name.isdigit():continue
        try:
            if root.stat().st_uid != os.getuid():continue
            for descriptor in (root / 'fd').iterdir():
                try:info = descriptor.stat()
                except OSError:continue
                if (info.st_dev, info.st_ino) == (identity.st_dev, identity.st_ino):
                    found.append(int(root.name)); break
        except OSError:continue
    return sorted(found)


def shutdown_diagnostics(process, destination, executable, *, container_state=None, lock_state=None, kernel=False):
    """Inspect this failed proof, including reparented processes in its container."""
    if kernel and os.environ.get('GITHUB_ACTIONS') == 'true':
        try:
            result = subprocess.run(['sudo', '-n', 'dmesg', '--color=never', '--ctime'],
                                    capture_output=True, text=True, timeout=10, check=False)
            destination.with_name(destination.name + '-kernel.log').write_text((result.stdout + result.stderr)[-256 * 1024:])
        except (OSError, subprocess.TimeoutExpired) as exc:
            destination.with_name(destination.name + '-kernel.log').write_text(str(exc))
        memory = {}
        for name in ('memory.events', 'memory.current', 'memory.peak'):
            try:memory[name] = (Path('/sys/fs/cgroup') / name).read_text()[:4096]
            except OSError as exc:memory[name] = str(exc)
        destination.with_name(destination.name + '-memory.json').write_text(json.dumps(memory, indent=2) + '\n')
    # Menu launchers can already be gone at the idle gate. Do not inspect a
    # recycled launcher PID; detached Wine is resolved by the private lock.
    pending = [process.pid] if not hasattr(process, 'poll') or process.poll() is None else []
    seen = set(); records = []; matched_containers = []
    if lock_state is not None:
        holders = proof_lock_processes(lock_state)
        destination.with_name(destination.name + '-lock.json').write_text(json.dumps(
            {'state': str(lock_state), 'processes': holders}, indent=2) + '\n')
        pending.extend(holders)
    if container_state is not None:
        # Rootless conmon/Wine need not remain descendants of the release CLI.
        # Match the unique private proof mount, then verify the mount explicitly.
        try:
            matched_containers, pids = proof_container_processes(container_state)
            pending.extend(pids)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            destination.with_name(destination.name + '-container-error.log').write_text(str(exc))
        destination.with_name(destination.name + '-containers.json').write_text(json.dumps(matched_containers, indent=2) + '\n')
    while pending and len(seen) < 128:
        pid = pending.pop()
        if pid in seen:continue
        seen.add(pid); root = Path('/proc') / str(pid)
        record = {'pid': pid}
        for name in ('comm', 'status', 'wchan', 'syscall', 'maps', 'cmdline'):
            try:record[name] = (root / name).read_text()[:(1024 if name == 'maps' else 128) * 1024]
            except OSError as exc:record[name] = str(exc)
        threads = []
        try:
            for thread in list((root / 'task').iterdir())[:256]:
                entry = {'tid': thread.name}
                for name in ('comm', 'wchan', 'syscall', 'stack'):
                    try:entry[name] = (thread / name).read_text()[:4096]
                    except OSError as exc:entry[name] = str(exc)
                threads.append(entry)
                try:pending.extend(map(int, (thread / 'children').read_text().split()))
                except OSError:pass
        except OSError:pass
        record['threads'] = threads; records.append(record)
    destination.with_suffix('.json').write_text(json.dumps(records, indent=2) + '\n')
    if os.environ.get('CAGE_TEST_HOST_DIAGNOSTICS') == '1':
        # The clean AppImage consumer has no debugger or ptrace capability.
        # Ask its host observer only after the unchanged shutdown gate failed.
        request = destination.with_name(destination.name + '-host-request.json')
        targets = []
        for record in records:
            if record.get('comm', '').strip().casefold() != Path(executable).name[:15].casefold():continue
            try:
                start = (Path('/proc') / str(record['pid']) / 'stat').read_text().rsplit(')', 1)[1].split()[19]
                targets.append({'pid': record['pid'], 'startTime': start})
            except OSError:pass
        staged = request.with_suffix('.tmp')
        staged.write_text(json.dumps({'executable': executable, 'targets': targets}) + '\n')
        staged.replace(request)
        deadline = time.monotonic() + 60
        while not request.with_suffix('.done').exists() and time.monotonic() < deadline:time.sleep(.2)
    # CI-only debugger, no auto-loaded scripts or network symbol fetching.
    # Attaching is diagnostic after failure; it cannot turn the trial into a pass.
    if os.environ.get('GITHUB_ACTIONS') == 'true' and shutil.which('gdb'):
        for record in records:
            application_process = record.get('comm', '').strip().casefold() == Path(executable).name[:15].casefold()
            client_process = (record['pid'] != process.pid and record.get('comm', '').strip() == 'podman'
                              and 'PPid:\t' + str(process.pid) in record.get('status', '').splitlines())
            if not application_process and not client_process:continue
            commands = ['info registers', 'x/256gx $sp', 'thread apply all bt']
            if application_process and '/aarch64-unix/ntdll.so' in record.get('maps', ''):
                # Pinned Wine 11.20: TEB+0x378 holds its 0x330-byte syscall
                # frame (signal_arm64.c). Native unwinding stops at this frame;
                # retain saved Windows registers/SP and bounded stack/lock words.
                # Read only after failure, while attached to this proof's PID.
                commands += ['set $cage_frame = *(unsigned long long*)($x18+0x378)',
                             'x/102gx $cage_frame',
                             'x/512gx *(unsigned long long*)($cage_frame+0xf8)',
                             'x/128gx *(unsigned long long*)($cage_frame+0xe8)',
                             'x/16gx *(unsigned long long*)($cage_frame+0x98)',
                             'x/16gx *(unsigned long long*)($cage_frame+0xa0)',
                             'x/8hx *(unsigned long long*)($cage_frame+0xa8)']
            commands.append('detach')
            with destination.with_name(destination.name + '-' + str(record['pid']) + '.log').open('w') as output:
                try:
                    subprocess.run(['sudo', '-n', 'gdb', '--batch', '--nx', '--nh',
                                    '-iex', 'set auto-load off', '-iex', 'set debuginfod enabled off',
                                    '-iex', 'set sysroot /proc/' + str(record['pid']) + '/root',
                                    '-p', str(record['pid']), '-ex', 'set pagination off',
                                    *[arg for command in commands for arg in ('-ex', command)]],
                                   stdout=output, stderr=subprocess.STDOUT, timeout=30, check=False)
                except (OSError, subprocess.TimeoutExpired) as exc:output.write(str(exc) + '\n')
            # Native unwinding cannot cross Wine's syscall/ARM64EC frames.
            # Ask the already packaged debugger for Windows frames, inside the
            # failed Flatpak's namespaces and prefix. Never inspect another app.
            if application_process and shutil.which('flatpak') and '/app/' in record.get('maps', ''):
                try:
                    values = (Path('/proc') / str(record['pid']) / 'environ').read_bytes().split(b'\0')
                    prefix = next(v.decode() for v in values if v.startswith(b'WINEPREFIX='))
                    command = ['flatpak', 'enter', str(record['pid']), '/usr/bin/env', prefix,
                               'WINEDEBUG=-all', '/app/bin/wine', 'winedbg', '--command']
                    listing = subprocess.run([*command, 'info proc\nquit'], capture_output=True, text=True, timeout=20)
                    import re
                    target = re.search(r'(?mi)^\s*(?:=>)?\s*([0-9a-f]+)\s+.*' + re.escape(Path(executable).stem), listing.stdout)
                    output_path = destination.with_name(destination.name + '-windows.log')
                    with output_path.open('w') as output:
                        output.write(listing.stdout + listing.stderr); output.flush()
                        if target:
                            subprocess.run([*command, 'bt\ninfo threads\ndetach\nquit', str(int(target[1], 16))],
                                           stdout=output, stderr=subprocess.STDOUT, timeout=30)
                except (OSError, StopIteration, subprocess.TimeoutExpired) as exc:
                    destination.with_name(destination.name + '-windows-error.log').write_text(str(exc))


def wait_for_idle(process, state, destination, executable, *, container_state=None):
    last_error = None
    def idle():
        nonlocal last_error
        try:
            with lifecycle_lock(state):return True
        except Exception as exc:
            last_error = str(exc)
            return False
    try:
        gui.wait_for(idle, 'Wine stopped and state committed', seconds=60)
    except Exception:
        destination.with_name(destination.name + '-error.json').write_text(json.dumps(
            {'lastLockError': last_error}, indent=2) + '\n')
        try:
            shutdown_diagnostics(process, destination, executable, container_state=container_state,
                                 lock_state=state, kernel=True)
        except Exception as exc:
            destination.with_name(destination.name + '-diagnostic-error.log').write_text(str(exc))
        raise


def prepare_repair_source_fixture(bundle, state, plan, app_id, set_settings):
    """Create a declared test recovery source; never execute/qualify the old runtime."""
    bundle = Path(bundle); seed = bundle / 'prefix'
    inventory = inventory_tree(seed)
    if digest_json(inventory) != plan['seedDigest']:
        raise RuntimeError('original producer seed differs from the exported source plan')
    if plan['desktop']['id'] != app_id:
        raise RuntimeError('original producer application differs from the recovery fixture')
    if plan.get('sourceManifestDigest') and digest_json(json.loads(
            (bundle / 'manifest.cage.json').read_text())) != plan['sourceManifestDigest']:
        raise RuntimeError('original producer manifest differs from the exported source plan')
    with lifecycle_lock(state):
        if _read_generations(state) is not None:
            raise RuntimeError('recovery fixture requires fresh private state; existing state retained')
        prefix, pending = prepare_generation(seed, inventory, state, plan_identity(plan), plan, 'launch')
        assert pending is None
        set_settings(prefix)
    assert inventory_tree(seed) == inventory, 'original producer seed changed'
    return {'schemaVersion': 'cage.repair-source-fixture/v1', 'identity': plan_identity(plan),
            'seedDigest': plan['seedDigest'], 'originalRuntimeExecuted': False}
