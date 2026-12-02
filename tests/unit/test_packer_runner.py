from __future__ import annotations

from pathlib import Path

import pytest

from pvepack.errors import PrereqError
from pvepack.packer import runner


def test_missing_packer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, 'find_packer', lambda: None)
    with pytest.raises(PrereqError, match='not installed'):
        runner.validate_packer(tmp_path)


def test_validate_runs_init_then_validate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(argv: list[str], cwd: Path, timeout: int = 600) -> runner.PackerResult:
        calls.append(argv)
        return runner.PackerResult(argv, 0, 'ok', '')

    monkeypatch.setattr(runner, 'run_packer', fake_run)
    var_file = tmp_path / 'vars.hcl'
    var_file.write_text('x = 1', encoding='utf-8')
    hcl = tmp_path / 'hcl'
    hcl.mkdir()
    runner.validate_packer(hcl, var_file)
    assert calls[0] == ['init', '.']
    assert calls[1][0] == 'validate'
    assert '-var-file' in calls[1]


def test_validate_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    def fake_run(argv: list[str], cwd: Path, timeout: int = 600) -> runner.PackerResult:
        if argv[0] == 'init':
            return runner.PackerResult(argv, 0, '', '')
        return runner.PackerResult(argv, 1, '', 'bad hcl')

    monkeypatch.setattr(runner, 'run_packer', fake_run)
    with pytest.raises(PrereqError, match='packer validate failed'):
        runner.validate_packer(tmp_path)


def test_parse_packer_version() -> None:
    assert runner.parse_packer_version('Packer v1.16.2') == '1.16.2'
    assert runner.parse_packer_version('Packer 1.9.4\n') == '1.9.4'
    assert runner.parse_packer_version(None) is None


def test_packer_pin_is_declared() -> None:
    assert runner.PACKER_VERSION == '1.16.2'


def test_ensure_plugins_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(
        runner,
        'run_packer',
        lambda argv, cwd, timeout=600: runner.PackerResult(argv, 1, '', 'missing plugin'),
    )
    with pytest.raises(PrereqError, match='packer init failed'):
        runner.ensure_plugins(tmp_path)
