"""Interactive and file-backed setup. Both produce the same .env contract."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import typer
from pydantic import ValidationError

from pvepack.config.loader import (
    ENV_FILE_VARIABLE,
    LoadedSettings,
    load_settings,
    read_env_values,
    write_env_file,
)
from pvepack.config.models import ENV_MAP, Settings, is_placeholder, placeholder_fields
from pvepack.errors import ConfigError, PrereqError, PveApiError
from pvepack.proxmox.client import ProxmoxClient

_DEFAULTS: dict[str, str] = {
    'PVE_URL': 'https://pve.example.lan:8006/api2/json',
    'PVE_NODE': 'pve',
    'PVE_AUTH_MODE': 'token',
    'PVE_TOKEN_ID': 'pvepack@pve!build',
    'PVE_USERNAME': 'pvepack@pve',
    'PVE_TLS_VERIFY': 'true',
    'PVE_ISO_STORAGE': 'local',
    'PVE_VM_STORAGE': 'local-lvm',
    'PVE_BRIDGE': 'vmbr0',
    'PVE_TEMPLATE_VMID_RANGE': '9100-9199',
    'ISO_INBOX': '/var/lib/vz/template/iso',
    'MEDIA_DOWNLOAD_RESUME': 'true',
    'PVEPACK_STATE_DIR': '/var/lib/pvepack/state',
}


def _target_path(target: Path | None) -> Path:
    if target is not None:
        return target.expanduser()
    import os

    if env_path := os.environ.get(ENV_FILE_VARIABLE):
        return Path(env_path).expanduser()
    from pvepack.config.loader import runtime_env_file

    return runtime_env_file()


def _prompt(env_name: str, label: str, existing: dict[str, str], secret: bool = False) -> str:
    current = existing.get(env_name) or _DEFAULTS.get(env_name, '')
    # A leftover documentation value must never be accepted by pressing Enter.
    if is_placeholder(current):
        current = ''
    if secret:
        current = ''
        if existing.get(env_name) and not is_placeholder(existing[env_name]):
            label = f'{label} [leave blank to keep existing]'
    value = typer.prompt(label, default=current, hide_input=secret, show_default=not secret)
    return str(value).strip()


def _required(env_name: str, label: str, existing: dict[str, str], secret: bool = False) -> str:
    while True:
        value = _prompt(env_name, label, existing, secret)
        if value:
            return value
        typer.echo(f'{label} is required')


def _prompt_choice(env_name: str, label: str, choices: list[str], existing: dict[str, str]) -> str:
    current = existing.get(env_name) or _DEFAULTS.get(env_name, choices[0])
    while True:
        value = typer.prompt(f'{label} [{"|".join(choices)}]', default=current).strip()
        if value in choices:
            return str(value)
        typer.echo(f'choose one of: {", ".join(choices)}')


def _collect_interactive(existing: dict[str, str]) -> Settings:
    values: dict[str, str] = {}
    values['pve_url'] = _required('PVE_URL', 'Proxmox API URL', existing)
    values['pve_node'] = _required('PVE_NODE', 'Proxmox node', existing)
    values['pve_auth_mode'] = _prompt_choice(
        'PVE_AUTH_MODE', 'Auth mode', ['token', 'password'], existing
    )
    if values['pve_auth_mode'] == 'token':
        values['pve_token_id'] = _required('PVE_TOKEN_ID', 'API token id', existing)
        while not values.get('pve_token_secret'):
            secret = _prompt('PVE_TOKEN_SECRET', 'API token secret', existing, secret=True)
            if secret:
                values['pve_token_secret'] = secret
            elif existing.get('PVE_TOKEN_SECRET') and not is_placeholder(existing['PVE_TOKEN_SECRET']):
                values['pve_token_secret'] = existing['PVE_TOKEN_SECRET']
            else:
                typer.echo('API token secret is required')
    else:
        values['pve_username'] = _required('PVE_USERNAME', 'Proxmox username', existing)
        while not values.get('pve_password'):
            secret = _prompt('PVE_PASSWORD', 'Proxmox password', existing, secret=True)
            if secret:
                values['pve_password'] = secret
            elif existing.get('PVE_PASSWORD') and not is_placeholder(existing['PVE_PASSWORD']):
                values['pve_password'] = existing['PVE_PASSWORD']
            else:
                typer.echo('Proxmox password is required')
    tls = typer.confirm('Verify the Proxmox TLS certificate?', default=existing.get('PVE_TLS_VERIFY', 'true').lower() != 'false')
    values['pve_tls_verify'] = 'true' if tls else 'false'
    ca = _prompt('PVE_CA_BUNDLE', 'CA bundle path (blank for system trust)', existing)
    if ca:
        values['pve_ca_bundle'] = ca
    path_defaults = dict(existing)
    for env_name, label in (
        ('PVE_POOL', 'Pool (blank for none)'),
        ('PVE_ISO_STORAGE', 'ISO storage'),
        ('PVE_VM_STORAGE', 'VM storage'),
        ('PVE_BRIDGE', 'Network bridge'),
        ('PVE_VLAN', 'VLAN tag (blank for none)'),
        ('PVE_TEMPLATE_VMID_RANGE', 'Template VMID range'),
    ):
        value = _prompt(env_name, label, path_defaults)
        if value:
            values[ENV_MAP[env_name]] = value

    while True:
        vmid_value = _prompt(
            'PVE_TEMPLATE_VMID', 'Template VM ID (blank = auto from range)', path_defaults
        )
        if not vmid_value:
            break
        try:
            vmid = int(vmid_value)
        except ValueError:
            typer.echo('Template VM ID must be a number (or blank for auto-allocation)')
            continue
        values['template_vmid'] = str(vmid)
        break

    for env_name, label in (
        ('ISO_INBOX', 'ISO inbox directory'),
        ('PVEPACK_STATE_DIR', 'State directory'),
    ):
        value = _prompt(env_name, label, path_defaults)
        if value:
            values[ENV_MAP[env_name]] = value
    resume = typer.confirm('Resume interrupted downloads?', default=existing.get('MEDIA_DOWNLOAD_RESUME', 'true').lower() != 'false')
    values['media_download_resume'] = 'true' if resume else 'false'
    winrm = _prompt('WINRM_PASSWORD', 'WinRM password (blank = generated per build)', existing, secret=True)
    if winrm:
        values['winrm_password'] = winrm
    try:
        settings = Settings.model_validate(values)
    except ValidationError as error:
        details = '; '.join(
            f"{'.'.join(str(part) for part in item['loc'])}: {item['msg']}"
            for item in error.errors(include_input=False)
        )
        raise ConfigError(details) from error
    placeholders = placeholder_fields(settings)
    if placeholders:
        raise ConfigError(f'placeholder values still set: {", ".join(placeholders)}')
    return settings


ClientFactory = Callable[[Settings], ProxmoxClient]


def _verify_pve(settings: Settings, client_factory: ClientFactory | None = None) -> None:
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    try:
        client.version()
        nodes = client.nodes()
        names = {item.get('node') for item in nodes if isinstance(item, dict)}
        if settings.pve_node not in names:
            available = sorted(str(name) for name in names if name is not None)
            raise PrereqError(f'node {settings.pve_node!r} not found; available: {available}')
        storages = client.node_storages(settings.pve_node)
        ids = {item.get('storage') for item in storages if isinstance(item, dict)}
        if settings.pve_iso_storage not in ids:
            raise PrereqError(f'ISO storage {settings.pve_iso_storage!r} not found')
        if settings.pve_vm_storage not in ids:
            raise PrereqError(f'VM storage {settings.pve_vm_storage!r} not found')
    except PveApiError as error:
        if error.status_code in (401, 403):
            hint = (
                'check PVE_TOKEN_ID/PVE_TOKEN_SECRET and the token ACL'
                if settings.pve_auth_mode == 'token'
                else 'check PVE_USERNAME/PVE_PASSWORD'
            )
        else:
            hint = 'check PVE_URL and that the API is reachable from this machine'
        raise PrereqError(
            f'cannot verify Proxmox at {settings.pve_url} ({settings.pve_auth_mode} auth): {error}. '
            f'{hint}. Nothing was written; rerun with --skip-pve-check to save .env and let '
            '`pvepack doctor` verify it later'
        ) from error
    finally:
        client.close()


def _report_warnings(loaded: LoadedSettings) -> None:
    for warning in loaded.warnings:
        typer.echo(f'warning: {warning}')


def run_setup(
    env_file: Path | None = None,
    target: Path | None = None,
    check: bool = False,
    force: bool = False,
    skip_pve_check: bool = False,
) -> Path | None:
    target_path = _target_path(target)
    if env_file is not None:
        loaded = load_settings(explicit_path=env_file.expanduser())
        settings = loaded.settings
        if check:
            _report_warnings(loaded)
            typer.echo('configuration is valid')
            return None
        same_file = target_path.resolve() == env_file.expanduser().resolve()
        if not same_file and target_path.exists() and not force:
            raise ConfigError(f'{target_path} exists; use --force to overwrite')
        if skip_pve_check:
            typer.echo('Proxmox verification skipped (--skip-pve-check); run `pvepack doctor` to verify')
        else:
            _verify_pve(settings)
        if not same_file:
            write_env_file(target_path, settings, force=force)
        typer.echo(f'wrote {target_path}')
        return target_path

    if check:
        loaded = load_settings(explicit_path=target_path if target_path.exists() else None)
        _report_warnings(loaded)
        typer.echo('configuration is valid')
        return None

    existing = read_env_values(target_path) if target_path.exists() else {}
    # Ask before collecting answers so a cancelled run costs nothing.
    if existing and not force:
        confirmed = typer.confirm(f'{target_path} exists; overwrite?', default=False)
        if not confirmed:
            raise ConfigError('setup cancelled')
    settings = _collect_interactive(existing)
    if skip_pve_check:
        typer.echo('Proxmox verification skipped (--skip-pve-check); run `pvepack doctor` to verify')
    else:
        _verify_pve(settings)
    write_env_file(target_path, settings, force=True)
    typer.echo(f'wrote {target_path}')
    typer.echo('next: pvepack doctor')
    return target_path
