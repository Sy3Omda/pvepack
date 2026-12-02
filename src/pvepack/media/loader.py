from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pvepack.errors import ConfigError
from pvepack.media.models import MediaPin
from pvepack.paths import repo_root


def default_media_dir() -> Path:
    return repo_root() / 'catalog' / 'media'


def load_media(root: Path | None = None) -> list[MediaPin]:
    directory = Path(root) if root is not None else default_media_dir()
    if not directory.is_dir():
        raise ConfigError(f'media catalog directory not found: {directory}')
    pins: list[MediaPin] = []
    for path in sorted(directory.glob('*.yaml')):
        try:
            raw = yaml.safe_load(path.read_text(encoding='utf-8'))
            pin = MediaPin.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError) as error:
            raise ConfigError(f'invalid media catalog entry {path}: {error}') from error
        pins.append(pin)
    if not pins:
        raise ConfigError(f'no media entries found in {directory}')
    ids = [pin.id for pin in pins]
    if len(ids) != len(set(ids)):
        raise ConfigError('duplicate media ids in catalog')
    return pins


def get_media(media_id: str, root: Path | None = None) -> MediaPin:
    for pin in load_media(root):
        if pin.id == media_id:
            return pin
    raise ConfigError(f'unknown media id: {media_id}')
