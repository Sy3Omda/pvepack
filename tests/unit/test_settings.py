from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_valid_env
from pvepack.config.loader import load_settings, write_env_file
from pvepack.config.models import Settings
from pvepack.errors import ConfigError


def _base_kwargs(tmp_path: Path) -> dict[str, object]:
    inbox = tmp_path / 'iso'
    inbox.mkdir(exist_ok=True)
    return {
        'pve_url': 'https://pve.test:8006/api2/json',
        'pve_node': 'pve',
        'pve_token_id': 'pvepack@pve!build',
        'pve_token_secret': 'secret',
        'template_vmid_range': '9100-9199',
        'iso_inbox': inbox,
        'state_dir': tmp_path / 'state',
    }


def test_valid_env_loads(valid_env: Path) -> None:
    loaded = load_settings(explicit_path=valid_env, environ={})
    assert loaded.settings.pve_node == 'pve'
    assert loaded.settings.pve_token_id == 'pvepack@pve!build'
    assert loaded.settings.template_vmid_range == (9100, 9199)
    assert loaded.settings.pve_vlan == 50


def test_process_environment_overrides_file(valid_env: Path) -> None:
    loaded = load_settings(
        explicit_path=valid_env, environ={'PVE_NODE': 'other-node'}
    )
    assert loaded.settings.pve_node == 'other-node'


def test_url_is_normalized(tmp_path: Path) -> None:
    kwargs = _base_kwargs(tmp_path)
    kwargs['pve_url'] = 'https://pve.test:8006'
    settings = Settings(**kwargs)
    assert settings.pve_url == 'https://pve.test:8006/api2/json'


def test_token_secret_is_required(tmp_path: Path) -> None:
    kwargs = _base_kwargs(tmp_path)
    kwargs.pop('pve_token_secret')
    with pytest.raises(ValueError, match='token auth requires'):
        Settings(**kwargs)



def test_root_pam_is_rejected(tmp_path: Path) -> None:
    kwargs = _base_kwargs(tmp_path)
    kwargs['pve_token_id'] = 'root@pam!build'
    with pytest.raises(ValueError, match='root@pam'):
        Settings(**kwargs)
    kwargs = _base_kwargs(tmp_path)
    kwargs.update(
        {
            'pve_auth_mode': 'password',
            'pve_token_id': None,
            'pve_token_secret': None,
            'pve_username': 'root@pam',
            'pve_password': 'secret',
        }
    )
    with pytest.raises(ValueError, match='root@pam'):
        Settings(**kwargs)


def test_redaction(tmp_path: Path) -> None:
    settings = Settings(**_base_kwargs(tmp_path))
    public = settings.public_dict()
    assert public['pve_token_secret'] == '***'
    assert settings.secret_value('pve_token_secret') == 'secret'


def test_write_and_read_roundtrip(tmp_path: Path) -> None:
    source = write_valid_env(tmp_path)
    loaded = load_settings(explicit_path=source, environ={})
    target = tmp_path / 'generated.env'
    write_env_file(target, loaded.settings)
    assert target.stat().st_mode & 0o777 == 0o600
    again = load_settings(explicit_path=target, environ={})
    assert again.settings.pve_url == loaded.settings.pve_url
    assert again.settings.pve_node == loaded.settings.pve_node


def test_rejects_group_readable_env(valid_env: Path) -> None:
    valid_env.chmod(0o644)
    with pytest.raises(ConfigError, match='0600'):
        load_settings(explicit_path=valid_env, environ={})


def test_missing_explicit_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match='not found'):
        load_settings(explicit_path=tmp_path / 'absent.env', environ={})


def test_placeholder_fields_flags_example_url_and_filler_secret(tmp_path: Path) -> None:
    from pvepack.config.models import placeholder_fields

    kwargs = _base_kwargs(tmp_path)
    kwargs['pve_url'] = 'https://pve.example.lan:8006/api2/json'
    kwargs['pve_token_secret'] = 'replace-me'
    settings = Settings(**kwargs)
    found = placeholder_fields(settings)
    assert 'pve_url' in found
    assert 'pve_token_secret' in found


def test_loader_warns_with_env_names_for_placeholders(tmp_path: Path) -> None:
    inbox = tmp_path / 'iso'
    inbox.mkdir()
    path = tmp_path / '.env'
    path.write_text(
        'PVE_URL=https://pve.example.lan:8006/api2/json\n'
        'PVE_NODE=pve\n'
        'PVE_AUTH_MODE=token\n'
        'PVE_TOKEN_ID=pvepack@pve!build\n'
        'PVE_TOKEN_SECRET=replace-me\n'
        'PVE_ISO_STORAGE=local\n'
        'PVE_VM_STORAGE=local-lvm\n'
        'PVE_BRIDGE=vmbr0\n'
        'PVE_TEMPLATE_VMID_RANGE=9100-9199\n'
        f'ISO_INBOX={inbox}\n',
        encoding='utf-8',
    )
    path.chmod(0o600)
    loaded = load_settings(explicit_path=path, environ={})
    joined = ' '.join(loaded.warnings)
    assert 'PVE_URL' in joined
    assert 'PVE_TOKEN_SECRET' in joined


def test_loader_has_no_placeholder_warning_for_real_values(valid_env: Path) -> None:
    loaded = load_settings(explicit_path=valid_env, environ={})
    assert not any('placeholder' in warning for warning in loaded.warnings)


def test_template_vmid_is_optional_and_validated(tmp_path: Path) -> None:
    kwargs = _base_kwargs(tmp_path)
    kwargs['template_vmid'] = '9150'
    assert Settings(**kwargs).template_vmid == 9150

    kwargs['template_vmid'] = ''
    assert Settings(**kwargs).template_vmid is None


    kwargs['template_vmid'] = '99'
    with pytest.raises(ValueError, match='between 100'):
        Settings(**kwargs)


def test_template_vmid_process_environment_override(valid_env: Path) -> None:
    loaded = load_settings(explicit_path=valid_env, environ={'PVE_TEMPLATE_VMID': '9150'})
    assert loaded.settings.template_vmid == 9150


def test_missing_configuration_points_at_setup(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(tmp_path / 'absent.env'))
    with pytest.raises(ConfigError, match='pvepack setup'):
        load_settings(environ={})


def test_template_like_env_file_is_accepted_without_private_mode(tmp_path: Path) -> None:
    """The shipped example holds placeholders only, so `setup --env-file` works."""
    example = Path(__file__).resolve().parents[2] / 'config' / 'pvepack.env.example'
    loaded = load_settings(explicit_path=example, environ={})
    assert loaded.settings.pve_node == 'pve'
    assert loaded.settings.pve_token_secret is not None
    assert loaded.settings.pve_token_secret.get_secret_value() == 'replace-me'


def test_real_secret_in_a_loose_file_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / 'real.env'
    path.write_text(
        'PVE_URL=https://pve.test:8006/api2/json\n'
        'PVE_NODE=pve\n'
        'PVE_AUTH_MODE=token\n'
        'PVE_TOKEN_ID=pvepack@pve!build\n'
        'PVE_TOKEN_SECRET=a-real-secret-value\n'
        'PVE_TEMPLATE_VMID_RANGE=9100-9199\n'
        f'ISO_INBOX={tmp_path / "iso"}\n',
        encoding='utf-8',
    )
    path.chmod(0o644)
    with pytest.raises(ConfigError, match='mode 0600'):
        load_settings(explicit_path=path, environ={})
