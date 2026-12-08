from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import write_valid_env
from pvepack.build import runner as runner_module
from pvepack.config.loader import load_settings
from pvepack.errors import BuildError


def _settings(tmp_path: Path):
    return load_settings(explicit_path=write_valid_env(tmp_path), environ={}).settings


class TemplateClient:
    def __init__(self, template: int = 1, error: Exception | None = None) -> None:
        self._template = template
        self._error = error

    def request(self, method: str, path: str):
        if self._error is not None:
            raise self._error
        return {'template': self._template, 'name': 'pvepack-test'}

    def close(self) -> None:
        pass


def test_stream_to_log_tees_output_with_private_mode(tmp_path: Path) -> None:
    log = tmp_path / 'packer.log'
    code = runner_module._stream_to_log(
        ['bash', '-c', 'echo hello; echo err >&2; exit 0'], tmp_path, log, 30
    )
    assert code == 0
    assert 'hello' in log.read_text()
    assert 'err' in log.read_text()
    assert log.stat().st_mode & 0o777 == 0o600


def test_stream_to_log_returns_returncode(tmp_path: Path) -> None:
    code = runner_module._stream_to_log(['bash', '-c', 'exit 7'], tmp_path, tmp_path / 'l.log', 30)
    assert code == 7


def test_verify_template_ok(tmp_path: Path) -> None:
    verified, detail = runner_module.verify_template(
        _settings(tmp_path), 9100, client_factory=lambda s: TemplateClient(template=1)
    )
    assert verified
    assert 'is a template' in detail


def test_verify_template_rejects_non_template(tmp_path: Path) -> None:
    verified, detail = runner_module.verify_template(
        _settings(tmp_path), 9100, client_factory=lambda s: TemplateClient(template=0)
    )
    assert not verified
    assert 'not a template' in detail


def _plan(tmp_path: Path):
    run_dir = tmp_path / 'builds' / 'run'
    return SimpleNamespace(
        failed=False,
        run_id='run',
        run_dir=run_dir,
        answer_dir=run_dir / 'answer',
        release=SimpleNamespace(
            id='windows-11-ltsc2024',
            display_name='Windows 11 test',
            is_installation_only=False,
            is_linux=False,
        ),
        media=SimpleNamespace(evaluation_only=True),
        replace_vmid=None,
        profile='standard',
        vmid=9100,
        vm_name='pvepack-test',
        values={},
    )


def test_run_live_build_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(tmp_path)
    var = plan.run_dir / 'build.pkrvars.hcl'

    def fake_var(plan, settings):
        plan.run_dir.mkdir(parents=True, exist_ok=True)
        var.write_text('vm_id = 9100\n', encoding='utf-8')
        return var

    calls: list[list[str]] = []

    def fake_runner(argv, cwd, log_path, timeout):
        calls.append(argv)
        return 0

    monkeypatch.setattr(runner_module, 'write_var_file', fake_var)
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    outcome = runner_module.run_live_build(
        plan,
        _settings(tmp_path),
        runner=fake_runner,
        client_factory=lambda s: TemplateClient(template=1),
    )
    assert outcome.template_verified
    assert outcome.seal_recovered is False
    assert calls and calls[0][0] == '/bin/packer'
    assert calls[0][2] == '-on-error=abort'
    assert Path(calls[0][4]).is_absolute()
    assert Path(calls[0][5]).is_absolute()
    summary = json.loads((plan.run_dir / 'build.json').read_text())
    assert summary['packer_returncode'] == 0
    assert summary['seal_recovered'] is False
    assert summary['template_verified'] is True
    # The var-file carries the PVE token secret; it is removed after success.
    assert not var.exists()


def test_run_live_build_failure_writes_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(runner_module, '_cleanup_failed_vm', lambda *a, **k: None)
    monkeypatch.setattr(runner_module, '_delete_generated_isos', lambda *a, **k: None)
    with pytest.raises(BuildError, match='packer build failed'):
        runner_module.run_live_build(plan, _settings(tmp_path), runner=lambda *args: 2)
    summary = json.loads((plan.run_dir / 'build.json').read_text())
    assert summary['packer_returncode'] == 2
    assert summary['seal_recovered'] is False
    assert summary['template_verified'] is False


def test_run_live_build_refuses_failed_plan(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    plan.failed = True
    with pytest.raises(BuildError, match='failed checks'):
        runner_module.run_live_build(plan, _settings(tmp_path), runner=lambda *args: 0)


def test_concurrent_build_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(tmp_path)
    settings = _settings(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    with runner_module._build_lock(settings), pytest.raises(BuildError, match='another live build'):
        runner_module.run_live_build(plan, settings, runner=lambda *args: 0)


def test_stream_to_log_reports_lines(tmp_path: Path) -> None:
    seen: list[str] = []
    code = runner_module._stream_to_log(
        ['bash', '-c', 'echo "==> phase one"; echo oops >&2'],
        tmp_path,
        tmp_path / 'log.txt',
        30,
        on_line=seen.append,
    )
    assert code == 0
    assert any('phase one' in line for line in seen)


def test_run_live_build_recovers_after_sealed_disconnect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    plan = _plan(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')

    def fake_runner(argv, cwd, log_path, timeout):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text('Running: sysprep.exe /generalize ...\n', encoding='utf-8')
        return 1

    outcome = runner_module.run_live_build(
        plan, _settings(tmp_path), runner=fake_runner,
        client_factory=lambda s: TemplateClient(template=1),
    )
    assert outcome.template_verified
    assert outcome.returncode == 1
    assert outcome.seal_recovered is True
    summary = json.loads((plan.run_dir / 'build.json').read_text())
    assert summary['seal_recovered'] is True


def test_run_live_build_recovers_when_seal_shutdown_lands_after_packer_abort(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    # Packer aborts (401) before "Running: sysprep.exe" is flushed, but the
    # seal still shuts the VM down a moment later.
    monkeypatch.setattr(runner_module, '_wait_vm_stopped', lambda *a, **k: True)

    def fake_runner(argv, cwd, log_path, timeout):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text('Provisioning with powershell script: seal-sysprep.ps1\n', encoding='utf-8')
        return 1

    outcome = runner_module.run_live_build(
        plan, _settings(tmp_path), runner=fake_runner,
        client_factory=lambda s: TemplateClient(template=1),
    )
    assert outcome.template_verified
    assert outcome.returncode == 1
    assert outcome.seal_recovered is True


def test_run_live_build_does_not_fabricate_template_when_seal_never_shuts_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(runner_module, '_wait_vm_stopped', lambda *a, **k: False)
    cleaned: list[tuple[int, str]] = []

    def fake_cleanup(settings, vmid, vm_name, client_factory=None):
        cleaned.append((vmid, vm_name))

    monkeypatch.setattr(runner_module, '_cleanup_failed_vm', fake_cleanup)
    monkeypatch.setattr(runner_module, '_delete_generated_isos', lambda *a, **k: None)

    def fake_runner(argv, cwd, log_path, timeout):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            'Provisioning with powershell script: /x/seal-sysprep.ps1\n'
            'Error uploading script: connection reset\n',
            encoding='utf-8',
        )
        return 1

    with pytest.raises(BuildError, match='packer build failed'):
        runner_module.run_live_build(
            plan, _settings(tmp_path), runner=fake_runner,
            client_factory=lambda s: TemplateClient(template=1),
        )
    assert cleaned == [(9100, 'pvepack-test')]
    summary = json.loads((plan.run_dir / 'build.json').read_text())
    assert summary['seal_recovered'] is False
    assert summary['template_verified'] is False


class FinalizeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, object] | None]] = []
        self.converted = False

    def request(self, method: str, path: str, data: dict[str, object] | None = None) -> object:
        self.calls.append((method, path, data))
        if path.endswith('/config'):
            return {
                'name': 'pvepack-test',
                'template': 1 if self.converted else 0,
                'ide0': 'local:iso/answer.iso,media=cdrom',
                'boot': 'order=ide0;scsi0',
            }
        if path.endswith('/status/current'):
            return {'status': 'stopped'}
        if path.endswith('/template'):
            self.converted = True
            return 'UPID:test'
        if '/tasks/' in path:
            return {'status': 'stopped', 'exitstatus': 'OK'}
        return {}

    def close(self) -> None:
        pass


def test_finalize_template_attaches_configdrive2_cloud_init(tmp_path: Path) -> None:
    client = FinalizeClient()
    verified, detail = runner_module.finalize_template(
        _settings(tmp_path), 9102, client_factory=lambda s: client
    )
    assert verified
    assert 'is a template' in detail
    cloud_init = [
        data for method, path, data in client.calls
        if method == 'PUT' and path.endswith('/config') and data and 'citype' in data
    ]
    assert len(cloud_init) == 1
    assert cloud_init[0]['citype'] == 'configdrive2'
    assert cloud_init[0]['ciupgrade'] == '0'
    assert cloud_init[0]['ipconfig0'] == 'ip=dhcp'
    assert any('cloudinit' in str(value) for value in cloud_init[0].values())


def test_finalize_template_skips_cloud_init_for_installation_only(tmp_path: Path) -> None:
    client = FinalizeClient()
    verified, _ = runner_module.finalize_template(
        _settings(tmp_path), 9102, client_factory=lambda s: client, cloud_init=False
    )
    assert verified
    assert not [
        data for method, path, data in client.calls
        if method == 'PUT' and data and 'citype' in data
    ]


class RecordingClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def request(self, method: str, path: str, data: object | None = None) -> dict[str, object]:
        self.calls.append((method, path))
        return {}

    def close(self) -> None:
        pass


def test_uploaded_iso_parsing_strips_ansi_and_deduplicates(tmp_path: Path) -> None:
    log = tmp_path / 'packer.log'
    log.write_text(
        '\x1b[32m==> Uploaded ISO to local:iso/packer123.iso\x1b[0m\n'
        '==> Uploaded ISO to local:iso/packer123.iso\n'
        '==> Uploaded ISO to local:iso/packer456.iso\n',
        encoding='utf-8',
    )
    assert runner_module._uploaded_isos(log) == [
        'local:iso/packer123.iso',
        'local:iso/packer456.iso',
    ]


def test_delete_generated_isos_calls_pve_delete(tmp_path: Path) -> None:
    log = tmp_path / 'packer.log'
    log.write_text('==> Uploaded ISO to local:iso/packer123.iso\n', encoding='utf-8')
    client = RecordingClient()
    runner_module._delete_generated_isos(
        _settings(tmp_path), log, client_factory=lambda s: client
    )
    assert client.calls
    assert client.calls[0][0] == 'DELETE'
    assert 'packer123.iso' in client.calls[0][1]


def test_stream_to_log_enforces_timeout_while_streaming(tmp_path: Path) -> None:
    import time

    started = time.monotonic()
    with pytest.raises(BuildError, match='timed out'):
        runner_module._stream_to_log(
            ['bash', '-c', 'sleep 60'], tmp_path, tmp_path / 'timeout.log', 2
        )
    assert time.monotonic() - started < 30


class NamedClient:
    def __init__(self, name: str, template: int = 0) -> None:
        self._name = name
        self._template = template

    def request(self, method: str, path: str):
        return {'name': self._name, 'template': self._template, 'status': 'stopped'}

    def close(self) -> None:
        pass


def test_finalize_refuses_a_vm_with_another_name(tmp_path: Path) -> None:
    verified, detail = runner_module.finalize_template(
        _settings(tmp_path),
        9100,
        expected_name='pvepack-test',
        client_factory=lambda s: NamedClient('someone-else'),
    )
    assert not verified
    assert 'expected' in detail


def test_verify_template_checks_the_expected_name(tmp_path: Path) -> None:
    verified, detail = runner_module.verify_template(
        _settings(tmp_path),
        9100,
        expected_name='pvepack-test',
        client_factory=lambda s: NamedClient('someone-else', template=1),
    )
    assert not verified
    assert 'expected' in detail


def test_packer_env_passes_a_combined_ca_bundle(tmp_path: Path) -> None:
    ca = tmp_path / 'pve-ca.pem'
    ca.write_text('-----BEGIN CERTIFICATE-----\nPVE\n', encoding='utf-8')
    settings = _settings(tmp_path).model_copy(update={'pve_ca_bundle': ca})
    run_dir = tmp_path / 'run'
    run_dir.mkdir()
    env = runner_module._packer_env(settings, run_dir)
    assert env is not None
    bundle = Path(env['SSL_CERT_FILE'])
    assert bundle.is_file()
    assert bundle.stat().st_mode & 0o777 == 0o600
    assert 'PVE' in bundle.read_text()


def test_packer_env_is_inherited_without_a_ca_bundle(tmp_path: Path) -> None:
    assert runner_module._packer_env(_settings(tmp_path), tmp_path) is None


def test_profile_report_is_parsed_from_the_log() -> None:
    line = (
        '[23:02:44] ==> proxmox-iso.windows: pvepack-profile-report: '
        '{"schema_version":2,"profile":"lightweight","summary":{"failed":1},'
        '"actions":[{"name":"remove-installed:Xbox","status":"failed"}]}'
    )
    report = runner_module._profile_report(line)
    assert report is not None
    assert report['profile'] == 'lightweight'
    assert report['summary']['failed'] == 1


def test_profile_report_is_absent_for_other_builds() -> None:
    assert runner_module._profile_report('[1] ==> proxmox-iso.windows: connected') is None
    assert runner_module._profile_report('pvepack-profile-report: not-json') is None


class DescriptionClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.templated = False

    def request(self, method: str, path: str, **kwargs):
        self.calls.append((method, path, dict(kwargs.get('data') or {})))
        if method == 'POST' and path.endswith('/template'):
            self.templated = True
        if path.endswith('/config'):
            return {
                'name': 'pvepack-test',
                'template': 1 if self.templated else 0,
                'ide2': 'local:iso/x.iso,media=cdrom',
            }
        if '/tasks/' in path:
            return {'status': 'stopped', 'exitstatus': 'OK'}
        return {'status': 'stopped'}

    def close(self) -> None:
        pass


def test_finalize_sets_the_template_description(tmp_path: Path) -> None:
    client = DescriptionClient()
    verified, detail = runner_module.finalize_template(
        _settings(tmp_path),
        9100,
        expected_name='pvepack-test',
        client_factory=lambda s: client,
        description='pvepack template\nrelease: test',
    )
    assert verified, detail
    descriptions = [data['description'] for _, _, data in client.calls if 'description' in data]
    assert descriptions == ['pvepack template\nrelease: test']


def test_replaced_template_is_destroyed_after_verification(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []

    class Client:
        def request(self, method: str, path: str):
            calls.append((method, path))
            if '/tasks/' in path:
                return {'status': 'stopped', 'exitstatus': 'OK'}
            return 'UPID:pve:0001'

        def close(self) -> None:
            pass

    runner_module._destroy_template(_settings(tmp_path), 9105, lambda s: Client())
    assert ('DELETE', 'nodes/pve/qemu/9105') in calls


def test_seal_progress_is_reported_to_the_operator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(tmp_path)
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(runner_module, '_wait_vm_stopped', lambda *a, **k: True)

    def fake_runner(argv, cwd, log_path, timeout):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            'Provisioning with powershell script: seal-sysprep.ps1\n', encoding='utf-8'
        )
        return 1

    events: list[str] = []
    runner_module.run_live_build(
        plan,
        _settings(tmp_path),
        runner=fake_runner,
        client_factory=lambda s: TemplateClient(template=1),
        on_event=events.append,
    )
    assert any('seal started' in event for event in events)
    assert any('powered off after sysprep' in event for event in events)
    assert any('converting VM 9100' in event for event in events)


def test_linux_shutdown_progress_uses_linux_wording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(tmp_path)
    plan.release.is_linux = True
    monkeypatch.setattr(
        runner_module, 'write_var_file', lambda plan, settings: plan.run_dir / 'vars.hcl'
    )
    monkeypatch.setattr(runner_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(runner_module, '_wait_vm_stopped', lambda *a, **k: True)

    def fake_runner(argv, cwd, log_path, timeout):
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text('Provisioning with shell script: shutdown.sh\n', encoding='utf-8')
        return 1

    events: list[str] = []
    runner_module.run_live_build(
        plan,
        _settings(tmp_path),
        runner=fake_runner,
        client_factory=lambda s: TemplateClient(template=1),
        on_event=events.append,
    )
    assert any('shutdown started' in event for event in events)
    assert not any('WinRM' in event or 'sysprep' in event for event in events)
