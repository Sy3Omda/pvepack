"""Thin Proxmox VE API client used by preflight and builds.

Read-only callers use the same client; mutating calls are only made by explicit
commands (build finalization and generated-CD cleanup). Token auth is preferred;
password auth uses /access/ticket for setup/legacy hosts.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from pvepack.config.models import Settings
from pvepack.errors import PveApiError

logger = logging.getLogger('pvepack.proxmox')


class ProxmoxClient:
    def __init__(self, settings: Settings, timeout: float = 20.0) -> None:
        self._settings = settings
        verify: bool | str = settings.pve_tls_verify
        if settings.pve_ca_bundle:
            verify = str(settings.pve_ca_bundle)
        self._client = httpx.Client(
            base_url=f'{settings.pve_url}/',
            timeout=timeout,
            verify=verify,
            headers={'Accept': 'application/json'},
        )
        self._ticket: str | None = None
        self._csrf: str | None = None
        if settings.pve_auth_mode == 'token':
            token = settings.secret_value('pve_token_secret')
            self._client.headers['Authorization'] = f'PVEAPIToken={settings.pve_token_id}={token}'

    def __enter__(self) -> ProxmoxClient:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def close(self) -> None:
        self._client.close()

    def _login(self) -> None:
        if self._settings.pve_auth_mode != 'password' or self._ticket:
            return
        response = self._client.post(
            'access/ticket',
            data={
                'username': self._settings.pve_username or '',
                'password': self._settings.secret_value('pve_password') or '',
            },
        )
        if response.status_code >= 400:
            raise PveApiError('Proxmox authentication failed', response.status_code, '/access/ticket')
        data = response.json().get('data') or {}
        self._ticket = data.get('ticket')
        self._csrf = data.get('CSRFPreventionToken')
        if not self._ticket:
            raise PveApiError('Proxmox ticket response did not contain a ticket', path='/access/ticket')
        self._client.cookies.set('PVEAuthCookie', self._ticket)
        if self._csrf:
            self._client.headers['CSRFPreventionToken'] = self._csrf

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        self._login()
        # Only reads are retried: replaying a POST/DELETE whose response was lost
        # can duplicate a task (stop, template conversion, deletion).
        retryable = method.upper() in {'GET', 'HEAD'}
        last_error: Exception | None = None
        started = time.monotonic()
        logger.info('%s %s', method.upper(), path)
        for attempt in range(3):
            try:
                response = self._client.request(method, path.lstrip('/'), **kwargs)
            except httpx.HTTPError as error:
                last_error = error
                if retryable and attempt < 2:
                    time.sleep(0.2 * (attempt + 1))
                    continue
                raise PveApiError(f'Proxmox request failed: {error}', path=path) from error
            if response.status_code in {401, 403}:
                raise PveApiError('Proxmox authorization failed', response.status_code, path)
            if response.status_code == 429 or response.status_code >= 500:
                if retryable and attempt < 2:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                raise PveApiError(
                    f'Proxmox returned HTTP {response.status_code}', response.status_code, path
                )
            if response.status_code >= 400:
                raise PveApiError(
                    f'Proxmox returned HTTP {response.status_code}', response.status_code, path
                )
            try:
                payload = response.json()
            except ValueError as error:
                raise PveApiError('Proxmox returned non-JSON data', response.status_code, path) from error
            if not isinstance(payload, dict):
                raise PveApiError('unexpected Proxmox response shape', response.status_code, path)
            logger.debug('%s %s -> %s in %.0fms', method.upper(), path, response.status_code,
                         (time.monotonic() - started) * 1000)
            return payload.get('data')
        raise PveApiError(f'Proxmox request failed: {last_error}', path=path)

    def version(self) -> dict[str, Any]:
        data = self.request('GET', 'version')
        return data if isinstance(data, dict) else {'data': data}

    def nodes(self) -> list[dict[str, Any]]:
        data = self.request('GET', 'nodes')
        return data if isinstance(data, list) else []

    def node_storages(self, node: str) -> list[dict[str, Any]]:
        data = self.request('GET', f'nodes/{node}/storage')
        return data if isinstance(data, list) else []

    def storage_status(self, node: str, storage: str) -> dict[str, Any]:
        data = self.request('GET', f'nodes/{node}/storage/{storage}/status')
        return data if isinstance(data, dict) else {}

    def qemu_vms(self, node: str) -> list[dict[str, Any]]:
        data = self.request('GET', f'nodes/{node}/qemu')
        return data if isinstance(data, list) else []

    def cluster_resources(self) -> list[dict[str, Any]]:
        data = self.request('GET', 'cluster/resources', params={'type': 'vm'})
        return data if isinstance(data, list) else []

    def network_interfaces(self, node: str) -> list[dict[str, Any]]:
        data = self.request('GET', f'nodes/{node}/network')
        return data if isinstance(data, list) else []

    def network_interface(self, node: str, iface: str) -> dict[str, Any] | None:
        """Return one interface's config, or None when Proxmox does not know it."""
        try:
            data = self.request('GET', f'nodes/{node}/network/{iface}')
        except PveApiError as error:
            if error.status_code == 400:
                return None
            raise
        return data if isinstance(data, dict) else None

    def storage_content(
        self, node: str, storage: str, content: str | None = None
    ) -> list[dict[str, Any]]:
        params = {'content': content} if content else None
        data = self.request(
            'GET', f'nodes/{node}/storage/{storage}/content', params=params
        )
        return data if isinstance(data, list) else []

    def nextid(self) -> int:
        data = self.request('GET', 'cluster/nextid')
        return int(data)

    def permissions(self) -> dict[str, Any]:
        data = self.request('GET', 'access/permissions')
        return data if isinstance(data, dict) else {}
