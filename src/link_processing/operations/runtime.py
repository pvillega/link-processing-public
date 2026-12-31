"""Refresh only the runtime pin in the current owner-managed configuration."""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import tomllib
from ..contracts import PipelineError
from ..security.runtime import build_runtime_manifest
from ..state import new_id


def replace_runtime_field(text: str, manifest: Path) -> str:
    original = tomllib.loads(text)
    lines = text.splitlines(keepends=True)
    section, count = '', 0
    for index, line in enumerate(lines):
        header = re.fullmatch(r'\s*\[([^\[\]]+)\]\s*(?:#.*)?', line.strip())
        if header:
            section = header[1].strip()
        if section == 'security' and re.match(r'^\s*runtime_manifest\s*=', line):
            lines[index] = 'runtime_manifest = ' + json.dumps(str(manifest)) + '\n'
            count += 1
    if count != 1:
        raise PipelineError('config-runtime-field-ambiguous')
    result = ''.join(lines)
    expected = dict(original)
    expected['security'] = dict(original['security'], runtime_manifest=str(manifest))
    if tomllib.loads(result) != expected:
        raise PipelineError('unexpected-config-change')
    return result


def refresh_runtime(config: Path, settings) -> dict:
    config = config.absolute()
    if any(path.is_symlink() for path in (config, *config.parents)) or not config.is_file():
        raise PipelineError('invalid-config')
    original_stat = config.stat()
    original = config.read_bytes()
    node = shutil.which('node')
    if node is None or not (settings.project_root / 'node_modules').is_dir():
        raise PipelineError('node-runtime-required')
    manifest = settings.state_dir / ('runtime-' + new_id() + '.json')
    digest = build_runtime_manifest(settings.project_root, manifest, node=Path(node),
                                    node_modules=settings.project_root / 'node_modules')
    updated = replace_runtime_field(original.decode('utf-8'), manifest).encode('utf-8')
    fd, name = tempfile.mkstemp(prefix='.runtime-refresh-', dir=config.parent)
    try:
        with os.fdopen(fd, 'wb') as target:
            target.write(updated)
            target.flush()
            os.fsync(target.fileno())
        current_stat = config.stat()
        if (config.is_symlink() or (current_stat.st_dev, current_stat.st_ino) !=
                (original_stat.st_dev, original_stat.st_ino) or config.read_bytes() != original):
            raise PipelineError('config-changed-during-refresh')
        os.replace(name, config)
        directory = os.open(config.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    return {'status': 'runtime-refreshed', 'config': str(config),
            'runtime_sha256': digest, 'requires_preflight_and_evaluate': True}
