from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_valid_env
from pvepack.setup import wizard


def _env_file(tmp_path: Path):
    return write_valid_env(tmp_path)


def test_interactive_wizard_builds_field_names(monkeypatch, tmp_path: Path) -> None:
    inbox = tmp_path / 'iso'
    inbox.mkdir()
    values = {
        'PVE_URL': 'https://pve.test:8006/api2/json',
        'PVE_NODE': 'pve',
        'PVE_AUTH_MODE': 'token',
        'PVE_TOKEN_ID': 'pvepack@pve!build',
        'PVE_TOKEN_SECRET': 'test-secret',
        'PVE_CA_BUNDLE': '',
        'PVE_POOL': '',
        'PVE_ISO_STORAGE': 'local',
        'PVE_VM_STORAGE': 'local-lvm',
        'PVE_BRIDGE': 'vmbr0',
        'PVE_VLAN': '',
        'PVE_TEMPLATE_VMID_RANGE': '9100-9199',
        'PVE_TEMPLATE_VMID': '',
        'ISO_INBOX': str(inbox),
        'PVEPACK_STATE_DIR': str(tmp_path / 'state'),
        'WINRM_PASSWORD': '',
    }

    monkeypatch.setattr(wizard, '_prompt', lambda env, label, existing, secret=False: values[env])
    monkeypatch.setattr(
        wizard, '_prompt_choice', lambda env, label, choices, existing: values[env]
    )
    monkeypatch.setattr(wizard.typer, 'confirm', lambda *args, **kwargs: True)

    settings = wizard._collect_interactive({})
    assert settings.pve_url == 'https://pve.test:8006/api2/json'
    assert settings.template_vmid_range == (9100, 9199)
    assert settings.iso_inbox == inbox
    assert settings.template_vmid is None


def test_prompt_ignores_placeholder_defaults(monkeypatch, tmp_path: Path) -> None:
    captured: dict[str, object] = {}

    def fake_prompt(label, default=None, **kwargs):
        captured['default'] = default
        captured['label'] = label
        return 'https://pve.test:8006/api2/json'

    monkeypatch.setattr(wizard.typer, 'prompt', fake_prompt)
    monkeypatch.setattr(wizard.typer, 'echo', lambda *args, **kwargs: None)

    wizard._prompt('PVE_URL', 'Proxmox API URL', {'PVE_URL': 'https://pve.example.lan:8006/api2/json'})
    assert captured['default'] == ''

    wizard._prompt('PVE_TOKEN_SECRET', 'API token secret', {'PVE_TOKEN_SECRET': 'replace-me'}, secret=True)
    assert captured['default'] == ''
    assert 'keep existing' not in str(captured['label'])


def test_defaults_are_pve_native() -> None:
    assert wizard._DEFAULTS['ISO_INBOX'] == '/var/lib/vz/template/iso'
    assert wizard._DEFAULTS['PVEPACK_STATE_DIR'] == '/var/lib/pvepack/state'
    assert 'PVEPACK_LOG_DIR' not in wizard._DEFAULTS


class _DeniedClient:
    def version(self) -> dict[str, str]:
        from pvepack.errors import PveApiError

        raise PveApiError('Proxmox authorization failed', 401, '/version')

    def close(self) -> None:
        pass


class _OkClient:
    def version(self) -> dict[str, str]:
        return {'version': '9.2.14'}

    def nodes(self) -> list[dict[str, str]]:
        return [{'node': 'pve'}]

    def node_storages(self, node: str) -> list[dict[str, str]]:
        return [{'storage': 'local'}, {'storage': 'local-lvm'}]

    def close(self) -> None:
        pass


def test_verify_pve_auth_failure_is_actionable(tmp_path: Path) -> None:
    from pvepack.config.loader import load_settings
    from pvepack.errors import PrereqError

    settings = load_settings(explicit_path=_env_file(tmp_path), environ={}).settings
    with pytest.raises(PrereqError) as excinfo:
        wizard._verify_pve(settings, client_factory=lambda s: _DeniedClient())
    message = str(excinfo.value)
    assert 'https://pve.test:8006/api2/json' in message
    assert 'PVE_TOKEN_ID' in message
    assert '--skip-pve-check' in message


def test_verify_pve_success(tmp_path: Path) -> None:
    from pvepack.config.loader import load_settings

    settings = load_settings(explicit_path=_env_file(tmp_path), environ={}).settings
    wizard._verify_pve(settings, client_factory=lambda s: _OkClient())


def test_setup_does_not_write_env_when_verification_fails(
    monkeypatch, tmp_path: Path
) -> None:
    from pvepack.config.loader import load_settings
    from pvepack.errors import PrereqError

    settings = load_settings(explicit_path=_env_file(tmp_path), environ={}).settings
    monkeypatch.setattr(wizard, '_collect_interactive', lambda existing: settings)

    def fail(settings, client_factory=None):
        raise PrereqError('cannot verify Proxmox at https://pve.test:8006/api2/json')

    monkeypatch.setattr(wizard, '_verify_pve', fail)
    target = tmp_path / 'new.env'
    with pytest.raises(PrereqError):
        wizard.run_setup(target=target)
    assert not target.exists()


def test_setup_asks_overwrite_before_collecting(monkeypatch, tmp_path: Path) -> None:
    from pvepack.config.loader import load_settings
    from pvepack.errors import ConfigError

    settings = load_settings(explicit_path=_env_file(tmp_path), environ={}).settings
    target = tmp_path / '.env'
    target.write_text('PVE_URL=old\n', encoding='utf-8')
    asked: list[str] = []

    def fake_collect(existing):
        asked.append('collect')
        return settings

    def fake_confirm(label, **kwargs):
        asked.append('confirm')
        return False

    monkeypatch.setattr(wizard, '_collect_interactive', fake_collect)
    monkeypatch.setattr(wizard.typer, 'confirm', fake_confirm)
    with pytest.raises(ConfigError):
        wizard.run_setup(target=target)
    assert asked == ['confirm']


def test_default_setup_target_is_runtime_home(monkeypatch, tmp_path):
    from pvepack.setup import wizard

    monkeypatch.delenv(wizard.ENV_FILE_VARIABLE, raising=False)
    monkeypatch.setenv('PVEPACK_HOME', str(tmp_path))
    assert wizard._target_path(None) == tmp_path / 'pvepack.env'
