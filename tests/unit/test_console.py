from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from prompt_toolkit.document import Document
from typer.testing import CliRunner

from pvepack.cli import _complete_assets, _complete_media_ids, _complete_profiles, _complete_release_ids, app
from pvepack.console import PvepackCompleter, _is_mutating, should_launch_console


def _completions(text: str) -> list[str]:
    return [completion.text for completion in PvepackCompleter().get_completions(Document(text), None)]


def test_console_completes_commands_and_releases() -> None:
    assert 'phases' in _completions('pha')
    assert 'build' in _completions('bu')
    assert 'windows-11-ltsc2024' in _completions('build win')
    assert 'windows-11-ltsc2024' in _completions('build ')


def test_console_completes_profiles_per_release() -> None:
    assert _completions('build windows-11-ltsc2024 --profile ') == ['standard', 'lightweight']
    assert _completions('build windows-10-ltsc2021 --profile l') == ['lightweight']
    assert _completions('build debian-13 --profile ') == []
    assert '--profile' in _completions('build windows-11-ltsc2024 ')


def test_console_does_not_complete_removed_commands() -> None:
    assert _completions('val') == []
    assert _completions('packer ') == ['validate']


def test_console_completes_media_and_options() -> None:
    assert 'list' in _completions('media ')
    assert 'win11-ltsc2024-eval-en-us' in _completions('media download win')
    assert '--profile' in _completions('build --pro')
    assert 'standard' in _completions('build --profile st')
    assert 'virtio-win' in _completions('media download --asset vir')


def test_console_mutating_detection() -> None:
    assert _is_mutating(['build', 'windows-11-ltsc2024'])
    assert not _is_mutating(['build', 'windows-11-ltsc2024', '--dry-run'])
    assert _is_mutating(['media', 'download', 'win11-ltsc2024-eval-en-us'])
    assert not _is_mutating(['doctor'])


def test_cli_completion_callbacks_use_catalog() -> None:
    assert 'windows-11-ltsc2024' in _complete_release_ids('win')
    assert 'win11-ltsc2024-eval-en-us' in _complete_media_ids('win')
    assert _complete_profiles('') == ['standard', 'lightweight']
    assert _complete_assets('cloud') == ['cloudbase-init']


def test_console_is_not_launched_for_non_tty(monkeypatch) -> None:
    monkeypatch.delenv('CI', raising=False)
    monkeypatch.setenv('PVEPACK_CONSOLE', 'auto')
    monkeypatch.setattr('sys.stdin', SimpleNamespace(isatty=lambda: False))
    monkeypatch.setattr('sys.stdout', SimpleNamespace(isatty=lambda: False))
    assert not should_launch_console()


def test_console_command_requires_tty() -> None:
    result = CliRunner().invoke(app, ['console'])
    assert result.exit_code != 0
    assert 'interactive terminal' in result.output


def test_launcher_script_is_valid_shell() -> None:
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(['bash', '-n', str(root / 'scripts' / 'pvepack')], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_console_missing_required_argument_skips_confirm() -> None:
    from pvepack.console import _missing_required

    assert _missing_required(['build'])
    assert not _missing_required(['build', 'windows-11-ltsc2024', '--dry-run'])
    assert not _missing_required(['doctor'])
