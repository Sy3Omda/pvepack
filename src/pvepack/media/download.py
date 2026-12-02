"""Media download with resume and pinned-host checks."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX hosts
    fcntl = None  # type: ignore[assignment]

import httpx

from pvepack.config.models import Settings
from pvepack.download import Progress, stream_to_file
from pvepack.errors import IsoTrustError
from pvepack.media.inbox import media_path, part_path
from pvepack.media.models import MediaPin

logger = logging.getLogger('pvepack.media')


@dataclass
class DownloadResult:
    path: Path
    size: int
    downloaded: bool


@contextmanager
def _media_lock(settings: Settings, pin: MediaPin) -> Iterator[None]:
    # Locks live in runtime state, never in the ISO inbox: a failed or refused
    # download must not leave dotfiles next to the operator's media.
    lock_dir = settings.state_dir / 'locks'
    lock_dir.mkdir(parents=True, exist_ok=True)
    lock_path = lock_dir / f'{pin.id}.lock'
    with lock_path.open('a+') as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _sidecar(settings: Settings, pin: MediaPin) -> Path:
    return settings.iso_inbox / f'{pin.file_name}.pvepack.json'


def _write_sidecar(settings: Settings, pin: MediaPin, size: int) -> None:
    payload = {
        'media_id': pin.id,
        'file_name': pin.file_name,
        'size': size,
        'url': pin.url,
        'downloaded_at': datetime.now(UTC).isoformat(),
    }
    _sidecar(settings, pin).write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')


def verify_existing(settings: Settings, pin: MediaPin) -> DownloadResult | None:
    """Return the file when it is present in the ISO inbox."""
    path = media_path(settings, pin)
    if not path.is_file():
        return None
    return DownloadResult(path, path.stat().st_size, downloaded=False)


def download_media(
    settings: Settings,
    pin: MediaPin,
    resume: bool = True,
    progress: Progress | None = None,
) -> DownloadResult:
    if not settings.iso_inbox.is_dir():
        raise IsoTrustError(f'ISO inbox does not exist: {settings.iso_inbox}')
    with _media_lock(settings, pin):
        return _download_media_locked(settings, pin, resume, progress)


def _download_media_locked(
    settings: Settings,
    pin: MediaPin,
    resume: bool,
    progress: Progress | None,
) -> DownloadResult:
    if not settings.iso_inbox.is_dir():
        raise IsoTrustError(f'ISO inbox does not exist: {settings.iso_inbox}')
    target = media_path(settings, pin)
    part = part_path(settings, pin)
    if target.exists() and not part.exists():
        raise IsoTrustError(f'{target} exists; not overwriting (remove it to download again)')
    offset = part.stat().st_size if resume and part.exists() else 0
    headers = {'Range': f'bytes={offset}-'} if offset else {}
    mode = 'ab' if offset else 'wb'
    logger.info('downloading %s to %s (resume offset %s)', pin.url, target, offset)
    try:
        with (
            httpx.Client(
                verify=True, timeout=httpx.Timeout(60.0, read=120.0), follow_redirects=True
            ) as client,
            client.stream('GET', pin.url, headers=headers) as response,
        ):
            if response.status_code not in {200, 206}:
                raise IsoTrustError(f'download failed: HTTP {response.status_code}')
            expected_host = urlparse(pin.url).hostname
            if response.url.host != expected_host:
                raise IsoTrustError(f'unexpected redirect host: {response.url.host}')
            if response.status_code == 200 and offset:
                offset = 0
                mode = 'wb'
            if response.status_code == 206:
                content_range = response.headers.get('content-range', '')
                if not content_range.startswith(f'bytes {offset}-'):
                    raise IsoTrustError(f'bad resume response: {content_range}')
            if mode == 'wb' and part.exists():
                part.unlink()
            with part.open(mode) as handle:
                stream_to_file(response.iter_bytes(), handle, start=offset, progress=progress)
    except httpx.HTTPError as error:
        raise IsoTrustError(f'download failed: {error}') from error
    except OSError as error:
        raise IsoTrustError(f'cannot write {part}: {error}') from error
    return _finalize(settings, pin, part, downloaded=True)


def _finalize(settings: Settings, pin: MediaPin, part: Path, downloaded: bool) -> DownloadResult:
    size = part.stat().st_size
    target = media_path(settings, pin)
    try:
        os.link(part, target)
    except FileExistsError as error:
        raise IsoTrustError(
            f'{target} appeared during download; refusing to replace it'
        ) from error
    except OSError as error:
        raise IsoTrustError(f'cannot move {part} into place: {error}') from error
    part.unlink()
    _write_sidecar(settings, pin, size)
    return DownloadResult(target, size, downloaded)
