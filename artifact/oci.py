'''OCI application image export for Cage bundles.

The application OCI image embeds the
sealed bundle under /opt/cage/bundle and separates mutable runtime
state and exports under dedicated paths.
'''
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from artifact.storage import build_lock, record_export
from artifact.inspection import verify_bundle
from artifact.linux_state import declared_outputs, linux_state_identity
from core.compatibility import compatibility_environment
from runtime.desktop_launch import digest_json, inventory_tree

ARTIFACT_IMAGE_SCHEMA_VERSION = 'cage.artifact-image/v0'
OCI_EXPORT_PLAN_SCHEMA_VERSION = 'cage.oci-export-plan/v0'
OCI_EXPORT_RESULT_SCHEMA_VERSION = 'cage.oci-export-result/v0'
OCI_IMAGE_INSPECTION_SCHEMA_VERSION = 'cage.oci-image-inspection/v0'
OCI_IMAGE_VERIFICATION_SCHEMA_VERSION = 'cage.oci-image-verification/v0'

BUNDLE_ROOT = '/opt/cage/bundle'
STATE_ROOT = '/var/lib/cage/state'
EXPORTS_ROOT = '/exports'
APP_LAUNCHER = '/usr/local/bin/cage-app-launch'


class OCIExportError(RuntimeError):
    '''Raised when a bundle cannot be exported as an OCI application image.'''


def _image_seed_inventory(seed: Path, *, stage: bool = False, source_digest=None) -> list:
    """Bind the modes the non-root launcher will read from the image."""
    inventory = inventory_tree(seed)
    if source_digest is not None and digest_json(inventory) != source_digest:
        raise OCIExportError("native OCI seed changed after planning")
    for entry in inventory:
        if entry['type'] == 'symlink':
            continue
        access = 0o555 if entry['type'] == 'directory' else 0o444
        mode = entry['mode'] | access
        if stage and mode != entry['mode']:
            (seed / entry['path']).chmod(mode)
        entry['mode'] = mode
    if stage:
        seed.chmod(stat.S_IMODE(seed.stat().st_mode) | 0o555)
    return inventory


def create_oci_export_plan(bundle_path: Path | str, *, tag: str, graphics: str = 'headless') -> dict[str, Any]:
    '''Return a dry-run plan for exporting *bundle_path* as a runnable OCI image.'''
    if any((Path(bundle_path) / name).exists() or (Path(bundle_path) / name).is_symlink()
           for name in ('metadata/execution-target.json', 'metadata/desktop-build.json')):
        raise OCIExportError('desktop-target bundles are not qualified for OCI; rebuild with the existing container target')
    bundle = Path(bundle_path)
    verification = verify_bundle(bundle)
    if not verification.get('valid'):
        raise OCIExportError('invalid Cage bundle: ' + _verification_error_text(verification))
    graph = _load_json(bundle, 'metadata/graph.json')
    runtime = dict(graph.get('runnerRuntime') or {})
    from runtime.catalog import execution_error

    if error := execution_error(runtime):
        raise OCIExportError(error)
    if not verification.get('runnable'):
        classification = verification.get('classification', 'non-runnable-artifact')
        state = (verification.get('status') or {}).get('state')
        failures = [f"{check['id']}: {check['message']}"
                    for check in verification.get('runnabilityChecks', []) if not check.get('ok')]
        raise OCIExportError(
            f'Cage bundle is not runnable: classification={classification}, state={state}'
            + ('; ' + '; '.join(failures) if failures else '')
        )

    manifest = _load_json(bundle, 'manifest.cage.json')
    native = runtime.get('sessionContract') == 'cage.native-wine/v1'
    if native:
        from runtime.arm64ec import native_launch_script
        native_launch_script(bundle, [])  # Verify the same seed/runtime seal.
    managed_desktop = ((manifest.get('desktop', {}).get('updates') or manifest.get('schemaVersion') == 'cage.app/v1') and runtime.get('launcher') == 'wine'
                       and 'desktop' in graph.get('graphics', {}).get('supportedModes', []))
    allowed = {'headless', 'desktop'} if native else {'headless', 'selkies'} | ({'desktop'} if managed_desktop else set())
    if graphics not in allowed:
        raise OCIExportError('graphics mode is not qualified by this container recipe')
    if graphics == 'selkies' and runtime.get('sessionContract') != 'cage.selkies-wayland/v1':
        raise OCIExportError(
            'runner runtime is not qualified for Cage Selkies/Wayland application export'
        )
    launch = dict(graph.get('launch') or {})
    application = dict(graph.get('application') or {
        'name': manifest.get('name'),
        'version': manifest.get('version'),
    })
    base_image = _runtime_image(runtime)
    linux_outputs = declared_outputs(bundle)
    derived_image = linux_state_identity(bundle, base_image) if linux_outputs else None
    if graphics == 'headless' and str((graph.get('graphics') or {}).get('wineGraphics') or 'xwayland') == 'wayland':
        raise OCIExportError('native Wine Wayland requires graphics selkies')
    artifact_metadata = _artifact_metadata(
        bundle=bundle,
        tag=tag,
        application=application,
        manifest=manifest,
        graph=graph,
        runtime=runtime,
        launch=launch,
        base_image=base_image,
        image_graphics=graphics,
    )
    managed_state = None
    if not native and (manifest.get('desktop', {}).get('updates') or manifest.get('schemaVersion') == 'cage.app/v1'):
        from runtime.container_state import managed_plan
        managed_state = managed_plan(bundle, derived_image or base_image)
        managed_state['seedDigest'] = digest_json(_image_seed_inventory(bundle / 'prefix'))
        if managed_state['state'].get('managerVersion') == 2 and graphics != 'desktop':
            raise OCIExportError('managed v1 OCI requires the qualified local desktop path')
    from artifact.revisions import app_id, build_fields
    fields = build_fields(bundle)
    labels = _oci_labels(application, runtime, base_image)
    if fields:
        artifact_metadata.update(fields, appId=app_id(manifest))
        if managed_state:
            managed_state.update(fields)
        labels["io.cage.app.id"] = app_id(manifest)
        labels["io.cage.app.revision"] = str(fields["appRevision"])
        labels["io.cage.components"] = json.dumps(fields["components"], sort_keys=True, separators=(",", ":"))
    labels['io.cage.graphics'] = graphics
    if derived_image:
        labels['io.cage.linux-state'] = derived_image
    image_environment = dict(runtime.get('environment') or {})
    image_environment['CAGE_WINE_GRAPHICS'] = str(
        (graph.get('graphics') or {}).get('wineGraphics') or 'xwayland'
    )
    containerfile = _containerfile(base_image, labels, image_environment, graphics=graphics,
                                   linux_outputs=linux_outputs)

    if managed_state:
        containerfile += 'COPY lifecycle /opt/cage-lifecycle\n'
        if graphics == 'desktop':
            containerfile += 'ENTRYPOINT ["/usr/bin/python3", "-I", "/opt/cage-lifecycle/container_init.py"]\n'

    return {
        **({'managedState': managed_state} if managed_state else {}),
        **fields,
        **({'nativeLaunch': {**_load_json(bundle, 'metadata/native-launch.json'), **fields}} if native else {}),
        'schemaVersion': OCI_EXPORT_PLAN_SCHEMA_VERSION,
        'imageType': 'runnable-application-image',
        'graphics': graphics,
        'bundle': str(bundle),
        'tag': tag,
        'baseImage': base_image,
        'derivedRuntimeImage': derived_image,
        'linuxOutputs': linux_outputs,
        'runtimeReadableBundle': runtime.get('sessionContract') == 'cage.selkies-wayland/v1' and not managed_state,
        'application': application,
        'runtime': _runtime_summary(runtime),
        'layout': {
            'bundle': BUNDLE_ROOT,
            'state': STATE_ROOT,
            'exports': EXPORTS_ROOT,
            'entrypoint': APP_LAUNCHER,
            'artifactMetadata': f'{BUNDLE_ROOT}/metadata/artifact.json',
        },
        'labels': labels,
        'artifactMetadata': artifact_metadata,
        'containerfile': {
            'path': 'Containerfile',
            'content': containerfile,
        },
        'launcher': {
            'path': 'cage-app-launch',
            'containerPath': APP_LAUNCHER,
        },
        'verification': {
            'schemaVersion': verification.get('schemaVersion'),
            'valid': True,
            'runnable': True,
            'warnings': verification.get('warnings', []),
        },
    }


def prepare_oci_build_context(
    bundle_path: Path | str,
    plan: dict[str, Any],
    context_dir: Path | str,
) -> Path:
    '''Stage a container build context for *plan* and return its path.'''
    bundle = Path(bundle_path)
    context = Path(context_dir)
    if context.exists():
        if any(context.iterdir()):
            raise OCIExportError(
                f'OCI build context already exists and is not empty: {context}'
            )
    else:
        context.mkdir(mode=0o700, parents=True)

    staged_bundle = context / 'bundle'
    shutil.copytree(bundle, staged_bundle, symlinks=True)
    if plan.get('linuxOutputs'):
        shutil.copyfile(bundle / 'linux-state.tar', context / 'linux-state.tar')
    _write_json(staged_bundle / 'metadata/artifact.json', plan['artifactMetadata'])
    if plan.get('runtimeReadableBundle'):
        # Normalize only the staged copy, before the engine imports it as one
        # layer. A recursive chmod in the image copies up the entire prefix.
        for directory, _, names in os.walk(staged_bundle):
            folder = Path(directory)
            folder.chmod(stat.S_IMODE(folder.stat().st_mode) | 0o555)
            for name in names:
                path = folder / name
                mode = path.lstat().st_mode
                if stat.S_ISREG(mode):
                    path.chmod(stat.S_IMODE(mode) | (0o555 if mode & 0o111 else 0o444))

    containerfile = context / plan['containerfile']['path']
    containerfile.write_text(plan['containerfile']['content'], encoding='utf-8')

    if plan.get('managedState') or plan.get('nativeLaunch'):
        # OCI COPY makes the seed root-owned; any admitted non-root runtime
        # UID needs read access. Keep the original bundle and symlinks intact.
        for directory in (staged_bundle, staged_bundle / 'metadata'):
            mode = directory.lstat().st_mode
            if not stat.S_ISDIR(mode):
                raise OCIExportError('managed OCI bundle metadata path must be a directory')
            directory.chmod(stat.S_IMODE(mode) | 0o111)
    if plan.get('nativeLaunch'):
        native = plan['nativeLaunch']
        metadata = staged_bundle / 'metadata'
        required = ['native-launch.json', 'seed-inventory.json']
        if native.get('launcherSha256'):
            required.append('cage-desktop-launch.py')
        for name in required:
            path = metadata / name
            mode = path.lstat().st_mode
            if not stat.S_ISREG(mode):
                raise OCIExportError(f'native OCI metadata must be a regular file: {name}')
            path.chmod(stat.S_IMODE(mode) | 0o444)
        inventory = _image_seed_inventory(staged_bundle / 'prefix', stage=True, source_digest=native['seedDigest'])
        _write_json(metadata / 'seed-inventory.json', inventory)
        _write_json(metadata / 'native-launch.json', {**native, 'seedDigest': digest_json(inventory)})
        from runtime.arm64ec import native_launch_script
        native_launch_script(staged_bundle, [])
    if plan.get('managedState'):
        from runtime import desktop_launch, container_state
        graph = staged_bundle / 'metadata/graph.json'
        mode = graph.lstat().st_mode
        if not stat.S_ISREG(mode):
            raise OCIExportError('managed OCI graph must be a regular file')
        graph.chmod(stat.S_IMODE(mode) | 0o444)
        if digest_json(_image_seed_inventory(staged_bundle / 'prefix', stage=True)) != plan['managedState']['seedDigest']:
            raise OCIExportError('managed OCI seed changed after planning')
        lifecycle = context / 'lifecycle'
        lifecycle.mkdir()
        for source, key in ((Path(desktop_launch.__file__), 'launcherSha256'),
                            (Path(container_state.__file__), 'adapterSha256'),
                            (Path(container_state.__file__).with_name('container_init.py'), 'initSha256')):
            staged = lifecycle / source.name
            shutil.copyfile(source, staged)
            if hashlib.sha256(staged.read_bytes()).hexdigest() != plan['managedState']['state'][key]:
                raise OCIExportError('lifecycle helper changed after planning')
        if plan['managedState']['state'].get('managerVersion') == 2:
            shutil.copyfile(Path(container_state.__file__).with_name('capability_guard.py'), lifecycle / 'capability_guard.py')
        _write_json(lifecycle / 'plan.json', plan['managedState'])
        legacy = _launcher_script(plan['artifactMetadata']['compatibility'], managed=True)
        (lifecycle / 'legacy.sh').write_text(legacy)
    launcher = context / plan['launcher']['path']
    if plan['runtime'].get('provider') == 'wine-arm64ec':
        native_helper = '/opt/cage/bundle/metadata/cage-desktop-launch.py' if json.loads((bundle / 'metadata/native-launch.json').read_text()).get('launcherSha256') else '/usr/lib/cage-runtime/runtime/desktop_launch.py'
        launcher.write_text('#!/bin/sh\nexport XDG_DATA_HOME="${CAGE_STATE:-/var/lib/cage/state}"\n'
                            'exec /usr/bin/python3 -I ' + native_helper + ' '
                            '/opt/cage/bundle/metadata/native-launch.json "$@"\n', encoding='utf-8')
    elif plan.get('managedState'):
        launcher.write_text('#!/bin/sh\nexec /usr/bin/python3 -I /opt/cage-lifecycle/container_state.py '
                            '/opt/cage-lifecycle/plan.json /opt/cage-lifecycle/legacy.sh "$@"\n')
    else:
        launcher.write_text(_launcher_script(plan['artifactMetadata']['compatibility']), encoding='utf-8')
    launcher.chmod(0o755)
    return context


def export_oci_image(
    bundle_path: Path | str,
    *,
    tag: str,
    engine: str | None = None,
    context_dir: Path | str | None = None,
    timeout: int = 600,
    push: bool = False,
    graphics: str = 'headless',
) -> dict[str, Any]:
    '''Build a runnable application OCI image from a verified Cage bundle.'''
    bundle = Path(bundle_path)
    plan = create_oci_export_plan(bundle, tag=tag, graphics=graphics)
    selected_engine = _select_engine(engine)
    if selected_engine is None:
        requested = engine or 'podman/docker'
        return _result(
            success=False,
            plan=plan,
            engine=requested,
            context=None,
            command=[],
            exit_code=None,
            stdout='',
            stderr='',
            error=f'container build engine not found: {requested}',
        )

    context = Path(context_dir).resolve() if context_dir is not None else Path(tempfile.mkdtemp(prefix='cage-oci-'))
    with build_lock(context):
        context = prepare_oci_build_context(bundle, plan, context)
        containerfile_path = context / plan['containerfile']['path']
        local_base_tag = _stage_local_base_image(selected_engine, plan['baseImage'], containerfile_path)
        image_id_file = context / '.cage-oci-image-id'
        command = [selected_engine, 'build', '--iidfile', str(image_id_file), '-f', str(containerfile_path), '-t', tag, str(context)]
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            return _result(
                success=False,
                plan=plan,
                engine=selected_engine,
                context=context,
                command=command,
                exit_code=None,
                stdout='',
                stderr='',
                error=f'container build engine not found: {selected_engine}: {exc}',
            )
        except subprocess.TimeoutExpired as exc:
            return _result(
                success=False,
                plan=plan,
                engine=selected_engine,
                context=context,
                command=command,
                exit_code=None,
                stdout=exc.stdout or '',
                stderr=exc.stderr or '',
                error=f'OCI image build timed out after {timeout}s',
            )

        result = _result(
            success=proc.returncode == 0,
            plan=plan,
            engine=selected_engine,
            context=context,
            command=command,
            exit_code=proc.returncode,
            stdout=proc.stdout,
            stderr=proc.stderr,
            error=None if proc.returncode == 0 else 'OCI image build failed',
        )
        if local_base_tag:
            result['localBaseTag'] = local_base_tag
        if push and proc.returncode == 0:
            push_command = [selected_engine, 'push', tag]
            push_proc = subprocess.run(
                push_command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            result['push'] = {
                'command': push_command,
                'exitCode': push_proc.returncode,
                'stdout': push_proc.stdout,
                'stderr': push_proc.stderr,
                'success': push_proc.returncode == 0,
            }
            result['success'] = result['success'] and push_proc.returncode == 0
            if push_proc.returncode != 0:
                result['error'] = 'OCI image push failed'
            else:
                image_identity = inspect_oci_image(tag, engine=selected_engine, timeout=timeout)
                result['image'] = image_identity
                if image_identity.get('success') and image_identity.get('digest'):
                    result['push']['digest'] = image_identity['digest']
                    result['push']['repoDigests'] = image_identity.get('repoDigests', [])
                else:
                    result['success'] = False
                    result['error'] = 'OCI image push succeeded but no repo digest was recorded'
        if result['success']:
            try:
                result['storage'] = record_export(context, bundle, 'oci', {
                    'kind': 'oci', 'engine': selected_engine, 'id': image_id_file.read_text().strip()})
            except (OSError, ValueError, subprocess.SubprocessError) as exc:
                result['storage'] = {'managed': False, 'reason': str(exc), 'stagingRetained': True}
        return result


def _stage_local_base_image(engine: str, base_image: str, containerfile: Path) -> str | None:
    """Resolve a pinned local image ID to a BuildKit-readable local tag.

    BuildKit treats bare sha256: IDs in FROM as registry names. The tag is a
    temporary resolver; the bundle and Linux-state identity retain the ID.
    """
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', base_image):
        return None
    local_tag = 'cage-qualified-base:' + base_image.removeprefix('sha256:')
    inspect = lambda ref: subprocess.run(
        [engine, 'image', 'inspect', '--format', '{{.Id}}', ref],
        capture_output=True, text=True, timeout=30, check=False)
    original = inspect(base_image)
    if original.returncode != 0 or original.stdout.strip().removeprefix('sha256:') != base_image.removeprefix('sha256:'):
        raise OCIExportError('local base image ID no longer resolves to the recorded runtime')
    tagged = subprocess.run([engine, 'tag', base_image, local_tag],
                            capture_output=True, text=True, timeout=30, check=False)
    resolved = inspect(local_tag) if tagged.returncode == 0 else tagged
    if tagged.returncode != 0 or resolved.returncode != 0 or resolved.stdout.strip().removeprefix('sha256:') != base_image.removeprefix('sha256:'):
        raise OCIExportError('could not bind local OCI build base to the recorded runtime image ID')
    content = containerfile.read_text(encoding='utf-8')
    expected = f'FROM {base_image}\n'
    if not content.startswith(expected):
        raise OCIExportError('OCI build context has an unexpected base image')
    containerfile.write_text(f'FROM {local_tag}\n' + content[len(expected):], encoding='utf-8')
    return local_tag


def inspect_oci_image(
    image_ref: str,
    *,
    engine: str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    '''Inspect a local OCI image and return digest/label identity metadata.'''
    selected_engine = _select_engine(engine)
    requested = engine or 'podman/docker'
    if selected_engine is None:
        return {
            'schemaVersion': OCI_IMAGE_INSPECTION_SCHEMA_VERSION,
            'success': False,
            'imageRef': image_ref,
            'engine': requested,
            'command': [],
            'errors': [f'container build engine not found: {requested}'],
            'warnings': [],
        }

    command = [selected_engine, 'image', 'inspect', image_ref]
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except FileNotFoundError as exc:
        return {
            'schemaVersion': OCI_IMAGE_INSPECTION_SCHEMA_VERSION,
            'success': False,
            'imageRef': image_ref,
            'engine': selected_engine,
            'command': command,
            'errors': [f'container build engine not found: {selected_engine}: {exc}'],
            'warnings': [],
        }

    if proc.returncode != 0:
        return {
            'schemaVersion': OCI_IMAGE_INSPECTION_SCHEMA_VERSION,
            'success': False,
            'imageRef': image_ref,
            'engine': selected_engine,
            'command': command,
            'exitCode': proc.returncode,
            'stdout': proc.stdout,
            'stderr': proc.stderr,
            'errors': ['OCI image inspect failed'],
            'warnings': [],
        }

    try:
        parsed = json.loads(proc.stdout)
        record = parsed[0] if isinstance(parsed, list) and parsed else parsed
    except (json.JSONDecodeError, TypeError, IndexError) as exc:
        return {
            'schemaVersion': OCI_IMAGE_INSPECTION_SCHEMA_VERSION,
            'success': False,
            'imageRef': image_ref,
            'engine': selected_engine,
            'command': command,
            'exitCode': proc.returncode,
            'stdout': proc.stdout,
            'stderr': proc.stderr,
            'errors': [f'OCI image inspect returned invalid JSON: {exc}'],
            'warnings': [],
        }

    repo_digests = list(record.get('RepoDigests') or [])
    labels = dict((record.get('Config') or {}).get('Labels') or {})
    digest = _digest_from_repo_digests(repo_digests)
    return {
        'schemaVersion': OCI_IMAGE_INSPECTION_SCHEMA_VERSION,
        'success': True,
        'imageRef': image_ref,
        'engine': selected_engine,
        'command': command,
        'imageId': record.get('Id'),
        'repoDigests': repo_digests,
        'digest': digest,
        'labels': labels,
        'warnings': [] if digest else ['image has no repo digest recorded locally'],
        'errors': [],
    }


def verify_oci_image_metadata(
    image_ref: str,
    *,
    engine: str | None = None,
    timeout: int = 60,
) -> dict[str, Any]:
    '''Verify OCI labels match embedded Cage artifact metadata.'''
    selected_engine = _select_engine(engine)
    requested = engine or 'podman/docker'
    if selected_engine is None:
        return _image_verification_result(
            image_ref=image_ref,
            engine=requested,
            image=None,
            artifact=None,
            checks=[],
            errors=[f'container build engine not found: {requested}'],
            warnings=[],
        )

    image = inspect_oci_image(image_ref, engine=selected_engine, timeout=timeout)
    if not image.get('success'):
        return _image_verification_result(
            image_ref=image_ref,
            engine=selected_engine,
            image=image,
            artifact=None,
            checks=[],
            errors=list(image.get('errors') or ['OCI image inspect failed']),
            warnings=list(image.get('warnings') or []),
        )

    cat_command = [
        selected_engine, 'run', '--rm', '--entrypoint', '/bin/cat',
        image_ref, f'{BUNDLE_ROOT}/metadata/artifact.json',
    ]
    proc = subprocess.run(
        cat_command,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        return _image_verification_result(
            image_ref=image_ref,
            engine=selected_engine,
            image=image,
            artifact=None,
            checks=[],
            errors=['unable to read embedded Cage artifact metadata from image'],
            warnings=list(image.get('warnings') or []),
            extra={'metadataCommand': cat_command, 'stderr': proc.stderr, 'stdout': proc.stdout},
        )

    try:
        artifact = json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        return _image_verification_result(
            image_ref=image_ref,
            engine=selected_engine,
            image=image,
            artifact=None,
            checks=[],
            errors=[f'embedded Cage artifact metadata is invalid JSON: {exc}'],
            warnings=list(image.get('warnings') or []),
            extra={'metadataCommand': cat_command, 'stdout': proc.stdout},
        )

    labels = image.get('labels') or {}
    checks: list[dict[str, Any]] = []
    errors: list[str] = []

    def add_check(check_id: str, label_key: str, expected: Any) -> None:
        actual = labels.get(label_key)
        ok = str(actual) == str(expected)
        checks.append({
            'id': check_id,
            'ok': ok,
            'label': label_key,
            'actual': actual,
            'expected': expected,
        })
        if not ok:
            errors.append(
                f'label {label_key} mismatch: expected {expected!r}, got {actual!r}'
            )

    runtime = artifact.get('runtime') or {}
    application = artifact.get('application') or {}
    add_check('schema', 'io.cage.schema', artifact.get('schemaVersion'))
    add_check('graphics', 'io.cage.graphics', artifact.get('imageGraphics'))
    add_check('app-name', 'io.cage.app.name', application.get('name'))
    add_check('app-version', 'io.cage.app.version', application.get('version'))
    if 'appRevision' in artifact:
        add_check('app-id', 'io.cage.app.id', artifact.get('appId'))
        add_check('app-revision', 'io.cage.app.revision', str(artifact['appRevision']))
        add_check('components', 'io.cage.components',
                  json.dumps(artifact['components'], sort_keys=True, separators=(',', ':')))
    add_check('runtime-provider', 'io.cage.runtime.provider', runtime.get('provider'))
    add_check('runtime-requested-version', 'io.cage.runtime.requestedVersion', runtime.get('requestedVersion'))
    add_check('runtime-resolved-version', 'io.cage.runtime.resolvedVersion', runtime.get('resolvedVersion'))
    add_check('runtime-base-image', 'io.cage.runtime.baseImage', runtime.get('baseImage'))
    add_check('runner', 'io.cage.runner', runtime.get('runner'))
    add_check('launcher', 'io.cage.launcher', runtime.get('launcher'))

    return _image_verification_result(
        image_ref=image_ref,
        engine=selected_engine,
        image=image,
        artifact=artifact,
        checks=checks,
        errors=errors,
        warnings=list(image.get('warnings') or []),
        extra={'metadataCommand': cat_command},
    )


# Backward-compatible mapping helper used by the existing `cage build` path.
def build_oci_image(
    bundle_path: Path,
    base_image: str,
    *,
    output_tag: str | None = None,
    build_cmd: str = 'docker',
) -> dict[str, Any]:
    dockerfile_content = (
        f'FROM {base_image}\n'
        '\n'
        'LABEL dev.cage.artifact.kind=execution-bundle\n'
        'LABEL dev.cage.artifact.version=v0\n'
        '\n'
        f'COPY {bundle_path.name} {BUNDLE_ROOT}\n'
    )
    return {
        'baseImage': base_image,
        'bundlePath': str(bundle_path),
        'outputTag': output_tag,
        'suggestedDockerfile': dockerfile_content,
    }


def _artifact_metadata(
    *,
    bundle: Path,
    tag: str,
    application: dict[str, Any],
    manifest: dict[str, Any],
    graph: dict[str, Any],
    runtime: dict[str, Any],
    launch: dict[str, Any],
    base_image: str,
    image_graphics: str,
) -> dict[str, Any]:
    return {
        'schemaVersion': ARTIFACT_IMAGE_SCHEMA_VERSION,
        'imageType': 'runnable-application-image',
        'imageGraphics': image_graphics,
        'application': application,
        'runtime': {
            **_runtime_summary(runtime),
            'baseImage': base_image,
            'localImage': runtime.get('localImage'),
        },
        'recipe': {
            'schemaVersion': manifest.get('schemaVersion'),
            'path': 'manifest.cage.json',
        },
        'launch': launch,
        'graphics': graph.get('graphics', {}),
        'compatibility': graph.get('compatibility', {}),
        'state': {
            **(manifest.get('state') or {'defaultPersistence': 'persistent'}),
            'path': STATE_ROOT,
        },
        'exports': {
            'path': EXPORTS_ROOT,
            'declared': manifest.get('exports', []),
        },
        'layout': {
            'bundle': BUNDLE_ROOT,
            'state': STATE_ROOT,
            'exports': EXPORTS_ROOT,
            'entrypoint': APP_LAUNCHER,
        },
        'sourceBundle': {
            'path': str(bundle),
            'graph': 'metadata/graph.json',
            'provenance': 'metadata/provenance.json',
        },
        'targetImage': {
            'tag': tag,
        },
    }


def _runtime_summary(runtime: dict[str, Any]) -> dict[str, Any]:
    keys = [
        'provider', 'version', 'requestedVersion', 'resolvedVersion',
        'family', 'runner', 'runnerVersion', 'packageVersion',
        'launcher', 'launcherVersion', 'runtimeUsable', 'environment',
    ]
    return {key: runtime[key] for key in keys if key in runtime and runtime[key] is not None}


def _oci_labels(application: dict[str, Any], runtime: dict[str, Any], base_image: str) -> dict[str, str]:
    return {
        'org.opencontainers.image.title': str(application.get('name', 'cage-application')),
        'org.opencontainers.image.version': str(application.get('version', '')),
        'org.opencontainers.image.description': 'Cage runnable application image',
        'io.cage.schema': ARTIFACT_IMAGE_SCHEMA_VERSION,
        'io.cage.app.name': str(application.get('name', '')),
        'io.cage.app.version': str(application.get('version', '')),
        'io.cage.runtime.provider': str(runtime.get('provider', '')),
        'io.cage.runtime.requestedVersion': str(runtime.get('requestedVersion', runtime.get('version', ''))),
        'io.cage.runtime.resolvedVersion': str(runtime.get('resolvedVersion', runtime.get('version', ''))),
        'io.cage.runtime.baseImage': base_image,
        'io.cage.runner': str(runtime.get('runner', '')),
        'io.cage.launcher': str(runtime.get('launcher', '')),
    }


def _containerfile(
    base_image: str,
    labels: dict[str, str],
    environment: dict[str, str] | None = None,
    *,
    graphics: str = 'headless',
    linux_outputs: list[str] | None = None,
) -> str:
    label_lines = '\n'.join(
        f'LABEL {key}={_docker_quote(value)}' for key, value in labels.items()
    )
    environment_lines = ''.join(
        f'ENV {key}={_docker_quote(value)}\n'
        for key, value in sorted((environment or {}).items())
    )
    lifecycle = f'ENV CAGE_APP_LAUNCHER={APP_LAUNCHER}\n'
    if graphics == 'headless':
        lifecycle += 'ENV CAGE_EXIT_WHEN_DONE=true\n'
    return (
        f'FROM {base_image}\n\n'
        f'{label_lines}\n\n'
        f'{environment_lines}'
        f'ENV CAGE_BUNDLE={BUNDLE_ROOT} \\\n'
        f'    CAGE_STATE={STATE_ROOT} \\\n'
        f'    CAGE_EXPORTS={EXPORTS_ROOT} \\\n'
        f'    WINEPREFIX={STATE_ROOT}/prefix \\\n'
        f'    CAGE_GRAPHICS={graphics} \\\n'
        f'    CAGE_SESSION_MODE={graphics}\n\n'
        + ("RUN rm -rf -- " + " ".join(shlex.quote(path) for path in linux_outputs) + "\nADD linux-state.tar /\n" if linux_outputs else "")
        + f'COPY bundle {BUNDLE_ROOT}\n'
        f'COPY cage-app-launch {APP_LAUNCHER}\n'
        f'RUN chmod +x {APP_LAUNCHER} && mkdir -p {STATE_ROOT} {EXPORTS_ROOT}\n'
        f'VOLUME ["{STATE_ROOT}", "{EXPORTS_ROOT}"]\n'
        f'{lifecycle}'
    )

_INITIAL_PREFIX = '''python3 - <<'INIT'
import fcntl
import os
from pathlib import Path
import shutil
import tempfile

prefix = Path(os.environ["WINEPREFIX"])
prefix.parent.mkdir(parents=True, exist_ok=True)
fd = os.open(prefix.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
fcntl.flock(fd, fcntl.LOCK_EX)
if not os.path.lexists(prefix):
    with tempfile.TemporaryDirectory(dir=prefix.parent) as stage:
        candidate = Path(stage) / "prefix"
        shutil.copytree(Path(os.environ["CAGE_BUNDLE"]) / "prefix", candidate, symlinks=True)
        if not (candidate / "drive_c").is_dir() or (candidate / "drive_c").is_symlink():
            raise SystemExit("Incomplete application seed")
        if os.path.lexists(prefix):
            raise SystemExit("Prefix occupied during initialization; data retained")
        candidate.rename(prefix)
if prefix.is_symlink() or (prefix / "drive_c").is_symlink() or not (prefix / "drive_c").is_dir():
    raise SystemExit("Incomplete or linked Wine prefix; data retained")
INIT
'''


def _launcher_script(compatibility: dict, *, managed=False) -> str:
    environment = compatibility_environment(compatibility.get("requestedPolicy"))
    prefix = '"${CAGE_MANAGED_PREFIX:?missing managed generation}"' if managed else '"${WINEPREFIX:-${CAGE_STATE}/prefix}"'
    return f'''#!/usr/bin/env bash
set -euo pipefail

export CAGE_BUNDLE="${{CAGE_BUNDLE:-{BUNDLE_ROOT}}}"
export CAGE_STATE="${{CAGE_STATE:-{STATE_ROOT}}}"
export CAGE_EXPORTS="${{CAGE_EXPORTS:-{EXPORTS_ROOT}}}"
export WINEPREFIX={prefix}
export CAGE_GRAPH="${{CAGE_GRAPH:-${{CAGE_BUNDLE}}/metadata/graph.json}}"
mkdir -p "$CAGE_STATE" "$CAGE_EXPORTS"

{"" if managed else _INITIAL_PREFIX}

if [ "${{CAGE_GRAPHICS:-headless}}" = selkies ] || [ "${{CAGE_GRAPHICS:-headless}}" = desktop ]; then
  /usr/local/libexec/cage-select-wine-graphics
fi

exec python3 - "$@" <<'PY'
import json
import os
import sys

bundle = os.environ.get("CAGE_BUNDLE", "{BUNDLE_ROOT}")
graph_path = os.environ.get("CAGE_GRAPH", os.path.join(bundle, "metadata", "graph.json"))
with open(graph_path, "r", encoding="utf-8") as handle:
    graph = json.load(handle)
runtime = graph.get("runnerRuntime", {{}})
launch = graph.get("launch", {{}})
os.environ.update({environment!r})

launcher = runtime.get("launcher", "wine")
if launcher == "wine":
    executable = "wine"
else:
    raise SystemExit(f"unsupported Cage launcher: {{launcher}}")
for key, value in (launch.get("env") or {{}}).items():
    os.environ[str(key)] = str(value)
command = [executable, launch.get("entrypoint", "")] + list(launch.get("args") or []) + sys.argv[1:]
if not command[1]:
    raise SystemExit("Cage launch entrypoint is missing")
os.execvp(command[0], command)
PY
'''


def _select_engine(engine: str | None) -> str | None:
    candidates = [engine] if engine else ['podman', 'docker']
    for candidate in candidates:
        if candidate and shutil.which(candidate):
            return candidate
    return None


def _result(
    *,
    success: bool,
    plan: dict[str, Any],
    engine: str,
    context: Path | None,
    command: list[str],
    exit_code: int | None,
    stdout: str,
    stderr: str,
    error: str | None,
) -> dict[str, Any]:
    result = {
        'schemaVersion': OCI_EXPORT_RESULT_SCHEMA_VERSION,
        'success': success,
        'tag': plan.get('tag'),
        'engine': engine,
        'context': str(context) if context is not None else None,
        'command': command,
        'exitCode': exit_code,
        'stdout': stdout,
        'stderr': stderr,
        'plan': plan,
    }
    if error:
        result['error'] = error
    return result


def _digest_from_repo_digests(repo_digests: list[str]) -> str | None:
    for ref in repo_digests:
        if '@sha256:' in ref:
            return 'sha256:' + ref.split('@sha256:', 1)[1]
    return None


def _image_verification_result(
    *,
    image_ref: str,
    engine: str,
    image: dict[str, Any] | None,
    artifact: dict[str, Any] | None,
    checks: list[dict[str, Any]],
    errors: list[str],
    warnings: list[str],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    valid = not errors and bool(checks or artifact is not None)
    result = {
        'schemaVersion': OCI_IMAGE_VERIFICATION_SCHEMA_VERSION,
        'success': valid,
        'valid': valid,
        'imageRef': image_ref,
        'engine': engine,
        'image': image,
        'artifactMetadata': artifact,
        'checks': checks,
        'errors': errors,
        'warnings': warnings,
    }
    if extra:
        result.update(extra)
    return result


def _runtime_image(runtime: dict[str, Any]) -> str:
    image = runtime.get('image') or runtime.get('ociImage')
    if not image:
        raise OCIExportError('bundle graph does not contain a runner runtime image')
    return str(image)


def _verification_error_text(verification: dict[str, Any]) -> str:
    errors = verification.get('errors') or []
    if errors:
        return '; '.join(str(error) for error in errors)
    return 'verification failed'


def _docker_quote(value: str) -> str:
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def _load_json(bundle: Path, rel: str) -> dict[str, Any]:
    return json.loads((bundle / rel).read_text(encoding='utf-8'))


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + '\n', encoding='utf-8')
