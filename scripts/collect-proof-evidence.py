#!/usr/bin/env python3
"""Collect proof records without traversing Wine drives or uploading user state."""
import argparse
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import traceback

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from artifact.storage import home_path, real_path
from scripts.qualification import _mounted, owned_work, check_space, retain_work, save_copy


PROOF_RECORDS = {'publisher-public.pem', 'baseline-config.xml', 'updated-config.xml',
                 'rollback-config.xml', 'persisted-config.xml'}
PRIVATE = {'state', 'data', 'package-cache', 'documents', 'native-symbols', 'prefix',
           'drive_c', 'home', 'repo', 'AppDir'}


def record(path):
    if path.parent.name == 'logs' and (path.name == 'failed-operation'
            or path.match('windows-service*.txt') or path.match('build-task-*.status')):
        return True
    if path.name.endswith('-profile.perf') and path.stat().st_size <= 16 * 1024**2:
        marker = path.with_suffix('.json')
        if marker.is_file() and not marker.is_symlink():
            try:
                metadata = json.loads(marker.read_text())
            except ValueError:
                return False
            with path.open('rb') as stream:
                return (isinstance(metadata, dict) and metadata.get('schemaVersion') == 'cage.shutdown-profile/v1'
                        and metadata.get('diagnosticOnly') is True and stream.read(8) == b'PERFILE2')
    return path.suffix in {'.json', '.log', '.png', '.sig'} or path.name in PROOF_RECORDS


def collect(source, destination, *, bundle=False, max_bytes=None):
    source, destination = (real_path(home_path(p)) for p in (source, destination))
    if destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('evidence source and destination must be separate')
    if 'CAGE_TEST_WORK' in os.environ and destination.is_relative_to(real_path(os.environ['CAGE_TEST_WORK'])):
        raise ValueError('proof destination must survive qualification')
    _mounted(source)
    _mounted(destination)

    def fail(error):
        raise error

    def save(path):
        nonlocal max_bytes
        if max_bytes is not None:
            max_bytes -= path.stat().st_size
            if max_bytes < 0:
                raise ValueError('proof exceeds collection budget')
        save_copy(path, destination / path.relative_to(source))

    # Never enumerate a bundle's build, prefix, runtime or application payload.
    if bundle:
        if any(real_path(destination / name).exists() for name in ('logs', 'metadata')):
            raise FileExistsError('expected fresh bundle evidence')
        for name in ('manifest.cage.json', 'runtime/runtime.json'):
            path = real_path(source / name)
            if path.is_file():
                save(path)
    for tree in ('logs', 'metadata') if bundle else ('',):
        start = real_path(source / tree)
        if tree == 'logs' and not start.exists():
            continue
        copied = False
        for directory, folders, files in os.walk(start, onerror=fail):
            root = Path(directory)
            if '.owner' in files and 'work' in folders:
                folders.clear()
                continue
            folders[:] = [name for name in folders if name not in PRIVATE and not (root / name).is_symlink()]
            for name in files:
                path = root / name
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                if tree == 'metadata' and path.suffix != '.json':
                    continue
                if not record(path):
                    continue
                save(path)
                copied = True
        if tree == 'metadata' and not copied:
            raise ValueError('no bundle metadata collected')
    steps = destination / 'metadata/step-evidence.json'
    if bundle and steps.is_file():
        for step in json.loads(steps.read_bytes())['steps']:
            if log := step.get('logPath'):
                target = real_path(destination / log)
                if not target.is_relative_to(destination / 'logs') or not target.is_file():
                    raise ValueError(f'missing saved step log: {log}')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--destination', type=Path, required=True)
    parser.add_argument('--max-bytes', type=int, help='retain scratch if the records exceed this budget')
    parser.add_argument('--bundle', action='store_true', help='collect only bundle metadata and build logs')
    parser.add_argument('--build', nargs=argparse.REMAINDER, metavar='ARG',
                        help='run cage build in owned scratch and save bundle records even on failure')
    args = parser.parse_args()
    status = 0
    if args.build is not None:
        source = real_path(home_path(args.source))
        work, _ = owned_work(source)
        if not args.build or source.exists() or real_path(home_path(args.destination)).is_relative_to(work):
            parser.error('expected a fresh owned bundle, separate evidence and cage build arguments')
        print(check_space(work), file=sys.stderr)
        status = subprocess.run([sys.executable, '-m', 'cage', 'build', *args.build,
                                 '--output', source.parent]).returncode
        if status and not source.exists():
            sys.exit(status)
    try:
        collect(args.source, args.destination, bundle=args.bundle or args.build is not None,
                max_bytes=args.max_bytes)
    except BaseException as failure:
        retain_work(failure)
        if status:
            traceback.print_exception(failure)
            sys.exit(status)
        raise
    sys.exit(status)


if __name__ == '__main__':
    main()
