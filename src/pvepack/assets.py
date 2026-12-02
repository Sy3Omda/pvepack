"""Pinned build assets (virtio-win, cloudbase-init) from ``catalog/software``."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

from pvepack.download import Progress, stream_to_file
from pvepack.errors import BuildError
from pvepack.paths import repo_root, runtime_home


@dataclass(frozen=True)
class SoftwarePin:
    component: str
    version: str
    file_name: str
    url: str


def software_dir() -> Path:
    return repo_root() / 'catalog' / 'software'


def assets_dir() -> Path:
    """Local asset directory: ``$PVEPACK_HOME/assets``, with a legacy fallback.

    The runtime directory holds the venv, the pinned Packer and these assets.
    A checkout that still carries the pre-runtime ``.tools/assets`` directory
    keeps using it, so an existing MSI is not downloaded twice.
    """
    configured = os.environ.get('PVEPACK_ASSETS_DIR')
    if configured:
        return Path(configured).expanduser()
    current = runtime_home() / 'assets'
    legacy = repo_root() / '.tools' / 'assets'
    if not current.exists() and legacy.is_dir():
        return legacy
    return current


def load_software(component: str) -> SoftwarePin:
    path = software_dir() / f'{component}.yaml'
    try:
        raw = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
    except OSError as error:
        raise BuildError(f'cannot read software pin {path}: {error}') from error
    try:
        return SoftwarePin(
            component=component,
            version=str(raw['version']),
            file_name=str(raw['file_name']),
            url=str(raw['url']),
        )
    except (KeyError, TypeError, ValueError) as error:
        raise BuildError(f'invalid software pin {path}: {error}') from error


def asset_path(pin: SoftwarePin) -> Path:
    return assets_dir() / pin.file_name


def verify_asset(pin: SoftwarePin, path: Path | None = None) -> Path:
    target = path or asset_path(pin)
    if not target.is_file():
        raise BuildError(f'asset {pin.file_name} is missing: {target}')
    return target


def download_asset(pin: SoftwarePin, dest: Path | None = None, progress: Progress | None = None) -> Path:
    """Download a pinned asset to ``dest`` and rename it into place.

    The URL comes from ``catalog/software``; a completed file is only renamed
    after the transfer finishes, and a partial file is removed. When ``dest``
    is omitted the file goes to the local assets dir; ISO assets are normally
    downloaded into the PVE ISO store instead.
    """
    target = dest or asset_path(pin)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise BuildError(f'cannot create {target.parent}: {error}') from error
    partial = target.with_name(target.name + '.part')
    try:
        with (
            httpx.Client(
                follow_redirects=True,
                timeout=httpx.Timeout(60.0, read=600.0),
            ) as client,
            client.stream('GET', pin.url) as response,
        ):
            response.raise_for_status()
            with partial.open('wb') as handle:
                stream_to_file(
                    response.iter_bytes(chunk_size=1024 * 1024),
                    handle,
                    progress=progress,
                )
        os.replace(partial, target)
    except httpx.HTTPError as error:
        raise BuildError(f'download of {pin.file_name} failed: {error}') from error
    except OSError as error:
        raise BuildError(f'cannot write {target}: {error}') from error
    finally:
        if partial.exists():
            partial.unlink()
    return target
