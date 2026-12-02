from __future__ import annotations

from pathlib import Path

import httpx
import respx

from pvepack import assets
from pvepack.assets import SoftwarePin, download_asset


def _pin() -> SoftwarePin:
    return SoftwarePin(
        component='cloudbase-init',
        version='1.0',
        file_name='asset.bin',
        url='https://example.test/asset.bin',
    )


def test_download_asset_installs(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(assets, 'assets_dir', lambda: tmp_path)
    pin = _pin()
    with respx.mock(base_url='https://example.test/') as mock:
        mock.get('/asset.bin').mock(return_value=httpx.Response(200, content=b'hello'))
        path = download_asset(pin)
    assert path == tmp_path / 'asset.bin'
    assert path.read_bytes() == b'hello'
    assert not (tmp_path / 'asset.bin.part').exists()
