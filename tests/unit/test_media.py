from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from pvepack.config.models import Settings
from pvepack.errors import IsoTrustError
from pvepack.media.download import download_media, verify_existing
from pvepack.media.inbox import media_path, part_path, scan_inbox
from pvepack.media.models import MediaPin


def _settings(tmp_path: Path) -> Settings:
    inbox = tmp_path / 'iso'
    inbox.mkdir()
    return Settings(
        pve_url='https://pve.test:8006/api2/json',
        pve_node='pve',
        pve_token_id='pvepack@pve!build',
        pve_token_secret=SecretStr('secret'),
        template_vmid_range=(9100, 9199),
        iso_inbox=inbox,
        state_dir=tmp_path / 'state',
    )


def _pin() -> MediaPin:
    return MediaPin(
        id='test-media',
        release='windows-11-ltsc2024',
        file_name='test.iso',
        url='https://example.test/test.iso',
    )


def test_download_new_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    with respx.mock(base_url='https://example.test/') as mock:
        mock.get('test.iso').mock(return_value=httpx.Response(200, content=b'abcd'))
        result = download_media(settings, pin)
    assert result.path.read_bytes() == b'abcd'
    assert result.size == 4
    assert not part_path(settings, pin).exists()


def test_resume_partial_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    part_path(settings, pin).write_bytes(b'ab')
    with respx.mock(base_url='https://example.test/') as mock:
        mock.get('test.iso').mock(
            return_value=httpx.Response(206, content=b'cd', headers={'Content-Range': 'bytes 2-3'})
        )
        result = download_media(settings, pin)
    assert result.path.read_bytes() == b'abcd'
    assert result.downloaded is True


def test_download_never_overwrites_an_existing_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    media_path(settings, pin).write_bytes(b'abcd')
    with pytest.raises(IsoTrustError, match='not overwriting'):
        download_media(settings, pin)


def test_concurrent_target_is_not_overwritten(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    target = media_path(settings, pin)

    def progress(written: int, total: int | None) -> None:
        if written >= 4:
            target.write_bytes(b'zzzz')

    with respx.mock(base_url='https://example.test/') as mock:
        mock.get('test.iso').mock(return_value=httpx.Response(200, content=b'abcd'))
        with pytest.raises(IsoTrustError, match='appeared during download'):
            download_media(settings, pin, progress=progress)
    assert target.read_bytes() == b'zzzz'


def test_download_writes_sidecar(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    with respx.mock(base_url='https://example.test/') as mock:
        mock.get('test.iso').mock(return_value=httpx.Response(200, content=b'abcd'))
        download_media(settings, pin)
    payload = json.loads((settings.iso_inbox / f'{pin.file_name}.pvepack.json').read_text())
    assert payload['media_id'] == pin.id
    assert payload['file_name'] == pin.file_name
    assert payload['url'] == pin.url
    assert payload['size'] == 4


def test_missing_media_is_not_silently_found(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    assert scan_inbox(settings) == []
    assert verify_existing(settings, _pin()) is None


def test_existing_file_verifies(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    pin = _pin()
    media_path(settings, pin).write_bytes(b'abcd')
    result = verify_existing(settings, pin)
    assert result is not None
    assert result.size == 4
