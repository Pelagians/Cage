"""Compile a deliberately small subset of an operator-supplied Bottles manifest."""
from core.compatibility import DLL_OVERRIDE_VALUES
from core.manifest import ManifestError
from builder.dependency_lock import CATALOG, _catalog, read_document


def import_bottles(path, review_path, review_sha256):
    review, _ = read_document(review_path, expected=review_sha256)
    if set(review) != {'schemaVersion', 'manifestSha256', 'ref', 'installerBindings', 'verify'} or (
            review['schemaVersion'] != 'cage.bottles-import-review/v1'):
        raise ManifestError('unsupported Bottles import review')
    if not isinstance(review['manifestSha256'], str):
        raise ManifestError('Bottles import requires an exact local manifest digest')
    manifest, _ = read_document(path, expected=review['manifestSha256'])
    if manifest.get('Dependencies') or manifest.get('Conflicts'):
        raise ManifestError('Bottles dependency names and conflicts need separately reviewed exact Cage pins')
    steps = manifest.get('Steps')
    bindings = review['installerBindings']
    if not isinstance(steps, list) or not 1 <= len(steps) <= 128 or not isinstance(bindings, dict):
        raise ManifestError('Bottles import requires bounded steps and reviewed installer bindings')
    used = set()
    operations, sources = [], []
    for index, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ManifestError(f'unsupported Bottles step {index}')
        action = step.get('action')
        if action == 'override_dll' and set(step) == {'action', 'dll', 'type'}:
            dll, policy = step['dll'], step['type']
            if not isinstance(dll, str) or not isinstance(policy, str) or policy not in DLL_OVERRIDE_VALUES:
                raise ManifestError(f'invalid DLL override at Bottles step {index}')
            operations.append({'type': 'dll', 'overrides': {dll: policy}})
            continue
        if action not in ('install_exe', 'install_msi') or set(step) - {
                'action', 'file_name', 'url', 'rename', 'file_checksum', 'file_size', 'arguments', 'environment'}:
            raise ManifestError(f'unsupported Bottles action or modifier at step {index}: {action}')
        binding = bindings.get(str(index))
        if (not isinstance(binding, dict) or set(binding) != {'source', 'args', 'timeout'}
                or not isinstance(binding['source'], dict) or not isinstance(binding['args'], list)):
            raise ManifestError(f'Bottles step {index} requires reviewed SHA-256 media and explicit arguments')
        source = binding['source']
        used.add(str(index))
        if source not in sources:
            sources.append(source)
        operations.append({'type': 'install', 'installer': 'exe' if action == 'install_exe' else 'msi',
                           'source': source.get('path'), 'sha256': source.get('sha256'),
                           'args': binding['args'], 'environment': step.get('environment', {}),
                           'timeout': binding['timeout'], 'settleWine': True})
    if used != set(bindings) or not isinstance(review['ref'], str):
        raise ManifestError('Bottles import review contains unused bindings or an invalid reference')
    result = {'schemaVersion': CATALOG, 'dependencies': {review['ref']: {
        'sources': sources, 'operations': operations, 'verify': review['verify']}}}
    _catalog(result)
    return result
