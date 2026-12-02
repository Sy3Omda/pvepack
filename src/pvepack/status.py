"""Shared deployment status collection and rendering.

Used by both ``pvepack status`` and the interactive console so their output
cannot drift. Read-only and local: no Proxmox API call is made here.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console
from rich.table import Table

from pvepack import __version__
from pvepack.catalog.loader import implemented_release_ids
from pvepack.config.models import Settings
from pvepack.media.inbox import find_complete
from pvepack.media.loader import load_media


@dataclass(frozen=True)
class StatusRow:
    field: str
    value: str


def _present_media(settings: Settings) -> tuple[int, int]:
    pins = load_media()
    implemented = implemented_release_ids()
    if implemented is not None:
        pins = [pin for pin in pins if pin.release in implemented]
    present = 0
    for pin in pins:
        try:
            if find_complete(settings, pin) is not None:
                present += 1
        except Exception:  # noqa: BLE001 - status must not fail on a bad record
            continue
    return present, len(pins)


def _latest_build(settings: Settings) -> str:
    build_root = settings.state_dir.expanduser() / 'builds'
    try:
        paths = sorted(
            build_root.glob('*/build.json'), key=lambda path: path.stat().st_mtime, reverse=True
        )
    except OSError:
        return 'none'
    if not paths:
        return 'none'
    path: Path = paths[0]
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
        return (
            f"{payload.get('run_id')} · profile {payload.get('profile')} · "
            f"template={payload.get('template_verified')}"
        )
    except (OSError, ValueError):
        return str(path)


def collect_status(settings: Settings) -> list[StatusRow]:
    """Return the stable, secret-free status rows for one deployment."""
    present, total = _present_media(settings)
    return [
        StatusRow('version', __version__),
        StatusRow('proxmox', f'{settings.pve_url} ({settings.pve_node})'),
        StatusRow('storages', f'{settings.pve_iso_storage} / {settings.pve_vm_storage}'),
        StatusRow('bridge', settings.pve_bridge),
        StatusRow('state', str(settings.state_dir)),
        StatusRow('iso inbox', str(settings.iso_inbox)),
        StatusRow('media present', f'{present}/{total}'),
        StatusRow('latest build', _latest_build(settings)),
    ]


def render_status(console: Console, rows: list[StatusRow]) -> None:
    table = Table(title='pvepack status', show_header=False)
    table.add_column('field', style='cyan')
    table.add_column('value')
    for row in rows:
        table.add_row(row.field, row.value)
    console.print(table)
