from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from conftest import write_valid_env
from pvepack.cli import EPILOG, app

runner = CliRunner()


def test_version() -> None:
    result = runner.invoke(app, ['version'])
    assert result.exit_code == 0
    assert '0.3.0' in result.stdout


def test_rich_help_has_examples_and_completion() -> None:
    result = runner.invoke(app, ['--help'])
    assert result.exit_code == 0
    assert 'Examples' in result.stdout
    assert 'Core' in result.stdout
    # The completion flags live in the epilog; assert the source text because a
    # TTY-less CI terminal renders and wraps the epilog differently from a shell.
    assert '--show-completion' in EPILOG
    assert '--install-completion' in EPILOG


def test_short_help() -> None:
    result = runner.invoke(app, ['-h'])
    assert result.exit_code == 0
    assert 'Usage:' in result.stdout


def test_list_contains_releases() -> None:
    result = runner.invoke(app, ['list', '--json'])
    assert result.exit_code == 0
    assert 'windows-11-ltsc2024' in result.stdout
    assert 'installation_only' in result.stdout


def test_doctor_without_env_fails(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ['doctor', '--offline'])
    assert result.exit_code == 2
    assert 'error' in result.stdout.lower()


def test_setup_from_file(tmp_path: Path) -> None:
    source = write_valid_env(tmp_path)
    target = tmp_path / 'generated.env'
    result = runner.invoke(
        app,
        ['setup', '--env-file', str(source), '--target', str(target), '--skip-pve-check'],
    )
    assert result.exit_code == 0, result.stdout
    assert target.exists()
    assert target.stat().st_mode & 0o777 == 0o600



def test_media_download_respects_resume_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(Path.cwd())
    source = write_valid_env(tmp_path)
    text = source.read_text().replace('MEDIA_DOWNLOAD_RESUME=true', 'MEDIA_DOWNLOAD_RESUME=false')
    env = tmp_path / 'assisted.env'
    env.write_text(text)
    env.chmod(0o600)
    from pvepack.media.inbox import part_path
    from pvepack.media.loader import get_media

    pin = get_media('win11-ltsc2024-eval-en-us')
    part_path(
        __import__('pvepack.config.loader', fromlist=['load_settings']).load_settings(
            explicit_path=env, environ={}
        ).settings,
        pin,
    ).write_bytes(b'partial')
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['media', 'download', pin.id], input='n\n')
    assert result.exit_code == 1
    assert 'Resume is disabled' in result.stdout


def test_setup_check(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    source = write_valid_env(tmp_path)
    result = runner.invoke(app, ['setup', '--env-file', str(source), '--check'])
    assert result.exit_code == 0
    assert 'valid' in result.stdout


def test_setup_check_reports_placeholder_warnings(tmp_path: Path, monkeypatch) -> None:
    source = write_valid_env(tmp_path)
    text = source.read_text().replace(
        'PVE_URL=https://pve.test:8006/api2/json',
        'PVE_URL=https://pve.example.lan:8006/api2/json',
    )
    env = tmp_path / 'placeholder.env'
    env.write_text(text, encoding='utf-8')
    env.chmod(0o600)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['setup', '--check'])
    assert result.exit_code == 0
    assert 'warning' in result.stdout.lower()
    assert 'PVE_URL' in result.stdout


def test_verbosity_flags_parse(monkeypatch) -> None:
    import pvepack.cli as cli

    for args in (['version'], ['-v', 'version'], ['-vv', 'version']):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, result.output
    monkeypatch.setattr(cli, 'PROGRESS_ENABLED', True)
    result = runner.invoke(app, ['--quiet', 'version'])
    assert result.exit_code == 0
    assert cli.PROGRESS_ENABLED is False


def test_phases_command_prints_runbook() -> None:
    result = runner.invoke(app, ['phases'])
    assert result.exit_code == 0
    assert 'Media' in result.output
    assert 'Build' in result.output
    assert 'media download' in result.output


def test_build_unknown_release_fails(tmp_path: Path, monkeypatch) -> None:
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    result = runner.invoke(app, ['build', 'no-such-release', '--dry-run'])
    assert result.exit_code == 2
    assert 'unknown release' in result.output.lower()


def test_dry_run_writes_no_secret_var_file(tmp_path: Path, monkeypatch) -> None:
    from types import SimpleNamespace

    from pvepack import cli as cli_module

    plan = SimpleNamespace(
        release=SimpleNamespace(id='windows-11-ltsc2024'),
        profile='standard',
        checks=[],
        rendered=[],
        run_dir=tmp_path / 'run',
        vmid=9100,
        vm_name='win11-ltsc2024-standard',
        iso_file='local:iso/win.iso',
        values={},
        failed=False,
    )
    monkeypatch.setattr(cli_module, 'load_settings', lambda: SimpleNamespace(settings=object()))
    monkeypatch.setattr(cli_module, 'plan_build', lambda *args, **kwargs: plan)
    monkeypatch.setattr(cli_module, 'write_plan', lambda plan: tmp_path / 'plan.json')
    monkeypatch.setattr(
        cli_module,
        'write_var_file',
        lambda *args, **kwargs: pytest.fail('dry run must not write the var-file'),
    )
    result = runner.invoke(app, ['build', 'windows-11-ltsc2024', '--dry-run'])
    assert result.exit_code == 0, result.stdout
    assert 'no var-file written' in result.stdout


def _fake_plan(tmp_path):
    from types import SimpleNamespace

    return SimpleNamespace(
        release=SimpleNamespace(id='windows-server-2016', is_linux=False),
        profile='none',
        checks=[],
        rendered=[],
        run_dir=tmp_path / 'run',
        vmid=9104,
        vm_name='server2016',
        iso_file='local:iso/w.iso',
        values={},
        failed=False,
    )


def _prepare_build(monkeypatch, tmp_path, plan):
    from types import SimpleNamespace

    from pvepack import cli as cli_module

    monkeypatch.setattr(cli_module, 'load_settings', lambda: SimpleNamespace(settings=object()))
    monkeypatch.setattr(cli_module, 'plan_build', lambda *a, **k: plan)
    monkeypatch.setattr(cli_module, 'write_plan', lambda plan: tmp_path / 'plan.json')
    monkeypatch.setattr(cli_module, 'write_var_file', lambda *a, **k: tmp_path / 'vars.hcl')
    return cli_module


def test_recovered_seal_does_not_echo_packer_errors(monkeypatch, tmp_path) -> None:
    from types import SimpleNamespace

    plan = _fake_plan(tmp_path)
    cli_module = _prepare_build(monkeypatch, tmp_path, plan)

    def fake_run(plan, settings, *, on_line, on_event, packer_dir):
        on_line('[1] ==> proxmox-iso.windows: Typing the boot command')
        on_line('[2] ==> proxmox-iso.windows: unknown error Post "https://x:5986/wsman": no route to host')
        on_line('[3] ==> proxmox-iso.windows: aborted: skipping cleanup of step "StepConnect"')
        on_event('seal started: the guest removes WinRM ...')
        return SimpleNamespace(
            log_path=tmp_path / 'packer.log',
            seal_recovered=True,
            template_verified=True,
            template_detail='VM 9104 is a template (server2016)',
            profile_report=None,
        )

    monkeypatch.setattr(cli_module, 'run_live_build', fake_run)
    result = runner.invoke(app, ['build', 'windows-server-2016', '--yes'])
    assert result.exit_code == 0, result.stdout
    assert 'Typing the boot command' in result.stdout
    assert 'no route to host' not in result.stdout
    assert 'aborted: skipping' not in result.stdout
    assert 'seal started' in result.stdout
    assert 'template created' in result.stdout


def test_failed_build_echoes_packer_errors(monkeypatch, tmp_path) -> None:
    from pvepack.errors import BuildError

    plan = _fake_plan(tmp_path)
    cli_module = _prepare_build(monkeypatch, tmp_path, plan)

    def fake_run(plan, settings, *, on_line, on_event, packer_dir):
        on_line('[1] ==> proxmox-iso.windows: unknown error Post "https://x:5986/wsman": no route to host')
        raise BuildError('packer build failed (exit 1)')

    monkeypatch.setattr(cli_module, 'run_live_build', fake_run)
    result = runner.invoke(app, ['build', 'windows-server-2016', '--yes'])
    assert result.exit_code == 5
    assert 'no route to host' in ' '.join(result.stdout.split())
