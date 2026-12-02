"""Deployment settings: the one schema shared by .env loading and the setup wizard."""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, SecretStr, field_validator, model_validator

AuthMode = Literal['token', 'password']

ENV_MAP: dict[str, str] = {
    'PVE_URL': 'pve_url',
    'PVE_NODE': 'pve_node',
    'PVE_AUTH_MODE': 'pve_auth_mode',
    'PVE_TOKEN_ID': 'pve_token_id',
    'PVE_TOKEN_SECRET': 'pve_token_secret',
    'PVE_USERNAME': 'pve_username',
    'PVE_PASSWORD': 'pve_password',
    'PVE_TLS_VERIFY': 'pve_tls_verify',
    'PVE_CA_BUNDLE': 'pve_ca_bundle',
    'PVE_POOL': 'pve_pool',
    'PVE_ISO_STORAGE': 'pve_iso_storage',
    'PVE_VM_STORAGE': 'pve_vm_storage',
    'PVE_BRIDGE': 'pve_bridge',
    'PVE_VLAN': 'pve_vlan',
    'PVE_TEMPLATE_VMID_RANGE': 'template_vmid_range',
    'PVE_TEMPLATE_VMID': 'template_vmid',
    'ISO_INBOX': 'iso_inbox',
    'MEDIA_DOWNLOAD_RESUME': 'media_download_resume',
    'WINRM_PASSWORD': 'winrm_password',
    'PVEPACK_STATE_DIR': 'state_dir',
}

ENV_ORDER: tuple[str, ...] = tuple(ENV_MAP)

SECRET_FIELDS: frozenset[str] = frozenset({'pve_token_secret', 'pve_password', 'winrm_password'})

PLACEHOLDERS: frozenset[str] = frozenset({'replace-me', 'changeme', 'pve.example.lan', 'example'})

# Substrings that mark a value as a leftover documentation placeholder. The
# example API URL (``https://pve.example.lan:8006/api2/json``) is a full URL, so
# an exact-match check alone would let it through.
PLACEHOLDER_HINTS: tuple[str, ...] = ('pve.example.lan',)


def is_placeholder(value: object) -> bool:
    """Return True when a settings value still looks like documentation filler."""
    if value is None or isinstance(value, bool):
        return False
    text = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
    text = text.strip().lower()
    if not text:
        return False
    if text in PLACEHOLDERS:
        return True
    return any(hint in text for hint in PLACEHOLDER_HINTS)

_TRUE = {'1', 'true', 'yes', 'on'}
_FALSE = {'0', 'false', 'no', 'off'}


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise ValueError(f'expected a boolean, got {value!r}')


def _as_optional_str(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


class Settings(BaseModel):
    model_config = ConfigDict(extra='forbid', validate_assignment=True)

    pve_url: str
    pve_node: str
    pve_auth_mode: AuthMode = 'token'
    pve_token_id: str | None = None
    pve_token_secret: SecretStr | None = None
    pve_username: str | None = None
    pve_password: SecretStr | None = None
    pve_tls_verify: bool = True
    pve_ca_bundle: Path | None = None
    pve_pool: str | None = None
    pve_iso_storage: str = 'local'
    pve_vm_storage: str = 'local-lvm'
    pve_bridge: str = 'vmbr0'
    pve_vlan: int | None = None

    template_vmid_range: tuple[int, int]
    template_vmid: int | None = None

    iso_inbox: Path = Path('/var/lib/vz/template/iso')
    media_download_resume: bool = True

    winrm_password: SecretStr | None = None
    state_dir: Path = Path('/var/lib/pvepack/state')

    @field_validator('pve_url')
    @classmethod
    def _validate_url(cls, value: str) -> str:
        value = value.strip().rstrip('/')
        parsed = urlparse(value)
        if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
            raise ValueError('must be an http(s) URL with a host')
        if not parsed.path.endswith('/api2/json'):
            value = f'{value}/api2/json'
        return value

    @field_validator('pve_node', 'pve_iso_storage', 'pve_vm_storage', 'pve_bridge')
    @classmethod
    def _non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError('must not be empty')
        return value

    @field_validator('pve_token_id')
    @classmethod
    def _token_shape(cls, value: str | None) -> str | None:
        value = _as_optional_str(value)
        if value is not None and ('@' not in value or '!' not in value):
            raise ValueError('must look like user@realm!tokenid')
        if value is not None and value.lower().startswith('root@pam'):
            raise ValueError('root@pam is not allowed; use a scoped API token')
        return value

    @field_validator('pve_username')
    @classmethod
    def _username(cls, value: object) -> str | None:
        value = _as_optional_str(value)
        if value is not None and '@' not in value:
            raise ValueError('must include the realm, for example pvepack@pve')
        if value is not None and value.lower().startswith('root@pam'):
            raise ValueError('root@pam is not allowed; use a scoped user')
        return value

    @field_validator('pve_ca_bundle', mode='before')
    @classmethod
    def _optional_path(cls, value: object) -> Path | None:
        text = _as_optional_str(value)
        return Path(text).expanduser() if text else None

    @field_validator('iso_inbox', 'state_dir', mode='before')
    @classmethod
    def _path(cls, value: object) -> Path:
        text = str(value).strip()
        if not text:
            raise ValueError('must not be empty')
        return Path(text).expanduser()

    @field_validator('pve_pool', mode='before')
    @classmethod
    def _optional_pool(cls, value: object) -> str | None:
        return _as_optional_str(value)

    @field_validator('pve_token_secret', 'pve_password', 'winrm_password', mode='before')
    @classmethod
    def _optional_secret(cls, value: object) -> SecretStr | None:
        if value is None:
            return None
        text = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        text = text.strip()
        return SecretStr(text) if text else None

    @field_validator('pve_tls_verify', 'media_download_resume', mode='before')
    @classmethod
    def _bool(cls, value: object) -> bool:
        return _as_bool(value)

    @field_validator('pve_vlan', mode='before')
    @classmethod
    def _vlan(cls, value: object) -> int | None:
        text = _as_optional_str(value)
        if text is None:
            return None
        vlan = int(text)
        if not 1 <= vlan <= 4094:
            raise ValueError('VLAN must be between 1 and 4094')
        return vlan

    @field_validator('template_vmid', mode='before')
    @classmethod
    def _template_vmid(cls, value: object) -> int | None:
        text = _as_optional_str(value)
        if text is None:
            return None
        vmid = int(text)
        if not 100 <= vmid <= 999_999_999:
            raise ValueError('VMID must be between 100 and 999999999')
        return vmid

    @field_validator('template_vmid_range', mode='before')
    @classmethod
    def _vmid_range(cls, value: object) -> tuple[int, int]:
        if isinstance(value, (tuple, list)) and len(value) == 2:
            start, end = int(value[0]), int(value[1])
        else:
            text = str(value).strip()
            if '-' not in text:
                raise ValueError('expected START-END, for example 9100-9199')
            left, right = text.split('-', 1)
            start, end = int(left), int(right)
        if not 100 <= start <= end <= 999_999_999:
            raise ValueError('invalid VMID range')
        return start, end

    @model_validator(mode='after')
    def _auth_complete(self) -> Settings:
        if self.pve_auth_mode == 'token':
            if not self.pve_token_id or not self.pve_token_secret:
                raise ValueError('token auth requires PVE_TOKEN_ID and PVE_TOKEN_SECRET')
        else:
            if not self.pve_username or not self.pve_password:
                raise ValueError('password auth requires PVE_USERNAME and PVE_PASSWORD')
        return self

    def public_dict(self) -> dict[str, object]:
        data = self.model_dump()
        for key, value in list(data.items()):
            if key in SECRET_FIELDS:
                data[key] = '***' if value is not None else None
        return data

    def secret_value(self, field: str) -> str | None:
        value = getattr(self, field, None)
        return value.get_secret_value() if isinstance(value, SecretStr) else None


def placeholder_fields(settings: Settings) -> list[str]:
    """Field names whose values are still documentation placeholders."""
    return sorted(
        name
        for name in Settings.model_fields
        if is_placeholder(getattr(settings, name))
    )
