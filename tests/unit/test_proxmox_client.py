from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx
from pydantic import SecretStr

from pvepack.config.models import Settings
from pvepack.errors import PveApiError
from pvepack.proxmox.client import ProxmoxClient


def _settings(tmp_path: Path) -> Settings:
    inbox = tmp_path / 'iso'
    inbox.mkdir(exist_ok=True)
    return Settings(
        pve_url='https://pve.test:8006/api2/json',
        pve_node='pve',
        pve_token_id='pvepack@pve!build',
        pve_token_secret=SecretStr('test-token-value'),
        template_vmid_range=(9100, 9199),
        iso_inbox=inbox,
        state_dir=tmp_path / 'state',
    )


def test_token_header_and_version(tmp_path: Path) -> None:
    with respx.mock(base_url='https://pve.test:8006/api2/json/') as mock:
        route = mock.get('version').mock(
            return_value=httpx.Response(200, json={'data': {'version': '9.2.14'}})
        )
        with ProxmoxClient(_settings(tmp_path)) as client:
            assert client.version() == {'version': '9.2.14'}
        assert route.calls.last.request.headers['Authorization'] == (
            'PVEAPIToken=pvepack@pve!build=test-token-value'
        )


def test_auth_error_is_not_retried(tmp_path: Path) -> None:
    with respx.mock(base_url='https://pve.test:8006/api2/json/') as mock:
        route = mock.get('nodes').mock(return_value=httpx.Response(401, json={'errors': {}}))
        with ProxmoxClient(_settings(tmp_path)) as client, pytest.raises(PveApiError) as info:
            client.nodes()
        assert info.value.status_code == 401
        assert route.call_count == 1


def test_nodes_and_nextid(tmp_path: Path) -> None:
    with respx.mock(base_url='https://pve.test:8006/api2/json/') as mock:
        mock.get('nodes').mock(
            return_value=httpx.Response(200, json={'data': [{'node': 'pve', 'status': 'online'}]})
        )
        mock.get('cluster/nextid').mock(return_value=httpx.Response(200, json={'data': '9100'}))
        with ProxmoxClient(_settings(tmp_path)) as client:
            assert client.nodes()[0]['node'] == 'pve'
            assert client.nextid() == 9100
