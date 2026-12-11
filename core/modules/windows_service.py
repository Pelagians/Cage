"""Typed Windows servicing through a pinned native receipt helper."""
from __future__ import annotations

from dataclasses import dataclass
import re
import shlex
import subprocess

from core.build_step import BuildStep
from core.sources import container_source_path
from core.windows_paths import split_path
from .base import ModuleBase, ModuleError
from .paths import build_input_path


GUID = re.compile(r'\{[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}\}')
SHA = re.compile(r'[a-f0-9]{64}')
VERSIONS = {'winxp', 'win7', 'win8', 'win81', 'win10', 'win11'}
ACTIONS = {'msi-install', 'msi-remove', 'com-register', 'com-unregister', 'exe'}


def validate_service(data, location):
    action, arch = data.get('action'), data.get('architecture')
    if not isinstance(action, str) or action not in ACTIONS or arch not in ('x86', 'amd64'):
        raise ModuleError(f'{location} requires a supported action and x86 or amd64 architecture')
    for path_key, hash_key in [('source', 'sha256'), ('payload', 'payloadSha256')]:
        if path_key == 'payload' and action == 'msi-remove':
            if path_key in data or hash_key in data:
                raise ModuleError(f'{location}: MSI removal takes a ProductCode, not a payload')
            continue
        path, digest = data.get(path_key), data.get(hash_key)
        if not isinstance(path, str) or not path or not isinstance(digest, str) or not SHA.fullmatch(digest):
            raise ModuleError(f'{location}.{path_key} requires a file path and a lowercase SHA-256')
    product = data.get('productCode')
    if action.startswith('msi-'):
        if not isinstance(product, str) or not GUID.fullmatch(product):
            raise ModuleError(f'{location}.productCode must be an MSI ProductCode GUID')
    elif 'productCode' in data:
        raise ModuleError(f'{location}.productCode only applies to MSI')
    if 'windowsVersion' in data and (action != 'exe' or data['windowsVersion'] not in tuple(VERSIONS)):
        raise ModuleError(f'{location}.windowsVersion only supports scoped EXE compatibility versions')
    args = data.get('args', [])
    if (not isinstance(args, list) or any(not isinstance(arg, str) or '\0' in arg for arg in args)
            or (args and action != 'exe')):
        raise ModuleError(f'{location}.args only supports EXE argument strings')
    restart = data.get('restart', 'forbid')
    if restart not in ('forbid', 'receipt-only', 'wine-reboot'):
        raise ModuleError(f'{location}.restart must be forbid, receipt-only or wine-reboot')
    proof = data.get('restartProof')
    if restart == 'wine-reboot':
        if (not isinstance(proof, dict) or set(proof) != {'path', 'sha256'}
                or not isinstance(proof['sha256'], str) or not SHA.fullmatch(proof['sha256'])
                or not isinstance(proof['path'], str)):
            raise ModuleError(f'{location}.restartProof requires a prefix path and SHA-256')
        try:
            drive, parts = split_path(proof['path'])
        except ValueError as exc:
            raise ModuleError(f'{location}.restartProof must be a file below C:/') from exc
        if drive != 'C' or not parts:
            raise ModuleError(f'{location}.restartProof must be a file below C:/')
    elif 'restartProof' in data:
        raise ModuleError(f'{location}.restartProof is only valid for wine-reboot')
    timeout = data.get('timeout', 180)
    if type(timeout) is not int or not 1 <= timeout <= 1800:
        raise ModuleError(f'{location}.timeout must be 1..1800 seconds')
    if action.startswith('com-'):
        try:
            drive, parts = split_path(data['payload'])
        except ValueError as exc:
            raise ModuleError(f'{location}: COM payload must be a prefix DLL') from exc
        if drive != 'C' or not parts or not parts[-1].lower().endswith('.dll'):
            raise ModuleError(f'{location}: COM payload must be a prefix DLL')


@dataclass
class WindowsServiceModule(ModuleBase):
    type: str = 'windows-service'
    action: str = ''
    architecture: str = ''
    source: str = ''
    sha256: str = ''
    payload: str | None = None
    payloadSha256: str | None = None
    productCode: str | None = None
    windowsVersion: str | None = None
    args: list[str] | None = None
    restart: str = 'forbid'
    restartProof: dict[str, str] | None = None
    timeout: int = 180

    def build(self):
        helper = shlex.quote(container_source_path(self.source))
        commands = [f'test "$(sha256sum -- {helper} | cut -d " " -f1)" = {self.sha256}']
        arguments = [self.action, self.restart]
        if self.payload:
            setup, path = build_input_path(self.payload)
            commands.extend(setup)
            commands.append(f'test "$(sha256sum -- {path} | cut -d " " -f1)" = {self.payloadSha256}')
            winpath = self.payload.replace('/', '\\') if setup else 'Z:' + container_source_path(self.payload).replace('/', '\\')
            arguments.append(winpath)
        if self.productCode:
            arguments.append(self.productCode.upper())
        if self.action == 'exe':
            arguments.extend([self.windowsVersion or '-', subprocess.list2cmdline([winpath, *(self.args or [])])])
        commands.append('service_receipt="/opt/cage/logs/windows-service-${CAGE_OPERATION_ID}.txt"')
        commands.append(f'wine {helper} {shlex.join(arguments)} | tee /dev/stderr '
                        '| grep -a "^CAGE_WINDOWS_SERVICE " > "$service_receipt"')
        restart = f'python3 /opt/cage/build/windows_receipt.py "$service_receipt" {self.restart}'
        if self.restartProof:
            setup, probe = build_input_path(self.restartProof['path'])
            commands.extend(setup)
            restart += f' --probe {probe} --sha256 {self.restartProof["sha256"]}'
        commands.append(restart)
        return [BuildStep(commands, f'Windows servicing: {self.action}', kind=self.action, timeout=self.timeout,
                          metadata=self.to_dict())]
