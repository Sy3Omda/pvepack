from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from conftest import write_valid_env
from pvepack.cli import app

runner = CliRunner()


def test_media_list_json_from_repo(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(Path.cwd())
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['media', 'list', '--json'])
    assert result.exit_code == 0, result.output
    assert 'win11-ltsc2024-eval-en-us' in result.output


def test_media_scan_finds_existing_iso(tmp_path: Path) -> None:
    env = write_valid_env(tmp_path)
    inbox = tmp_path / 'iso'
    (inbox / 'sample.iso').write_bytes(b'data')
    from pvepack.config.loader import load_settings
    from pvepack.media.inbox import scan_inbox

    loaded = load_settings(explicit_path=env, environ={})
    entries = scan_inbox(loaded.settings)
    assert [entry.name for entry in entries] == ['sample.iso']


def test_media_list_reports_state(tmp_path: Path, monkeypatch) -> None:
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['media', 'list', '--json'])
    assert result.exit_code == 0, result.output
    assert '"state": "missing"' in result.output
    assert '"approved"' not in result.output


def test_media_download_asset_fetches_pinned_material(tmp_path: Path, monkeypatch) -> None:
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    import pvepack.cli as cli
    from pvepack.assets import SoftwarePin

    pin = SoftwarePin(
        component='cloudbase-init',
        version='1',
        file_name='x.msi',
        url='https://example.test/x.msi',
    )
    target = tmp_path / 'x.msi'

    def fake_download(pin, dest=None, progress=None):
        target.write_bytes(b'x')
        return target

    monkeypatch.setattr(cli, 'load_software', lambda component: pin)
    monkeypatch.setattr(cli, 'asset_path', lambda pin: target)
    monkeypatch.setattr(cli, 'download_asset', fake_download)
    result = runner.invoke(app, ['media', 'download', '--asset', 'cloudbase-init'])
    assert result.exit_code == 0, result.output
    assert 'asset ready' in result.output


def test_media_download_requires_exactly_one_target(tmp_path: Path, monkeypatch) -> None:
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['media', 'download'])
    assert result.exit_code == 2
    assert 'pass MEDIA_ID or --asset' in result.output
