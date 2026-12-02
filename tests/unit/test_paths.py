from __future__ import annotations

from pathlib import Path

import pytest

from pvepack import paths


def test_repo_root_defaults_to_cwd(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(paths.ROOT_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    assert paths.repo_root() == tmp_path


def test_repo_root_honours_pvpack_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    monkeypatch.setenv(paths.ROOT_ENV, str(checkout))
    monkeypatch.chdir(tmp_path)
    assert paths.repo_root() == checkout


def test_runtime_home_defaults_inside_the_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.setenv(paths.ROOT_ENV, str(tmp_path))
    assert paths.runtime_home() == tmp_path / '.pvepack'


def test_assets_dir_prefers_runtime_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    checkout = tmp_path / 'checkout'
    (checkout / '.pvepack').mkdir(parents=True)
    monkeypatch.setenv(paths.ROOT_ENV, str(checkout))
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.delenv('PVEPACK_ASSETS_DIR', raising=False)
    assert paths.runtime_home() / 'assets' == checkout / '.pvepack' / 'assets'


def test_assets_dir_reuses_legacy_tools_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pvepack.assets import assets_dir

    checkout = tmp_path / 'checkout'
    (checkout / '.pvepack').mkdir(parents=True)
    legacy = checkout / '.tools' / 'assets'
    legacy.mkdir(parents=True)
    monkeypatch.setenv(paths.ROOT_ENV, str(checkout))
    monkeypatch.delenv(paths.HOME_ENV, raising=False)
    monkeypatch.delenv('PVEPACK_ASSETS_DIR', raising=False)
    assert assets_dir() == legacy


def test_assets_dir_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from pvepack.assets import assets_dir

    monkeypatch.setenv('PVEPACK_ASSETS_DIR', str(tmp_path / 'custom'))
    assert assets_dir() == tmp_path / 'custom'
