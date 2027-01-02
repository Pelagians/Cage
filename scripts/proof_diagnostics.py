"""Desktop proof launchers, process ownership and failure diagnostics."""
from contextlib import contextmanager
from pathlib import Path
import xml.etree.ElementTree as ET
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

APP = "io.github.Pelagians.Cage.NotepadPlusPlus"


def command(*argv):
    return subprocess.check_output(argv, text=True, timeout=30).strip()


def wait_for(function, description, seconds=120):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            result = function()
            if result:
                return result
        except (OSError, subprocess.SubprocessError) as exc:
            if getattr(exc, "retain_work", False):
                raise
        time.sleep(0.5)
    raise AssertionError("timed out: " + description)


def window():
    return command("xdotool", "search", "--onlyvisible", "--name", "Notepad\\+\\+").splitlines()[-1]


def focus_editor(handle):
    """Focus the real editor after load, not just the Wine top-level window."""
    command("xdotool", "windowactivate", "--sync", handle)
    wait_for(lambda: command("xdotool", "getactivewindow") == handle, "application activation")
    geometry = dict(line.split("=", 1) for line in
                    command("xdotool", "getwindowgeometry", "--shell", handle).splitlines())
    # The pinned Notepad++ default layout puts the editor in the client center.
    # A top-level activation alone can precede Scintilla's first focus event.
    command("xdotool", "mousemove", "--window", handle,
            str(int(geometry["WIDTH"]) // 2), str(int(geometry["HEIGHT"]) // 2))
    command("xdotool", "click", "--clearmodifiers", "1")


def wait_closed(seconds=30):
    def no_window():
        search = subprocess.run(["xdotool", "search", "--onlyvisible", "--name", "Notepad\\+\\+"],
                                capture_output=True, timeout=10)
        return search.returncode == 1 and not search.stdout
    wait_for(no_window, "application window closed without a save prompt", seconds=seconds)


def close_application():
    command("xdotool", "key", "--clearmodifiers", "alt+F4")
    wait_closed()
    wait_for(lambda: APP not in command("flatpak", "ps", "--columns=application"), "application shutdown", seconds=45)


def focus_document(document, seconds=180, load_seconds=120, *, create=None):
    handle = wait_for(window, "real Notepad++ window", seconds)

    def loaded():
        nonlocal create
        if document.name in command("xdotool", "getwindowname", handle):
            return True
        if create:
            dialog = command("xdotool", "search", "--onlyvisible", "--name", "^Create new file$")
            screenshot(create)
            command("xdotool", "windowactivate", "--sync", dialog.splitlines()[-1])
            command("xdotool", "key", "--clearmodifiers", "alt+y")
            create = None

    wait_for(loaded, f"opened {document.name}", load_seconds)
    focus_editor(handle)
    return handle


def save(document, text, previous="", *, delay=15, seconds=120):
    command("xdotool", "key", "--clearmodifiers", "ctrl+End" if previous else "ctrl+a")
    command("xdotool", "type", "--clearmodifiers", "--delay", str(delay), text)
    command("xdotool", "key", "--clearmodifiers", "Return", "ctrl+s")
    expected = previous + text + "\n"
    wait_for(lambda: document.read_text() == expected, f"exact saved contents of {document.name}", seconds)
    return expected


def editor_config(prefix):
    configs = list(prefix.glob("drive_c/users/*/AppData/Roaming/Notepad++/config.xml"))
    assert len(configs) == 1, f"expected one active Notepad++ user configuration: {configs}"
    return configs[0]


def zoom(config):
    return ET.parse(config).find(".//GUIConfig[@name='ScintillaPrimaryView']").attrib["zoom"]


def zoom_in(menu=None):
    # Pinned 8.8.8 English View menu, independent of Xvfb keypad mappings.
    command("xdotool", "key", "--clearmodifiers", "alt+v")
    keys = ["Home", *(["Down"] * 6), "Right", "Home"]
    if not menu:
        keys.append("Return")
    command("xdotool", "key", "--delay", "80", *keys)
    if menu:
        screenshot(menu)
        command("xdotool", "key", "Return")


@contextmanager
def relaunch(state):
    """Check both the stopped generation and the editor's own persistent setting."""
    config = editor_config(state / "prefix")
    setting = zoom(config)
    assert setting != "0", "GUI zoom change was not persisted"
    ledger = state / "state.json"
    before = ledger.read_bytes()
    yield config, setting, json.loads(before)
    assert ledger.read_bytes() == before, "prefix was reinitialized"
    assert zoom(config) == setting


def save_result(evidence, result):
    from scripts.qualification import save_receipt
    save_receipt(evidence / "functional-test.json", result)
    print(json.dumps(result, indent=2))


def screenshot(path):
    """A missing required screenshot makes the proof incomplete."""
    try:
        subprocess.run(['scrot', str(path)], timeout=15, check=True)
    except (OSError, subprocess.SubprocessError) as exc:
        exc.retain_work = True
        raise


def setup_command(log, command, env):
    """Keep installer diagnostics even when setup exits before GUI launch."""
    with log.open('xb') as output:
        result = subprocess.run(command, env=env, stdout=subprocess.PIPE, stderr=output, timeout=180)
        output.write(result.stdout)
        result.check_returncode()
    return result.stdout.decode()


@contextmanager
def gui_session(evidence, state, *, container_name=None):
    """Keep launcher output, capture failures and reap only our children."""
    children = []

    def spawn(name, command, *, cidfile=None, **kwargs):
        with (evidence / name).open('x') as log:
            process = subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT, **kwargs)
            children.append((process, cidfile))
        return process

    try:
        yield spawn
    except BaseException as failure:
        try:
            subprocess.run(['scrot', str(evidence / 'failure.png')], check=True, timeout=10)
            windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', '.*'],
                                     capture_output=True, text=True, timeout=10)
            titles = {handle: command('xdotool', 'getwindowname', handle) for handle in windows.stdout.splitlines()}
            with (evidence / 'failure-windows.json').open('x') as stream:
                print(json.dumps(titles, indent=2), file=stream)
        except Exception as exc:
            failure.add_note(f'Could not capture desktop diagnostics: {exc}')
        from scripts.qualification import cleanup, save_copy, stop_process
        for process, cidfile in children:
            with cleanup(f'release proof launcher {process.pid}'):
                stop_process(process)
                if cidfile and cidfile.exists():
                    subprocess.run(['podman', 'rm', '--ignore', '--force', '--cidfile', cidfile],
                                   timeout=30, check=True)
        if container_name:
            with cleanup(f'release {container_name}'):
                for _, details in proof_containers(state.parent, container_name):
                    subprocess.run(['podman', 'rm', '--ignore', '--force', details['Id']], timeout=30, check=True)
        for name in ('state.json', 'transaction.json'):
            with cleanup(f'save {name}'):
                from artifact.storage import real_path
                path = real_path(state / name)
                if path.exists():
                    save_copy(path, evidence / ('failure-' + name))
        raise


def proof_containers(container_state, name=None):
    """Identify a private state mount before inspecting or stopping a proof."""
    filters = ['--filter', 'name=' + name] if name else []
    containers = subprocess.check_output(
        ['podman', 'ps', '--all', '--filter', 'volume=/var/lib/cage/state', *filters, '--format', '{{.ID}}'],
        text=True, timeout=10).splitlines()
    for container in containers:
        details = json.loads(subprocess.check_output(['podman', 'inspect', container], text=True, timeout=10))[0]
        if name and details['Name'].lstrip('/') != name:
            continue
        if any(mount.get('Source') == str(container_state) and mount.get('Destination') == '/var/lib/cage/state'
               for mount in details.get('Mounts', [])):
            yield container, details


def proof_container_processes(container_state):
    """Resolve host PIDs only after matching this proof's private state mount."""
    matched = []; pids = []
    for container, details in proof_containers(container_state):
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
            wait_for(attached, 'shutdown tracer attached to private Wine processes', seconds=25 if capture_kill else 10)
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
    from scripts.qualification import process_files
    found = set()
    for descriptor in process_files():
        try:
            if os.path.samestat(identity, descriptor.stat()):
                found.add(int(descriptor.parents[1].name))
        except OSError:
            continue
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
        wait_for(idle, 'Wine stopped and state committed', seconds=60)
    except Exception as failure:
        try:
            destination.with_name(destination.name + '-error.json').write_text(json.dumps(
                {'lastLockError': last_error}, indent=2) + '\n')
            shutdown_diagnostics(process, destination, executable, container_state=container_state,
                                 lock_state=state, kernel=True)
        except Exception as exc:
            failure.retain_work = True
            failure.add_note(f'Could not capture idle diagnostics: {exc}')
            try:
                destination.with_name(destination.name + '-diagnostic-error.log').write_text(str(exc))
            except OSError as error:
                failure.add_note(f'Cannot write diagnostic log: {error}')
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
