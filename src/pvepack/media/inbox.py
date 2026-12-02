"""Read-only inbox scanning and hash helpers."""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pvepack.config.models import Settings
from pvepack.media.models import MediaPin


@dataclass
class InboxEntry:
    path: Path
    size: int
    partial: bool

    @property
    def name(self) -> str:
        return self.path.name


def sha256_file(
    path: Path,
    chunk: int = 1024 * 1024,
    progress: Callable[[int, int | None], None] | None = None,
) -> str:
    digest = hashlib.sha256()
    total = path.stat().st_size
    written = 0
    with path.open('rb') as handle:
        while block := handle.read(chunk):
            digest.update(block)
            written += len(block)
            if progress is not None:
                progress(written, total)
    return digest.hexdigest()


def media_path(settings: Settings, pin: MediaPin) -> Path:
    return settings.iso_inbox / pin.file_name


def part_path(settings: Settings, pin: MediaPin) -> Path:
    return settings.iso_inbox / f'{pin.file_name}.part'


def scan_inbox(settings: Settings) -> list[InboxEntry]:
    if not settings.iso_inbox.is_dir():
        return []
    entries: list[InboxEntry] = []
    for path in sorted(settings.iso_inbox.iterdir()):
        if not path.is_file():
            continue
        if path.name.lower().endswith('.iso'):
            entries.append(InboxEntry(path, path.stat().st_size, partial=False))
        elif path.name.lower().endswith('.iso.part'):
            entries.append(InboxEntry(path, path.stat().st_size, partial=True))
    return entries


def find_complete(settings: Settings, pin: MediaPin) -> Path | None:
    path = media_path(settings, pin)
    return path if path.is_file() else None
