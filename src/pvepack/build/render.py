"""Answer-file rendering: ``{{PLACEHOLDER}}`` substitution with strict validation.

Rendered files are build artifacts under ``state/builds/<run-id>/answer/``;
templates live in the repo under ``packer/os/<release-id>/``. Secrets are
generated per run and only written to 0600 artifact files.
"""

from __future__ import annotations

import os
import re
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

from pvepack.errors import BuildError

_TOKEN = re.compile(r'\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}')

_BINARY_SUFFIXES = frozenset({'.iso', '.msi', '.exe', '.bin', '.img', '.vfd'})


def placeholders_in(text: str) -> set[str]:
    return set(_TOKEN.findall(text))


def render_text(
    text: str,
    values: dict[str, str],
    *,
    xml: bool = False,
    source: str = '<template>',
) -> str:
    """Substitute placeholders; XML text nodes are escaped, scripts are not."""
    missing = sorted(placeholders_in(text) - values.keys())
    if missing:
        raise BuildError(f'{source}: missing placeholder values: {", ".join(missing)}')

    def _replace(match: re.Match[str]) -> str:
        value = values[match.group(1)]
        return escape(value) if xml else value

    rendered = _TOKEN.sub(_replace, text)
    leftovers = placeholders_in(rendered)
    if leftovers:  # pragma: no cover - defensive, values are plain strings
        raise BuildError(f'{source}: unresolved placeholders: {", ".join(sorted(leftovers))}')
    return rendered


def render_file(source: Path, target: Path, values: dict[str, str]) -> Path:
    if source.suffix.lower() in _BINARY_SUFFIXES:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        return target
    text = source.read_text(encoding='utf-8')
    rendered = render_text(text, values, xml=source.suffix.lower() == '.xml', source=str(source))
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(target.parent, 0o700)
    if target.suffix.lower() == '.xml':
        try:
            ET.fromstring(rendered)
        except ET.ParseError as error:
            raise BuildError(f'{source}: rendered XML is not well-formed: {error}') from error
    target.write_text(rendered, encoding='utf-8')
    os.chmod(target, 0o600)
    return target


def render_tree(source_dir: Path, target_dir: Path, values: dict[str, str]) -> list[Path]:
    """Render every file under ``source_dir`` into ``target_dir``."""
    if not source_dir.is_dir():
        raise BuildError(f'answer template directory not found: {source_dir}')
    rendered: list[Path] = []
    for path in sorted(source_dir.rglob('*')):
        if not path.is_file():
            continue
        relative = path.relative_to(source_dir)
        rendered.append(render_file(path, target_dir / relative, values))
    if not rendered:
        raise BuildError(f'answer template directory is empty: {source_dir}')
    return rendered
