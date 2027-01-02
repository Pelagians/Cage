"""Expand reviewed, offline dependency descriptions into ordinary Cage modules."""
from __future__ import annotations

from copy import deepcopy
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tempfile

from builder.compatibility_history import _plan_contract
from builder.pipeline import build_plan
from core.manifest import Manifest, ManifestError
from core.manifest.helpers import _load_strict_yaml
from core.sources import sha256_file, verify_manifest_sources
from core.windows_paths import WindowsPathError, split_path
from compat.static_analysis import AnalysisError, MACHINES, pe_identity


CATALOG = 'cage.dependency-catalog/v1'
LOCK = 'cage.dependency-lock/v1'
AUTHORIZATION = 'cage.dependency-use-authorization/v1'
SHA256 = re.compile(r'[a-f0-9]{64}\Z')
EXACT_IMAGE = re.compile(r'[^@\s]+@sha256:[a-f0-9]{64}\Z')
REFERENCE = re.compile(r'([a-z0-9][a-z0-9._-]{0,62})@([a-zA-Z0-9][a-zA-Z0-9._+-]{0,62})/(x86|amd64|neutral)\Z')
POLICIES = {'redistributable', 'synthetic-fixture', 'bring-your-own-installer', 'bring-your-own-licensed-media'}
RESTRICTED = {'bring-your-own-installer', 'bring-your-own-licensed-media'}
SUPPORTED = {'install', 'registry', 'extract', 'files', 'dll', 'check', 'windows-service'}
MAX_DOCUMENT_BYTES = 2 * 1024**2


def read_document(path, *, expected=None):
    try:
        with Path(path).open('rb') as stream:
            data = stream.read(MAX_DOCUMENT_BYTES + 1)
    except OSError as exc:
        raise ManifestError(f'cannot read dependency document: {path}: {exc.strerror}') from exc
    if len(data) > MAX_DOCUMENT_BYTES:
        raise ManifestError('dependency document exceeds 2 MiB')
    digest = hashlib.sha256(data).hexdigest()
    if expected is not None and expected != digest:
        raise ManifestError(f'dependency document SHA-256 mismatch: {path}')

    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ManifestError(f'duplicate dependency field: {key}')
            result[key] = value
        return result

    try:
        text = data.decode('utf-8')
        value = (_load_strict_yaml(text) if Path(path).suffix in {'.yaml', '.yml'}
                 else json.loads(text, object_pairs_hook=unique))
    except (ValueError, RecursionError) as exc:
        raise ManifestError(f'invalid dependency document: {path}') from exc
    if not isinstance(value, dict):
        raise ManifestError('dependency document must be an object')
    return value, digest


def _ref(value):
    match = REFERENCE.fullmatch(value) if isinstance(value, str) else None
    if not match:
        raise ManifestError('dependency must be pinned as name@version/x86, /amd64 or /neutral')
    return match.groups()


def _strings(row, field):
    value = row.get(field, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ManifestError(f'dependency {field} must be a list of strings')
    return value


def _native_operations(operations):
    if not isinstance(operations, list) or len(operations) > 512:
        raise ManifestError('expected a bounded list of native operations')
    for operation in operations:
        if (not isinstance(operation, dict) or not isinstance(operation.get('type'), str)
                or operation['type'] not in SUPPORTED):
            raise ManifestError('unsupported locked dependency operation')
        if 'defaults' in operation:
            raise ManifestError('locked operations require explicit fields rather than module defaults')
        if operation['type'] == 'windows-service':
            from core.modules.base import ModuleError
            from core.modules.windows_service import validate_service
            try:
                validate_service(operation, 'windows-service')
            except ModuleError as exc:
                raise ManifestError(str(exc)) from exc
        if operation['type'] == 'check':
            file_check = operation.get('file')
            if ('command' in operation or not isinstance(file_check, dict)
                    or not isinstance(file_check.get('path'), str)):
                raise ManifestError('locked checks must verify a prefix file')
            try:
                drive, parts = split_path(file_check.get('path', ''))
            except WindowsPathError as exc:
                raise ManifestError('locked checks must verify a prefix file') from exc
            if drive != 'C' or not parts:
                raise ManifestError('locked checks must verify a prefix file below C:/')
        if operation['type'] == 'install':
            environment = operation.get('environment', {})
            if not isinstance(environment, dict) or any(
                    name.startswith(('LD_', 'DYLD_', 'CAGE_', 'BASH_'))
                    or name in {'PATH', 'HOME', 'DISPLAY', 'XAUTHORITY', 'ENV', 'WINEPREFIX', 'WINEARCH', 'WINELOADER',
                                'WINESERVER', 'WINEDLLPATH'}
                    for name in environment):
                raise ManifestError('locked installer environment may not replace the execution boundary')
            if type(operation.get('timeout')) is not int or not 1 <= operation['timeout'] <= 1800:
                raise ManifestError('locked installers require a bounded timeout of 1 to 1800 seconds')
            if operation.get('settleWine') is not True:
                raise ManifestError('locked installers must settle the Wine prefix')
            if operation.get('expectedExitCodes', [0]) != [0]:
                raise ManifestError('locked installers require exit zero; POSIX status cannot verify Windows restart codes')
        if operation['type'] == 'extract':
            if operation.get('backend') not in (None, 'python-zipfile', 'python-tarfile'):
                raise ManifestError('locked extraction supports local ZIP, TAR and pinned CAB members')
            if not isinstance(operation.get('source'), str) or operation['source'].lower().endswith('.iso'):
                raise ManifestError('locked extraction supports local ZIP, TAR and pinned CAB members')


def _lower_catalog_operations(operations):
    if not isinstance(operations, list) or len(operations) > 512:
        raise ManifestError('expected a bounded list of operations')
    from builder.bottles_fonts import font_operations
    lowered = []
    for operation in operations:
        if isinstance(operation, dict) and operation.get('type') == 'font':
            lowered.extend(font_operations(operation))
        else:
            lowered.append(operation)
    return lowered


def _catalog(catalog):
    if set(catalog) != {'schemaVersion', 'dependencies'} or catalog['schemaVersion'] != CATALOG:
        raise ManifestError('unsupported dependency catalog schema')
    rows = catalog['dependencies']
    if not isinstance(rows, dict) or not 1 <= len(rows) <= 256:
        raise ManifestError('catalog requires 1 to 256 exact dependency definitions')
    for key, row in rows.items():
        _ref(key)
        required = {'operations', 'verify'}
        if not isinstance(row, dict) or not required <= row.keys() or row.keys() - required - {
                'requires', 'conflicts', 'replaces', 'sources', 'provides', 'preflight'}:
            raise ManifestError(f'invalid dependency definition: {key}')
        if any(re.fullmatch(r'[a-z0-9._+-]{1,128}\.dll', dll) is None for dll in _strings(row, 'provides')):
            raise ManifestError(f'{key} provides requires lowercase DLL basenames')
        for other in _strings(row, 'requires') + _strings(row, 'conflicts') + _strings(row, 'replaces'):
            _ref(other)
            if other not in rows:
                raise ManifestError(f'unresolved dependency reference in {key}: {other}')
        _native_operations(_lower_catalog_operations(row['operations']))
        _native_operations(row['verify'])
        preflight = row.get('preflight', [])
        _native_operations(preflight)
        if any(op['type'] != 'check' or not (op['file'].get('sha256') or op['file'].get('exists') is False)
               for op in preflight):
            raise ManifestError(f'{key} preflight must check a hash or expected absence')
        if not any(op['type'] != 'check' for op in row['operations']) or not row['verify']:
            raise ManifestError(f'{key} requires a state-changing operation and result checks')
        removes_msi = any(op.get('action') == 'msi-remove' for op in row['operations'])
        for op in row['verify']:
            check = op.get('file', {})
            if op['type'] != 'check' or not (
                    (check.get('exists', True) is True and check.get('sha256'))
                    or (removes_msi and check.get('exists') is False and not check.get('sha256'))):
                raise ManifestError(f'{key} requires a result hash or independently checked MSI removal')
        if not isinstance(row.get('sources', []), list):
            raise ManifestError(f'{key} sources must be a list')
    return rows


def _local_name(text):
    if not isinstance(text, str) or re.fullmatch(r'[A-Za-z0-9._ /+-]{1,240}', text) is None:
        raise ManifestError('locked inputs require workspace-relative portable paths')
    name = PurePosixPath(text)
    if name.is_absolute() or '..' in name.parts or name.as_posix() != text or text == '.':
        raise ManifestError(f'unsafe path for locked input: {text}')
    return name


def _closure(manifest, workspace):
    workspace = Path(workspace).resolve()
    declarations = {}
    for source in manifest.sources:
        name = str(_local_name(source.path))
        if source.policy not in POLICIES or not SHA256.fullmatch(source.sha256 or '') or name in declarations:
            raise ManifestError(f'locked input needs one explicit policy and SHA-256: {name}')
        declarations[name] = {'path': name, 'sha256': source.sha256, 'policy': source.policy}
        path = workspace / name
        if not path.is_file() or path.resolve() != path:
            raise ManifestError(f'locked input must be a regular file without symbolic links: {name}')
    report = verify_manifest_sources(manifest, workspace=workspace)
    if not report['valid']:
        raise ManifestError('dependency closure verification failed: ' + '; '.join(report['errors']))
    for item in report['items']:
        name = str(_local_name(item['source']))
        if name not in declarations or item['status'] != 'verified' or item['sha256'] != declarations[name]['sha256']:
            raise ManifestError(f'input requires a matching declaration and in-operation SHA-256: {name}')
    for module in manifest.modules:
        if module.type == 'install' and (module.source not in declarations or not module.sha256):
            raise ManifestError('locked installers must use original, explicitly pinned local workspace files')
        if module.type == 'files' and any('source' in row and row.get('mode') == 'merge' for row in module.mappings):
            raise ManifestError('locked file inputs must use individual files')
    return [declarations[key] for key in sorted(declarations)], report


def _verify_architecture(operations, expected, workspace, prefix_arch):
    if prefix_arch == 'win32' and expected == 'amd64':
        raise ManifestError('AMD64 dependency cannot enter a win32 prefix')
    for op in operations:
        if op['type'] == 'extract' and op.get('members') and op['target'].lower().endswith('.dll'):
            target = op['target'].replace('\\', '/').lower()
            directory = target.rsplit('/', 1)[0]
            placement = {'c:/windows/syswow64': 'x86', 'c:/windows/system32':
                         'amd64' if prefix_arch == 'win64' else 'x86'}.get(directory)
            if op.get('peArchitecture') != expected or (placement and placement != expected):
                raise ManifestError('CAB DLL architecture does not match the dependency and target directory')
            if directory == 'c:/windows/syswow64' and prefix_arch != 'win64':
                raise ManifestError('SysWOW64 placement requires a win64 prefix')
            continue
        if op['type'] in {'install', 'windows-service'}:
            path = Path(workspace) / _local_name(op['source'])
            if op['type'] == 'windows-service':
                if op['architecture'] != expected or _file_machine(path) != expected:
                    raise ManifestError('servicing helper architecture does not match the dependency pin')
                if op['action'] not in {'exe', 'msi-install'}:
                    continue
                path = Path(workspace) / _local_name(op['payload'])
            mechanism = op.get('installer', path.suffix.lower().removeprefix('.'))
            if op.get('action') == 'msi-install' or mechanism == 'msi':
                tool = shutil.which('msiinfo')
                if not tool:
                    raise ManifestError('MSI locking needs the offline msiinfo summary parser')
                try:
                    text = subprocess.check_output([tool, 'suminfo', str(path.absolute())], text=True, timeout=15)
                except (subprocess.SubprocessError, OSError) as exc:
                    raise ManifestError(f'cannot verify MSI package architecture: {path.name}') from exc
                match = re.search(r'^Template:\s*([^;\r\n]+)(?:;|$)', text, re.MULTILINE)
                actual = {'Intel': 'x86', 'x64': 'amd64'}.get(match[1].strip()) if match else None
                if op.get('action') == 'msi-install':
                    try:
                        properties = subprocess.check_output([tool, 'export', str(path.absolute()), 'Property'],
                                                             text=True, timeout=15)
                    except (subprocess.SubprocessError, OSError) as exc:
                        raise ManifestError('cannot identify MSI ProductCode') from exc
                    codes = [line.split('\t')[1].strip().upper() for line in properties.splitlines()
                             if line.startswith('ProductCode\t')]
                    if codes != [op['productCode'].upper()]:
                        raise ManifestError('MSI ProductCode differs from the reviewed operation')
            else:
                actual = _file_machine(path)
        elif op['type'] == 'dll' and op.get('install'):
            source = op['install']
            actual = _file_machine(Path(workspace) / _local_name(source['source']))
            placement = 'x86' if source['target'] == 'syswow64' or prefix_arch == 'win32' else 'amd64'
            if actual != placement:
                raise ManifestError(f'{actual} DLL cannot be placed in {source["target"]} of a {prefix_arch} prefix')
        else:
            continue
        if actual != expected:
            raise ManifestError(f'installer/DLL architecture is {actual or "unknown"}; dependency requires {expected}')


def _file_machine(path):
    try:
        with path.open('rb') as stream:
            _, machine, *_ = pe_identity(stream.read(1024 * 1024))
    except (OSError, AnalysisError) as exc:
        raise ManifestError(f'cannot verify PE architecture: {path.name}') from exc
    return MACHINES.get(machine)


def _manifest(raw, *, target='container'):
    raw = deepcopy(raw)
    if isinstance(raw.get('compatibility'), dict):
        raw['compatibility'].pop('schemaVersion', None)
    manifest = Manifest.from_dict(raw)
    runtime = manifest.runtime
    if (runtime.provider not in {'wine', 'staging'}
            or manifest.build.network != 'none'
            or manifest.compatibility.get('arch') not in ('win32', 'win64')):
        raise ManifestError('locked dependencies require pinned Wine, explicit prefix architecture and an offline build')
    if target == 'container' and not EXACT_IMAGE.fullmatch(runtime.image or ''):
        raise ManifestError('container dependency locks require an exact OCI manifest digest')
    _native_operations(raw.get('modules', []))
    return manifest


def _desktop_contract(manifest, target):
    if target == 'container':
        manifest.require_container_build()
        return None
    if target not in {'flatpak', 'appimage'}:
        raise ManifestError('unsupported native dependency target')
    from builder.flatpak import eager_target
    runtime = eager_target(manifest, target, locked_dependencies=True)
    return {'format': target, 'target': runtime}


def compile_lock(raw, catalog, catalog_sha256, config_sha256, workspace, *, target='container', recipe_dir=None):
    rows = _catalog(catalog)
    if not isinstance(catalog_sha256, str) or not SHA256.fullmatch(catalog_sha256):
        raise ManifestError('catalog requires an exact SHA-256')
    if ((target == 'container' and (not isinstance(config_sha256, str) or not SHA256.fullmatch(config_sha256)))
            or (target != 'container' and config_sha256 is not None)):
        raise ManifestError('container locks require the OCI config SHA-256; desktop locks use native bindings')
    raw = deepcopy(raw)
    ordered = raw.pop('modules', None)
    if not isinstance(ordered, list):
        raise ManifestError('dependency recipe requires an ordered modules list')
    compatibility = raw.get('compatibility')
    if not isinstance(compatibility, dict) or compatibility.get('arch') not in ('win32', 'win64'):
        raise ManifestError('locked dependencies require explicit prefix architecture')
    architecture = compatibility['arch']
    modules, events, active, installed = [], [], set(), {}
    sources = raw.setdefault('sources', [])
    if not isinstance(sources, list):
        raise ManifestError('dependency sources must be a list')

    def resolve(reference, *, explicit=False):
        name, _, arch = _ref(reference)
        if architecture == 'win32' and arch == 'amd64':
            raise ManifestError(f'AMD64 dependency cannot enter a win32 prefix: {reference}')
        slot = (name, arch)
        previous = installed.get(slot)
        if previous == reference:
            if explicit:
                raise ManifestError(f'explicit dependency is already installed: {reference}')
            return
        if slot in active:
            raise ManifestError(f'dependency prerequisite cycle: {reference}')
        row = rows.get(reference)
        if row is None:
            raise ManifestError(f'unresolved dependency: {reference}')
        if previous and (not explicit or previous not in row.get('replaces', [])):
            raise ManifestError(f'{reference} would implicitly replace active dependency {previous}')
        active.add(slot)
        for prior in row.get('requires', []):
            resolve(prior)
        for other in installed.values():
            if other != previous and (other in row.get('conflicts', []) or reference in rows[other].get('conflicts', [])):
                raise ManifestError(f'conflicting dependencies: {reference} and {other}')
        if previous and any(previous in rows[other].get('requires', []) for other in installed.values() if other != previous):
            raise ManifestError(f'cannot replace {previous}; an active dependency requires that exact version')
        if previous:
            old_products = {op['productCode'].upper() for op in rows[previous]['operations']
                            if op.get('action') == 'msi-install'}
            service = [op for op in row['operations'] if op['type'] == 'windows-service']
            first_install = next((i for i, op in enumerate(service) if op['action'] == 'msi-install'), len(service))
            retired = {op['productCode'].upper() for op in service[:first_install] if op['action'] == 'msi-remove'}
            if not old_products <= retired:
                raise ManifestError(f'replacement of {previous} requires removing its exact MSI product first')
        start = len(modules)
        prerequisite_checks = [check for prior in row.get('requires', []) for check in rows[prior]['verify']]
        modules.extend(deepcopy(prerequisite_checks + row.get('preflight', [])
                                + _lower_catalog_operations(row['operations']) + row['verify']))
        if len(modules) > 512:
            raise ManifestError('dependency resolution exceeds the 512-operation limit')
        for source in row.get('sources', []):
            if source not in sources:
                sources.append(deepcopy(source))
        installed[slot] = reference
        active.remove(slot)
        events.append({'dependency': reference, 'moduleStart': start, 'moduleEnd': len(modules), 'replaces': previous})

    for operation in ordered:
        if isinstance(operation, dict) and operation.get('type') == 'dependency':
            if set(operation) != {'type', 'ref'}:
                raise ManifestError('dependency marker must contain exactly type and ref')
            resolve(operation['ref'], explicit=True)
        else:
            modules.append(operation)
        if len(modules) > 512:
            raise ManifestError('dependency resolution exceeds the 512-operation limit')
    if not events:
        raise ManifestError('recipe has no explicit dependency markers')
    raw['modules'] = modules
    manifest = _manifest(raw, target=target)
    desktop = _desktop_contract(manifest, target)
    binding = {'desktopConstruction': desktop} if desktop else {'runnerConfigSha256': config_sha256}
    if manifest.local_icon:
        root = Path(workspace).resolve()
        folder = Path(recipe_dir or workspace).resolve()
        if not folder.is_relative_to(root):
            raise ManifestError('locked desktop.icon requires a recipe inside the workspace')
        if folder != root:
            binding['recipeDirectory'] = str(_local_name(folder.relative_to(root).as_posix()))
        manifest = manifest.bind_local_icon(folder)
    closure, report = _closure(manifest, workspace)
    if desktop and any(row['policy'] in RESTRICTED for row in closure):
        raise ManifestError('native dependency qualification currently admits cleared local inputs only')
    for event in events:
        _verify_architecture(modules[event['moduleStart']:event['moduleEnd']],
                             _ref(event['dependency'])[2], workspace, architecture)
    # Dependency events cover the expanded services. Check recipe services separately.
    for op in ordered:
        if op['type'] == 'windows-service':
            _verify_architecture([op], op['architecture'], workspace, architecture)
    # PE and MSI inspection reads mutable workspace files. Recheck after those probes.
    if any(op['type'] in {'install', 'windows-service', 'dll'} for op in modules):
        report = verify_manifest_sources(manifest, workspace=workspace)
    return {'schemaVersion': LOCK, 'catalogSha256': catalog_sha256,
            **binding, 'manifest': manifest.to_dict(),
            'dependencyEvents': events, 'inputs': closure,
            **_plan_contract(manifest, manifest.runtime.image, None, report, desktop=desktop)}


def read_lock(path, digest, workspace, authorization, *, target='container'):
    value, observed = read_document(path, expected=digest)
    if value.get('schemaVersion') != LOCK or not isinstance(value.get('manifest'), dict):
        raise ManifestError('invalid locked dependency construction')
    config = value.get('runnerConfigSha256')
    manifest = _manifest(value['manifest'], target=target)
    desktop = _desktop_contract(manifest, target)
    if ((target == 'container' and (not isinstance(config, str) or not SHA256.fullmatch(config)
                                    or 'desktopConstruction' in value))
            or (desktop and (desktop != value.get('desktopConstruction') or config is not None))):
        raise ManifestError('lock runtime or desktop format differs from the requested construction')
    if manifest.local_icon:
        if 'sha256' not in manifest.local_icon:
            raise ManifestError('unpinned local desktop.icon; regenerate with cage dependency lock')
        folder = Path(workspace).resolve()
        if 'recipeDirectory' in value:
            folder /= _local_name(value['recipeDirectory'])
            if folder.resolve() != folder:
                raise ManifestError('linked recipe directory for locked desktop.icon')
        manifest = manifest.bind_local_icon(folder)
    current, report = _closure(manifest, workspace)
    plan = _plan_contract(manifest, manifest.runtime.image, None, report, desktop=desktop)
    if current != value.get('inputs') or any(value.get(key) != expected for key, expected in plan.items()):
        raise ManifestError('locked dependency input or operation contract changed')
    events = value.get('dependencyEvents')
    if not isinstance(events, list) or not events:
        raise ManifestError('locked dependency events are missing')
    end = 0
    for event in events:
        if not isinstance(event, dict) or set(event) != {'dependency', 'moduleStart', 'moduleEnd', 'replaces'}:
            raise ManifestError('invalid locked dependency event')
        start, stop = event['moduleStart'], event['moduleEnd']
        if type(start) is not int or type(stop) is not int or not end <= start < stop <= len(manifest.modules):
            raise ManifestError('invalid locked dependency event range')
        _, _, arch = _ref(event['dependency'])
        end = stop
        _verify_architecture(value['manifest']['modules'][start:stop], arch, workspace, manifest.compatibility['arch'])
    if any(row['policy'] in RESTRICTED for row in current):
        if desktop:
            raise ManifestError('native dependency qualification currently admits cleared local inputs only')
        if authorization is None:
            raise ManifestError('restricted inputs require a local dependency use authorization')
        approval, _ = read_document(authorization)
        if (approval.get('schemaVersion') != AUTHORIZATION or approval.get('lockSha256') != observed
                or approval.get('operation') != 'install-and-run-on-linux-wine'
                or not isinstance(approval.get('reviewReference'), str) or not approval['reviewReference'].strip()):
            raise ManifestError('authorization does not cover this exact dependency lock and use')
    return manifest, config, current, events


def observed_dependencies(bundle, events, lock_sha256, manifest):
    """Bind checked operation results to the exact lock after a successful build."""
    evidence = bundle / 'metadata/step-evidence.json'
    evidence, evidence_sha256 = read_document(evidence)
    # The bundle is writable by build processes. Recompile from the locked
    # manifest instead of treating a second file in that bundle as authority.
    phases = build_plan(manifest)
    steps = evidence.get('steps')
    if (not isinstance(steps, list) or len(steps) != len(phases)
            or any(not isinstance(step, dict) or step.get('attempted') is not True
                   or step.get('success') is not True
                   or any(step.get(k) != phase.get(k) for k in ('id', 'moduleIndex', 'moduleType'))
                   or type(step.get('moduleIndex')) is not type(phase.get('moduleIndex'))
                   for phase, step in zip(phases, steps))):
        raise ManifestError('no complete observed operations for locked build')
    dependencies = []
    for event in events:
        operation_ids = []
        error = f'no complete observed operations for {event["dependency"]}'
        for phase, step in zip(phases, steps):
            index = phase.get('moduleIndex')
            if not isinstance(index, int) or not event['moduleStart'] < index <= event['moduleEnd']:
                continue
            operation_ids.append(step['id'])
            if phase.get('moduleType') != 'windows-service':
                continue
            receipt = step.get('windowsService')
            reboot = phase.get('metadata', {}).get('restart') == 'wine-reboot'
            if (not isinstance(receipt, dict) or receipt.get('expectedState') is not True
                    or receipt.get('windowsVersionRestored') is not True
                    or type(receipt.get('windowsCode')) is not int or receipt['windowsCode'] not in (0, 3010)
                    or receipt.get('restartRequested') is not (receipt['windowsCode'] == 3010)
                    or (reboot and receipt['restartRequested'] and receipt.get('restartCompleted') is not True)):
                raise ManifestError(error)
        if not operation_ids:
            raise ManifestError(error)
        dependencies.append({**event, 'operationIds': operation_ids})
    return {'schemaVersion': 'cage.dependency-construction/v1', 'lockSha256': lock_sha256,
            'stepEvidenceSha256': evidence_sha256, 'dependencies': dependencies}


@contextmanager
def staged_inputs(workspace, inputs):
    """Mount only the approved inputs, copied and rehashed before container use."""
    with tempfile.TemporaryDirectory(prefix='cage-dependency-inputs-') as folder:
        root = Path(folder)
        for item in inputs:
            relative = _local_name(item['path'])
            source, target = Path(workspace) / relative, root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as stream:
                if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                    raise ManifestError(f'locked input is no longer a regular file: {relative}')
                with target.open('xb') as output:
                    shutil.copyfileobj(stream, output)
            if sha256_file(target) != item['sha256']:
                raise ManifestError(f'locked input changed while staging: {relative}')
        yield root
