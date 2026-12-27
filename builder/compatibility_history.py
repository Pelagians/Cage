"""Plan identities for ordered construction; these are never cache receipts."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from builder.pipeline import build_plan
from core.manifest import ManifestError
from core.sources import sha256_file, verify_manifest_sources
from foundations.identity import canonical


def _digest(record):
    return hashlib.sha256(canonical(record)).hexdigest()


def plan_history(manifest, image, foundation, workspace, *, desktop=None):
    return plan_contract(manifest, image, foundation, workspace, desktop=desktop)['history']


def plan_contract(manifest, image, foundation, workspace, *, desktop=None):
    """Bind the ordered history and operation digest to the same fresh compilation."""
    if desktop is None and (not image or not re.fullmatch(r'[^@\s]+@sha256:[a-f0-9]{64}', image)):
        raise ManifestError('ordered history requires an exact OCI manifest digest')
    sources = verify_manifest_sources(manifest, workspace=workspace)
    if not sources['valid']:
        raise ManifestError('ordered history source verification failed: ' + '; '.join(sources['errors']))
    if foundation is None:
        chocolatey = next((module for module in manifest.modules if module.type == 'chocolatey'), None)
        if chocolatey is not None:
            foundation = chocolatey._runtime_artifact()
    operations = build_plan(manifest)
    initial_phases = {'prepare-build', 'prefix-seed', 'init-prefix', 'foundation-check'}
    baseline = {'image': image, 'runtime': manifest.runtime.to_dict(), 'build': manifest.build.to_dict(),
                'foundation': foundation, 'prefixArchitecture': manifest.compatibility.get('arch'),
                'initialization': [op for op in operations if op['phase'] in initial_phases
                                   and (op['phase'] == 'prepare-build' or foundation is None)]}
    if desktop is not None:
        baseline['desktopConstruction'] = desktop
    root = parent = _digest(baseline)
    stages = []
    indexed_sources = {}
    for source in sources['items']:
        if source['location'].startswith('modules['):
            index = int(source['location'].split(']', 1)[0][len('modules['):]) + 1
            observed = source.get('sha256')
            if observed is None and source.get('resolvedPath') and Path(source['resolvedPath']).is_file():
                observed = sha256_file(Path(source['resolvedPath']))
            indexed_sources.setdefault(index, []).append({
                'location': source['location'], 'source': source['source'],
                'observedSha256': observed, 'status': source['status'],
            })
    for operation in operations:
        if operation['phase'] in initial_phases:
            continue  # Exact prepared foundation or bare initialization is the root.
        index = operation.get('moduleIndex')
        inputs = indexed_sources.get(index, [])
        spec = {'parentSha256': parent, 'operation': operation, 'inputs': inputs}
        stage = _digest(spec)
        stages.append({'operationId': operation['id'], 'parentSha256': parent,
                       'operationSha256': _digest(operation), 'planSha256': stage, 'inputs': inputs})
        parent = stage
    history = {'schemaVersion': 'cage.ordered-construction-plan/v1', 'rootSha256': root,
               'startingFoundation': 'prepared' if foundation is not None else 'bare-wine',
               'stages': stages, 'terminalSha256': parent, 'verifiedResult': False}
    return {'history': history, 'operationsSha256': _digest(operations)}
