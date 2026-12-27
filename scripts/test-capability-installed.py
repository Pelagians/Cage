"""Installed v2 release proof for the disposable runtime-parity application.

Called by test-capability-runtimes.py after actual candidate probes pass. Keys
stay outside uploaded evidence. No installed user application is addressed.
Synthetic device-view evidence never qualifies physical USB or vendor application behavior.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import platform
import shlex
import shutil
import subprocess
import sys

from artifact import authority, permissions, release_install, releases
from artifact.inspection import verify_bundle
from core.manifest import Manifest
from runtime.desktop_launch import copy_file, digest_json, inventory_tree, plan_identity, _read_generations, _write_state_record


def host_identity(kind, wayland):
    info = platform.freedesktop_os_release()
    enabled = Path('/sys/module/apparmor/parameters/enabled').read_text().strip() == 'Y'
    restriction = subprocess.check_output(['sysctl', '-n', 'kernel.apparmor_restrict_unprivileged_userns'], text=True).strip()
    if (platform.machine() != 'x86_64' or info['ID'] != 'ubuntu' or info['VERSION_ID'] != '24.04'
            or os.getuid() == 0 or not enabled or restriction != '1'):
        raise RuntimeError('installed proof requires the native Ubuntu x86_64 AppArmor host')
    if wayland and (not os.environ.get('WAYLAND_DISPLAY') or any(k in os.environ for k in ('DISPLAY','XAUTHORITY'))):
        raise RuntimeError('installed Wayland proof requires Weston and no X11 environment')
    if not wayland and not os.environ.get('DISPLAY'):
        raise RuntimeError('installed X11 proof requires Xvfb')
    tools = {}
    for name in ('flatpak', 'bwrap', *(('podman', 'crun') if kind == 'oci' else ())):
        tools[name] = subprocess.check_output([name, '--version'], text=True).strip()
    return {'bootedNative': True, 'architecture': platform.machine(), 'os': info['ID'], 'version': info['VERSION_ID'],
            'desktop': 'wayland' if wayland else 'x11', 'wine': 'wine-11.0', 'kernel': platform.release(), 'apparmorEnabled': enabled,
            'tools': tools, 'securityPolicy': {'apparmorRestrictUnprivilegedUserns': restriction,
                'namespaceAuthorization': 'scoped test executable; global restriction retained'}}


def bundle_inputs(bundle):
    """Immutable export inputs; build/flatpak is an unused SDK staging tree."""
    result = {}
    for name in ('manifest.cage.json', 'prefix', 'metadata', 'runtime', 'launch', 'linux-root',
                 'build/build-plan.json', 'build/media.py'):
        path = bundle/name
        if path.is_dir():result[name] = inventory_tree(path)
        elif path.exists():result[name] = releases.hash_file(releases.regular(path))
    return result


def revise_fixture_policy(h, bundle):
    from artifact.revisions import record_build
    raw = json.loads((bundle/'manifest.cage.json').read_text())
    raw['permissions']['requests'][0]['reason'] += ' (reviewed policy revision)'
    if 'compatibility' in raw:
        raw['compatibility'].pop('schemaVersion', None)
    manifest = Manifest.from_dict(raw)
    raw = manifest.to_dict()
    h.write(bundle/'manifest.cage.json', raw)
    receipt = bundle/'metadata/desktop-build.json'
    if receipt.exists():
        value = json.loads(receipt.read_text()); value['manifestDigest'] = digest_json(raw); h.write(receipt, value)
    # The seed is unchanged, but the producer has changed a recipe input.
    # Issue a revision for the copied fixture using the ordinary build counter.
    path = bundle/'metadata/provenance.json'
    provenance = json.loads(path.read_text())
    baseline = provenance.pop('appBuild')
    h.write(path, provenance)
    revision = record_build(bundle, manifest)
    assert revision['appRevision'] == baseline['appRevision'] + 1


def policy_variant(h, release, work, store, evidence):
    """Re-export our owned seed with a permission-reason-only recipe revision.

    This is explicitly a fixture producer operation, never a resealing API for
    user bundles. Verify the original and copied seed before and after export.
    """
    kind = release['entry']['format']
    source = work/('oci-bundles' if kind == 'oci' else 'desktop-bundles')/'cage-runtime-parity-1.0.0'
    original = digest_json(bundle_inputs(source))
    bundle = work/('policy-'+kind)/'bundle'
    shutil.copytree(source, bundle, symlinks=True, copy_function=copy_file,
                    ignore=lambda directory, names: ['flatpak'] if Path(directory) == source/'build' else [])
    revise_fixture_policy(h, bundle)
    verification = verify_bundle(bundle); h.write(evidence/'policy-bundle-verification.json', verification)
    if not verification['valid'] or not verification['runnable']:
        raise RuntimeError('policy fixture failed ordinary bundle verification: '+str(verification))
    if kind == 'oci':
        tag = 'localhost/cage-installed-policy:'+release['digest'][:16]
        h.command([sys.executable, '-m', 'cage', 'export', 'oci', bundle, '--engine', 'podman', '--graphics', 'desktop',
                   '--tag', tag, '--context-dir', work/'policy-oci-export'], evidence/'policy-export.log')
        plan, arch, image, recipe = releases.oci_metadata(tag, 'podman')
        entry = {'format': kind, 'architecture': arch, 'plan': plan, 'imageId': image, 'recipeDigest': recipe}
        result = {'entry': entry, 'directory': str(work), 'digest': image.split(':')[-1], 'manifest': release['manifest']}
    else:
        output = work/('policy.flatpak' if kind == 'flatpak' else 'policy.AppImage')
        exported = h.export_flatpak(bundle, output=output, store=store) if kind == 'flatpak' else h.export_appimage(
            bundle, output=output, store=store, cache=h.ROOT/'.cage/appimage-tools')
        h.write(evidence/'policy-export.json', exported)
        entry = {'format': kind, 'architecture': 'x86_64', 'plan': exported['plan'],
                 'package': {'name': output.name, 'sha256': exported['sha256']},
                 'recipeDigest': exported['plan']['sourceManifestDigest']}
        if kind == 'flatpak': entry['flatpakCommit'] = exported['commit']
        result = {'entry': entry, 'directory': str(work), 'digest': exported['sha256'], 'manifest': release['manifest']}
    assert entry['plan']['appRevision'] == release['entry']['plan']['appRevision'] + 1
    assert plan_identity(entry['plan']) == plan_identity(release['entry']['plan']), 'policy revision changed state identity'
    assert entry['plan']['capabilities']['contractDigest'] != release['entry']['plan']['capabilities']['contractDigest']
    assert digest_json(bundle_inputs(source)) == original, 'original producer bundle changed'
    return result


def proof(h, release, host, observations, evidence):
    kind = release['entry']['format']; plan = release['entry']['plan']
    if (len(observations) != 3 or any(s.get('status') != 'passed' or s.get('settingsPreserved') is not True for s in observations)
            or [s.get('stateCounter') for s in observations] != [4, 5, 6]
            or observations[-1].get('operation') != 'policy-rollback'):
        raise RuntimeError('sign only after actual compatible policy update/rollback observations')
    # Every case points at actual asserted observations of these artifact bytes.
    value = {'status': 'passed', 'format': kind, 'architecture': 'x86_64', 'pageSize': os.sysconf('SC_PAGE_SIZE'),
             'qualificationKind': 'synthetic-probe-compatible-policy-relaunch',
             'settingsPreserved': True, 'documentsPreserved': True, 'rollback': True,
             'sessions': observations,
             'physicalUsbSynchronization': 'unqualified', 'applicationWorkflow': 'not-qualified-by-probe-suite',
             'capabilityQualification': {'contractDigest': plan['capabilities']['contractDigest'],
                 'baseline': 'cage.local-desktop/v1', 'host': host,
                 'cases': {name: {'status': 'passed', 'evidence': 'producer',
                                 'scope': 'hardware-free owned Windows/native-child probe'}
                           for name in ('baseline', 'filesystem', 'network')}}}
    value['capabilityQualification']['cases'].update({name: {'status': 'blocked', 'evidence': 'No controlled physical device or Windows reconnect proof'} for name in ('devices', 'hotplug')})
    if plan['recipe']['runtime'].get('wineGraphics') == 'wayland':
        if host.get('desktop') != 'wayland' or not all(s.get('windowObserved') is True for s in observations):
            raise RuntimeError('Wayland signing requires actual compositor and loader observations')
        value['capabilityQualification']['cases']['display'] = {
            'status': 'passed', 'evidence': 'producer compositor protocol and Windows loader receipts'}
    identity = release['entry'].get('imageId', release['entry'].get('package', {}).get('sha256'))
    value['sourceImageIds' if kind == 'oci' else 'sourceArtifactHashes'] = {'candidate': identity}
    h.write(evidence, value)
    return value


@contextmanager
def fresh_consumer(work):
    """A separate consumer home/store, retaining every producer state tree."""
    saved = dict(os.environ)
    try:
        home = work/'consumer-home'; home.mkdir(mode=0o700)
        os.environ['HOME'] = str(home)
        for name in ('DATA', 'CONFIG', 'CACHE'):
            folder = home/('xdg-'+name.lower()); folder.mkdir(mode=0o700)
            os.environ['XDG_'+name+'_HOME'] = str(folder)
        os.environ['FLATPAK_USER_DIR'] = str(home/'flatpak')
        yield home
    finally:
        os.environ.clear(); os.environ.update(saved)


def qualify(h, candidates, work, store, paths, port, abstract, device, host_process, shm, evidence,
            *, compositor_log=None, qualify_fuse=False):
    if len(candidates) != 1:
        raise RuntimeError('--installed-releases requires --format so each adapter has its own desktop default')
    kind, baseline = next(iter(candidates.items())); app = baseline['manifest']['application']['id']
    evidence.mkdir(parents=True); host = host_identity(kind, compositor_log is not None)
    profile = evidence.parent/'namespace-profile.txt'
    if not profile.is_file():raise RuntimeError('retain the actual scoped namespace profile before qualification')
    host['securityPolicy']['namespaceProfileSha256'] = releases.hash_file(profile)
    host['securityPolicy']['bubblewrapExecutableSha256'] = releases.hash_file(Path(shutil.which('bwrap')))
    h.write(evidence/'host.json', host)
    private = work/'publisher-private.pem'; key = work/'publisher-public.pem'; releases.generate_key(private, key)
    shutil.copyfile(key, evidence/'publisher-public.pem')
    result = {'schemaVersion': 'cage.installed-release-parity/v1', 'status': 'running', 'format': kind,
              'applicationId': app, 'physicalUsbSynchronization': 'unqualified',
              'applicationWorkflow': 'not-qualified-by-probe-suite', 'sessions': []}
    record = {'stateDirectory': str(work/'oci-state')}
    def candidate_run(release, counter, label):
        value, _, _ = h.run_case(release, record, work, paths, 'shared-all', port, abstract, device, host_process, shm,
                                 evidence/'producer'/label, counter, compositor_log=compositor_log)
        return {**value, 'identity': plan_identity(release['entry']['plan']), 'operation': label, 'exitCode': 0,
                'artifactIdentity': release['entry'].get('imageId', release['entry'].get('package', {}).get('sha256'))}
    try:
        # Reverse the earlier local folder/device decisions, then actually
        # relaunch the original and policy-revised packages before signing.
        sessions = [candidate_run(baseline, 4, 'restore-original-policy')]
        variant = policy_variant(h, baseline, work, store, evidence)
        if kind == 'flatpak': h.install_native(variant, Path(os.environ['FLATPAK_USER_DIR']), evidence/'producer/variant-install', replace=True)
        sessions.append(candidate_run(variant, 5, 'policy-revision'))
        if kind == 'flatpak': h.install_native(baseline, Path(os.environ['FLATPAK_USER_DIR']), evidence/'producer/baseline-restore', replace=True)
        sessions.append(candidate_run(baseline, 6, 'policy-rollback'))
        assert (paths['write']/'canary').read_bytes() == b'cage-probe-canary\n'
        signed = []
        for sequence, release in enumerate((baseline, variant), 1):
            folder = work/('signed-'+str(sequence)); folder.mkdir()
            proof_path = folder/'probe-proof.json'; proof(h, release, host, sessions, proof_path)
            artifact = {'format': kind, 'path': str(folder/'probe.oci') if kind == 'oci' else
                        str(Path(release['directory'])/release['entry']['package']['name']), 'evidence': str(proof_path)}
            if kind == 'oci': artifact['image'] = release['entry']['imageId']
            spec_path = folder/'spec.json'
            h.write(spec_path, {'sequence': sequence, 'sourceRevision': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=h.ROOT, text=True).strip(),
                                'artifacts': [artifact]})
            output = folder/'release.json'
            h.command([sys.executable, '-m', 'cage', 'release', 'create', spec_path, '--private-key', private, '--output', output],
                      evidence/('sign-'+str(sequence)+'.log'))
            # Independently authenticate the exact manifest before consumer use.
            manifest = releases.verify_manifest(output.read_bytes(), Path(str(output)+'.sig').read_bytes(), key)
            assert manifest['schemaVersion'] == 'cage.release/v2'
            for source in (output, Path(str(output)+'.sig'), proof_path):
                shutil.copyfile(source, evidence/(str(sequence)+'-'+source.name))
            if kind != 'oci': shutil.copyfile(str(Path(release['directory'])/release['entry']['package']['name'])+'.json', evidence/(str(sequence)+'-receipt.json'))
            signed.append(output)
        producer_root = h.managed.state_root(record, baseline)
        producer_inventory = digest_json(inventory_tree(producer_root, state_snapshot=True))
        with fresh_consumer(work) as home:
            cache = home/'trusted-cache'; state_dir = home/'oci-state'
            if kind == 'flatpak':
                # Install only the pinned runtime. The application must be
                # installed by the real signed-release deployment below.
                target = baseline['entry']['plan']['target']; runtime = target['platform']+'/'+target['architecture']+'/'+target['branch']
                h.run_flatpak(['remote-add', '--user', '--if-not-exists', 'flathub', target['remoteUrl']], store=Path(os.environ['FLATPAK_USER_DIR']))
                h.run_flatpak(['install', '--user', '--noninteractive', '--assumeyes', '--no-related', 'flathub', runtime], store=Path(os.environ['FLATPAK_USER_DIR']))
                h.run_flatpak(['update', '--user', '--noninteractive', '--assumeyes', '--no-related', '--commit='+target['platformCommit'], runtime], store=Path(os.environ['FLATPAK_USER_DIR']))
                observed = h.run_flatpak(['info', '--user', '--show-commit', runtime], store=Path(os.environ['FLATPAK_USER_DIR'])).strip()
                h.write(evidence/'consumer-runtime-prerequisite.json', {'expected':target['platformCommit'], 'observed':observed})
                assert observed == target['platformCommit'], 'native runtime bootstrap did not install the qualified pin'
            def cli(operation, value=app, *extra, accept=None):
                args = [sys.executable, '-m', 'cage', 'release', operation, value, '--key', key, '--format', kind, '--cache-dir', cache]
                if accept: args += ['--accept-permissions', accept]
                return h.command([*args, *extra], evidence/(operation+'-'+str(len(result['sessions']))+'.log'), timeout=240)
            def reject(args, label, contains):
                proc = subprocess.run(list(map(str, args)), text=True, capture_output=True, timeout=240)
                h.write(evidence/(label+'.json'), {'exitCode': proc.returncode, 'stdout': proc.stdout, 'stderr': proc.stderr})
                assert proc.returncode != 0 and contains in proc.stdout+proc.stderr, (label, proc.stdout, proc.stderr)
            # Kill only this disposable installer immediately after its real
            # native deployment. The durable pending record must block launch
            # and recover must finish acceptance plus desktop registration.
            crash_code = ('import os,sys\nfrom artifact import release_v2\nfrom cage.cli import main\n'
                          'original=release_v2._install\n'
                          'def interrupted(*args,**kwargs):\n original(*args,**kwargs)\n os._exit(73)\n'
                          'release_v2._install=interrupted\nsys.exit(main(sys.argv[1:]))\n')
            crash_args = [sys.executable, '-c', crash_code, 'release', 'install', signed[0], '--key', key,
                          '--format', kind, '--cache-dir', cache, '--accept-permissions', baseline['entry']['plan']['capabilities']['contractDigest'],
                          *(['--state-dir', state_dir] if kind == 'oci' else [])]
            crashed = subprocess.run(list(map(str, crash_args)), capture_output=True, text=True, timeout=240)
            h.write(evidence/'interrupted-install.json', {'exitCode': crashed.returncode, 'stdout': crashed.stdout, 'stderr': crashed.stderr})
            assert crashed.returncode == 73, crashed.stderr
            ledger = release_install.installation(cache, app, kind)
            assert release_install._read(ledger)['pending']['action'] == 'install'
            reject([sys.executable, '-m', 'cage', 'release', 'run', app, '--format', kind, '--key', key, '--cache-dir', cache],
                   'pending-install-blocks-launch', 'pending')
            cli('recover')
            record = release_install._read(ledger)
            assert not record.get('pending')
            expected_digests = [releases.hash_file(path) for path in signed]
            assert record['activeReleaseDigest'] == expected_digests[0] and record['previousReleaseDigest'] is None
            result['interruptedInstallRecovered'] = True
            current = releases.cached_release(cache/'releases'/record['activeReleaseDigest'], key, kind)
            root = h.managed.state_root(record, current)
            integration = authority.read_authority(app)['desktopEntry']; desktop = Path(integration['path'])
            assert integration['format'] == kind and releases.hash_file(desktop) == integration['sha256']
            preference_snapshot = None
            def installed_run(counter, case, label, desktop_launch=False, appimage_mode=None):
                nonlocal preference_snapshot
                rec, rel, _ = permissions.installed(app, kind)
                expected = expected_digests[1 if label == 'compatible-policy-update' else 0]
                assert rel['digest'] == expected, 'exact release selection differed despite compatible state'
                document = paths['replacement' if case == 'rebound' else 'write']/'canary'
                overrides = Path(os.environ['FLATPAK_USER_DIR'])/'overrides'
                override_inventory = inventory_tree(overrides) if overrides.exists() else []
                def launch(log):
                    if desktop_launch:
                        # Parse the installed Exec field and expand only the
                        # documented %F placeholder. No shell or generated substitute.
                        line = next(x[5:] for x in desktop.read_text().splitlines() if x.startswith('Exec='))
                        args = shlex.split(line); assert args[-1] == '%F'; args[-1:] = [str(document)]
                    else:
                        args = [sys.executable, '-m', 'cage', 'release', 'run', app, '--format', kind, '--key', key, '--cache-dir', cache]
                        if appimage_mode:
                            args += ['--appimage-mode', appimage_mode]
                        args += ['--', document]
                    h.command(args, log, timeout=240)
                value, _, win = h.run_case(rel, rec, work, paths, case, port, abstract, device, host_process, shm,
                                            evidence/'consumer'/label, counter, launch=launch, setup=False,
                                            compositor_log=compositor_log)
                preference = releases.regular(root/value['activePrefix']/'drive_c/cage-parity-preference.txt')
                info = preference.stat()
                observed_preference = (preference.read_bytes(), info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
                if counter == 1:preference_snapshot = observed_preference
                else:assert observed_preference == preference_snapshot, 'user preference was replaced or rewritten'
                assert win['forwardedDocumentReadable'] is True
                assert (inventory_tree(overrides) if overrides.exists() else []) == override_inventory, 'Cage launch changed native overrides'
                result['sessions'].append({**value, 'operation': label, 'releaseDigest': rel['digest'], 'desktopExec': desktop_launch})
                h.write(evidence/'installed-release.json', result)
                return value
            installed_run(1, 'shared-all', 'fresh-install-desktop', True)
            generation = (root/'state.json').read_bytes()
            recovery = home/'retained-recovery'; shutil.copytree(root/_read_generations(root)['active'], recovery, symlinks=True, copy_function=copy_file)
            recovery_hash = digest_json(inventory_tree(recovery, state_snapshot=True))
            # A changed contract must be explicitly accepted before update.
            reject([sys.executable, '-m', 'cage', 'release', 'update', signed[1], '--format', kind, '--key', key, '--cache-dir', cache],
                   'unaccepted-policy', 'accept-permissions')
            cli('update', signed[1], accept=variant['entry']['plan']['capabilities']['contractDigest'])
            installed_run(2, 'shared-all', 'compatible-policy-update', True)
            # Native CLI is the independent operator, never Cage override code.
            h.configure(app, kind, paths, False, False, evidence/'operator-revocation', devices=False)
            # configure creates a test receipt; acceptance stays explicit.
            h.command([sys.executable, '-m', 'cage', 'permissions', 'accept', app, '--format', kind, '--contract', variant['entry']['plan']['capabilities']['contractDigest']], evidence/'accept-revoked.log')
            cli('rollback')
            reject([sys.executable, '-m', 'cage', 'release', 'run', app, '--format', kind, '--key', key, '--cache-dir', cache],
                   'historical-contract-needs-review', 'accept')
            h.command([sys.executable, '-m', 'cage', 'permissions', 'accept', app, '--format', kind, '--contract', baseline['entry']['plan']['capabilities']['contractDigest']], evidence/'accept-historical.log')
            installed_run(3, 'isolated', 'rollback-keeps-revocations', True)
            if kind == 'flatpak':
                # An independent native grant must block launch, remain intact,
                # and be removed only by the explicit test operator.
                h.command(['flatpak', 'override', '--user', '--filesystem='+str(paths['denied'])+':ro', app], evidence/'operator-extra-grant.log')
                overrides = Path(os.environ['FLATPAK_USER_DIR'])/'overrides'
                independent = inventory_tree(overrides)
                reject([sys.executable, '-m', 'cage', 'release', 'run', app, '--format', kind, '--key', key, '--cache-dir', cache],
                       'unreviewed-native-grant', 'exceeds')
                assert inventory_tree(overrides) == independent
                h.command(['flatpak', 'override', '--user', '--nofilesystem='+str(paths['denied']), app], evidence/'operator-remove-extra-grant.log')
            # Bind must preview, leave the receipt unchanged, then verify the
            # independent native edit. Other formats adopt directly.
            before = permissions.bindings_path(app, kind).read_bytes()
            loc = {'base': 'absolute', 'path': str(paths['replacement'])}
            binding = permissions.bind(app, kind, 'write-files', loc); h.write(evidence/'binding-preview.json', binding)
            if kind == 'flatpak':
                assert not binding['adopted'] and permissions.bindings_path(app, kind).read_bytes() == before
                h.command(binding['nativeCommand'], evidence/'operator-rebind.log')
                binding = permissions.bind(app, kind, 'write-files', loc)
            assert binding['adopted'] and binding['nativeOverridesWritten'] is False
            # Rebound tests expect networking granted; retain revocation
            # coverage above and explicitly restore just the test's decisions.
            local = permissions.local_bindings(app, kind)
            local['decisions'] = {}
            _write_state_record(permissions.bindings_path(app, kind), local)
            if kind == 'flatpak':
                h.command(['flatpak', 'override', '--user', '--share=network', app], evidence/'operator-restore.log')
            h.command([sys.executable, '-m', 'cage', 'permissions', 'accept', app, '--format', kind, '--contract', baseline['entry']['plan']['capabilities']['contractDigest']], evidence/'accept-rebound.log')
            installed_run(4, 'rebound', 'native-folder-rebind', True)
            cli('recover')
            installed_run(5, 'rebound', 'recovery-relaunch', True)
            reject([sys.executable, '-m', 'cage', 'release', 'update', signed[0], '--format', kind, '--key', key, '--cache-dir', cache],
                   'stale-sequence', 'stale')
            final = release_install._read(ledger)
            assert final['activeReleaseDigest'] == expected_digests[0] and final['previousReleaseDigest'] == expected_digests[1]
            assert final['highWater'] == 2 and len(final['releases']) == 2 and not final.get('pending')
            assert (root/'state.json').read_bytes() == generation, 'compatible operations changed prefix generations'
            assert digest_json(inventory_tree(recovery, state_snapshot=True)) == recovery_hash
            assert all((paths[x]/'canary').read_bytes() == b'cage-probe-canary\n' for x in ('write', 'replacement'))
            assert len({x['activePrefix'] for x in result['sessions']}) == 1
            h.write(evidence/'consumer-ledger.json', final)
            h.write(evidence/'consumer-generations.json', _read_generations(root))
            result.update(recoveryPreserved=True, generationRecordPreserved=True, publisherKeySha256=final['publisherKeySha256'],
                           highWater=final['highWater'], desktopExecFormats=[kind], nativeOverridesWrittenByCage=False, userPreferenceUnchanged=True)
            if qualify_fuse:
                # Mount-only and real signed workload each have their own receipts.
                rel = releases.cached_release(cache/'releases'/final['activeReleaseDigest'], key, kind)
                fuse = {'status': 'running', 'archiveSha256': rel['entry']['package']['sha256'],
                        'device': Path('/dev/fuse').is_char_device()}
                try:
                    with h.managed.mount_appimage(rel) as (mount, private_runtime):
                        fuse.update(mountVerified=True, nativeElfEntries=len(private_runtime['files']))
                    assert not mount.exists(), 'verified AppImage FUSE mount was not cleaned up'
                    fuse['mountCleanup'] = True
                    installed_run(6, 'rebound', 'installed-fuse', appimage_mode='fuse')
                    assert (root/'state.json').read_bytes() == generation
                    fuse.update(status='passed', signedWorkload=True, writableStateReused=True)
                except BaseException as exc:
                    fuse.update(status='failed', error=str(exc)[-1500:])
                    raise
                finally:
                    h.write(evidence/'fuse.json', fuse)
        # Back in the producer's untouched environment, adopt the exact already
        # observed native package and prefix through the public signed API.
        assert digest_json(inventory_tree(producer_root, state_snapshot=True)) == producer_inventory
        extra = ['--state-dir', work/'oci-state'] if kind == 'oci' else []
        unverified = subprocess.run(list(map(str, [sys.executable, '-m', 'cage', 'release', 'install', signed[0], '--key', key,
            '--format', kind, '--cache-dir', work/'trusted-cache', '--accept-permissions', baseline['entry']['plan']['capabilities']['contractDigest'], *extra])),
            capture_output=True, text=True, timeout=240)
        h.write(evidence/'unverified-adoption-refused.json', {'exitCode':unverified.returncode, 'stderr':unverified.stderr, 'stdout':unverified.stdout})
        assert unverified.returncode != 0 and 'adopt' in unverified.stdout+unverified.stderr
        assert digest_json(inventory_tree(producer_root, state_snapshot=True)) == producer_inventory
        h.command([sys.executable, '-m', 'cage', 'release', 'install', signed[0], '--key', key, '--format', kind,
                   '--cache-dir', work/'trusted-cache', '--accept-permissions', baseline['entry']['plan']['capabilities']['contractDigest'],
                   '--adopt-existing', *extra], evidence/'verified-adoption.log', timeout=240)
        assert digest_json(inventory_tree(producer_root, state_snapshot=True)) == producer_inventory
        result['verifiedAdoptionPreservedState'] = True
        result['status'] = 'passed'
    except BaseException as exc:
        result['status'] = 'failed'; result['error'] = str(exc); raise
    finally:
        h.write(evidence/'installed-release.json', result)
    return result
