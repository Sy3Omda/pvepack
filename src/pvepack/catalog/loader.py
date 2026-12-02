"""Load and validate catalog/releases/*.yaml."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from pvepack.catalog.models import Release
from pvepack.errors import ConfigError
from pvepack.paths import repo_root


def default_catalog_dir() -> Path:
    return repo_root() / 'catalog' / 'releases'


def load_releases(root: Path | None = None) -> list[Release]:
    directory = Path(root) if root is not None else default_catalog_dir()
    if not directory.is_dir():
        raise ConfigError(f'catalog release directory not found: {directory}')
    releases: list[Release] = []
    for path in sorted(directory.glob('*.yaml')):
        try:
            raw = yaml.safe_load(path.read_text(encoding='utf-8'))
            release = Release.model_validate(raw)
        except (OSError, yaml.YAMLError, ValidationError) as error:
            raise ConfigError(f'invalid release catalog entry {path}: {error}') from error
        releases.append(release)
    if not releases:
        raise ConfigError(f'no release entries found in {directory}')
    ids = [release.id for release in releases]
    if len(ids) != len(set(ids)):
        raise ConfigError('duplicate release ids in catalog')
    return releases


def get_release(release_id: str, root: Path | None = None) -> Release:
    for release in load_releases(root):
        if release.id == release_id:
            return release
    raise ConfigError(f'unknown release: {release_id}')


def implemented_release_ids() -> set[str] | None:
    """Release ids that have a pack overlay under ``packer/os/``.

    Returns ``None`` when the overlay directory is absent, so callers can fall
    back to treating the whole catalog as relevant.
    """
    overlay_root = repo_root() / 'packer' / 'os'
    if not overlay_root.is_dir():
        return None
    return {entry.name for entry in overlay_root.iterdir() if entry.is_dir()}
