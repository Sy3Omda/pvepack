from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from pvepack.cli import app
from pvepack.config.loader import load_settings
from pvepack.status import collect_status


def test_collect_status_is_local_and_secret_free(valid_env: Path) -> None:
    settings = load_settings(explicit_path=valid_env, environ={}).settings
    rows = collect_status(settings)
    values = {row.field: row.value for row in rows}
    assert values['version']
    assert values['proxmox'] == 'https://pve.test:8006/api2/json (pve)'
    from pvepack.media.loader import load_media

    assert values['media present'].endswith(f"/{len(load_media())}")
    assert 'test-token-value' not in json.dumps(values)
    assert 'test-winrm-value' not in json.dumps(values)


def test_status_json_command(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from conftest import write_valid_env
    from pvepack import cli as cli_module
    from pvepack import status as status_module

    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    monkeypatch.setattr(cli_module, 'load_settings', lambda: loaded)
    monkeypatch.setattr(status_module, 'load_media', lambda: [])
    result = CliRunner().invoke(app, ['status', '--json'])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.output)
    assert payload['proxmox'] == 'https://pve.test:8006/api2/json (pve)'
    assert payload['media present'] == '0/0'
    assert 'latest build' in payload
