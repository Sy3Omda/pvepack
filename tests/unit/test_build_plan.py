from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from conftest import write_valid_env
from pvepack.build import plan as plan_module
from pvepack.catalog.loader import load_releases
from pvepack.config.loader import load_settings
from pvepack.errors import BuildError
from pvepack.media.loader import load_media

REPO_ROOT = Path(__file__).resolve().parents[2]


class FakeClient:
    def nodes(self):
        return [{'node': 'pve'}]

    def node_storages(self, node: str):
        return [
            {'storage': 'local', 'content': 'iso,vztmpl'},
            {'storage': 'local-lvm', 'content': 'images,rootfs'},
        ]

    def network_interfaces(self, node: str):
        return [{'iface': 'vmbr0', 'type': 'bridge'}]

    def cluster_resources(self):
        return [{'vmid': 100, 'type': 'qemu'}]

    def permissions(self):
        from pvepack.proxmox.privileges import REQUIRED_PRIVILEGES

        return {'': {privilege: 1 for privilege in REQUIRED_PRIVILEGES}}

    def storage_content(self, node: str, storage: str, content: str | None = None):
        pin = _media()
        virtio = plan_module.load_software('virtio-win')
        return [
            {'volid': f'local:iso/{pin.file_name}'},
            {'volid': f'local:iso/{virtio.file_name}'},
        ]

    def close(self) -> None:
        pass


def _release():
    releases = load_releases(REPO_ROOT / 'catalog' / 'releases')
    return next(release for release in releases if release.id == 'windows-11-ltsc2024')


def _media():
    pins = load_media(REPO_ROOT / 'catalog' / 'media')
    return next(pin for pin in pins if pin.id == 'win11-ltsc2024-eval-en-us')


def _prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    release = _release()
    media = _media()
    inbox = tmp_path / 'iso'
    inbox.mkdir(exist_ok=True)
    target = inbox / media.file_name
    target.write_bytes(b'')
    (tmp_path / 'packer' / 'os' / release.id).mkdir(parents=True)
    (tmp_path / 'packer' / 'os' / release.id / 'Autounattend.xml').write_text(
        '<root><Name>{{COMPUTER_NAME}}</Name><P>{{ADMIN_PASSWORD}}</P></root>', encoding='utf-8'
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_module, 'get_release', lambda release_id: release)
    monkeypatch.setattr(plan_module, 'get_media', lambda media_id: media)
    monkeypatch.setattr(plan_module, 'find_packer', lambda: '/bin/packer')

    def fake_software(component: str):
        return SimpleNamespace(component=component, file_name=f'{component}.iso')

    asset = tmp_path / 'cloudbase-init.msi'
    asset.write_bytes(b'x')
    monkeypatch.setattr(plan_module, 'load_software', fake_software)
    monkeypatch.setattr(plan_module, 'asset_path', lambda pin: asset)


def _settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    env = write_valid_env(tmp_path)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    return load_settings(environ={}).settings


def test_dry_run_plan_renders_and_selects_a_free_vmid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(settings, 'windows-11-ltsc2024', client_factory=lambda s: FakeClient())
    assert not plan.failed, [check for check in plan.checks if check.failed]
    assert plan.vmid == 9100
    assert len(plan.rendered) == 1
    assert (plan.answer_dir / 'Autounattend.xml').is_file()
    record = plan_module.write_plan(plan)
    assert record.is_file()
    assert record.stat().st_mode & 0o777 == 0o600
    assert '"vmid": 9100' in record.read_text()
    plan_module.write_var_file(plan, settings)
    var_text = (plan.run_dir / 'build.pkrvars.hcl').read_text()
    assert 'insecure_skip_tls_verify = false' in var_text
    assert 'update_passes = 0' in var_text
    assert 'cores = 2' in var_text
    assert 'profile = "standard"' in var_text
    assert f'winrm_username = "{plan.values["BUILD_USER"]}"' in var_text


def test_packer_build_wires_security_updates_and_profile_stage() -> None:
    build = (REPO_ROOT / 'packer' / 'build.pkr.hcl').read_text(encoding='utf-8')
    assert build.count('apply-security-updates.ps1') == 8
    assert 'PVEPACK_UPDATE_FINAL=true' in build
    assert 'apply-lightweight-profile.ps1' in build
    assert 'PVEPACK_PROFILE=${var.profile}' in build
    assert 'C:/ProgramData/pvepack/apply-security-updates.ps1' in build
    assert 'configure-windows-update.ps1' in build
    assert 'C:/ProgramData/pvepack/configure-windows-update.ps1' in build
    assert 'C:/ProgramData/pvepack/apply-lightweight-profile.ps1' in build
    assert 'C:/ProgramData/pvepack/seal-sysprep.ps1' in build
    assert build.count('elevated_user') == 7
    assert build.count('elevated_password') == 7
    assert r"Get-ChildItem -Path 'C:\\ProgramData\\pvepack' -Filter '*.msi'" in build


def test_ephemeral_static_network_renders_winrm_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings,
        'windows-11-ltsc2024',
        network_mode='ephemeral-static',
        build_ip='192.168.1.120/24',
        build_gateway='192.168.1.1',
        build_dns='192.168.1.1',
        client_factory=lambda s: FakeClient(),
    )
    assert plan.values['BUILD_NETWORK_MODE'] == 'ephemeral-static'
    assert plan.values['BUILD_IP'] == '192.168.1.120'
    plan_module.write_var_file(plan, settings)
    var_text = (plan.run_dir / 'build.pkrvars.hcl').read_text()
    assert 'winrm_host = "192.168.1.120"' in var_text
    assert f'winrm_username = "{plan.values["BUILD_USER"]}"' in var_text


def test_ephemeral_static_network_requires_complete_ipv4_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    with pytest.raises(plan_module.BuildError, match='build_gateway'):
        plan_module.plan_build(
            settings,
            'windows-11-ltsc2024',
            network_mode='ephemeral-static',
            build_ip='192.168.1.120/24',
            build_dns='192.168.1.1',
            client_factory=lambda s: FakeClient(),
        )


def test_unsupported_profile_fails_before_remote_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    with pytest.raises(plan_module.BuildError, match='profile'):
        plan_module.plan_build(
            settings,
            'windows-11-ltsc2024',
            profile='aggressive',
            client_factory=lambda s: FakeClient(),
        )


def test_occupied_vmid_override_fails(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings, 'windows-11-ltsc2024', vmid_override=100, client_factory=lambda s: FakeClient()
    )
    assert plan.failed
    assert any(check.name == 'vmid' and check.failed for check in plan.checks)
    assert plan.rendered


def test_missing_answer_templates_fail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    release = _release()
    for path in (tmp_path / 'packer' / 'os' / release.id).iterdir():
        path.unlink()
    (tmp_path / 'packer' / 'os' / release.id).rmdir()
    with pytest.raises(plan_module.BuildError, match='overlay not implemented'):
        plan_module.plan_build(settings, 'windows-11-ltsc2024', client_factory=lambda s: FakeClient())


def test_missing_overlay_raises_build_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    release = _release().model_copy(update={'id': 'no-such-overlay'})
    monkeypatch.setattr(plan_module, 'get_release', lambda release_id: release)
    with pytest.raises(plan_module.BuildError, match='overlay not implemented'):
        plan_module.plan_build(
            settings, 'no-such-overlay', client_factory=lambda s: FakeClient()
        )


def test_plan_skips_updates_when_requested(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings,
        'windows-11-ltsc2024',
        update_passes=4,
        client_factory=lambda s: FakeClient(),
    )
    plan_module.write_var_file(plan, settings)
    var_text = (plan.run_dir / 'build.pkrvars.hcl').read_text()
    assert 'update_passes = 4' in var_text


def test_linux_release_var_file_uses_ssh_and_http_answers(tmp_path: Path) -> None:
    settings = load_settings(explicit_path=write_valid_env(tmp_path), environ={}).settings
    releases = load_releases(REPO_ROOT / 'catalog' / 'releases')
    release = next(item for item in releases if item.id == 'debian-13')
    media = next(
        pin for pin in load_media(REPO_ROOT / 'catalog' / 'media')
        if pin.id == 'debian-13.7-amd64-dvd-1'
    )
    assert release.is_linux
    plan = plan_module.BuildPlan(
        release=release,
        profile='none',
        network_mode='dhcp',
        vmid=9108,
        vm_name='debian-13-none-test',
        run_id='run',
        run_dir=tmp_path / 'run',
        answer_dir=tmp_path / 'run' / 'answer',
        template_dir=tmp_path / 'packer' / 'os' / 'debian-13',
        media=media,
        iso_file=f'local:iso/{media.file_name}',
        values={'BUILD_USER': 'pvbuild-abcd', 'BUILD_PASSWORD': 'build-secret'},
    )
    body = plan_module.write_var_file(plan, settings).read_text(encoding='utf-8')
    assert 'ssh_username = "pvbuild-abcd"' in body
    assert 'ssh_password = "build-secret"' in body
    assert 'answer_dir = ' in body
    assert 'winrm_username' not in body
    assert 'answer_files' not in body


def test_vm_name_is_short_os_and_profile() -> None:
    releases = {
        release.id: release for release in load_releases(REPO_ROOT / 'catalog' / 'releases')
    }
    # The short_name is data: assert the naming rule, not a specific name.
    ten = releases['windows-10-ltsc2021']
    assert plan_module._vm_name(ten, 'standard') == f'{ten.short_name}-standard'
    eleven = releases['windows-11-ltsc2024']
    assert plan_module._vm_name(eleven, 'lightweight') == f'{eleven.short_name}-lightweight'
    server = releases['windows-server-2025']
    assert plan_module._vm_name(server, 'none') == server.short_name
    debian = releases['debian-13']
    assert plan_module._vm_name(debian, 'none') == debian.short_name


def test_var_file_carries_auth_mode_and_vlan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(settings, 'windows-11-ltsc2024', client_factory=lambda s: FakeClient())
    plan_module.write_var_file(plan, settings)
    text = (plan.run_dir / 'build.pkrvars.hcl').read_text()
    assert 'proxmox_username = "pvepack@pve!build"' in text
    assert 'proxmox_password = ""' in text
    assert 'vlan_tag = "50"' in text


def test_password_auth_is_written_for_packer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = write_valid_env(tmp_path)
    text = env.read_text().replace('PVE_AUTH_MODE=token', 'PVE_AUTH_MODE=password')
    text = text.replace('PVE_TOKEN_ID=pvepack@pve!build', 'PVE_USERNAME=pvepack@pve')
    text = text.replace('PVE_TOKEN_SECRET=test-token-value\n', '')
    text += 'PVE_PASSWORD=lab-password\n'
    env.write_text(text)
    monkeypatch.setenv('PVEPACK_ENV_FILE', str(env))
    settings = load_settings(environ={}).settings
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(settings, 'windows-11-ltsc2024', client_factory=lambda s: FakeClient())
    plan_module.write_var_file(plan, settings)
    body = (plan.run_dir / 'build.pkrvars.hcl').read_text()
    assert 'proxmox_username = "pvepack@pve"' in body
    assert 'proxmox_password = "lab-password"' in body
    assert 'proxmox_token_secret = ""' in body


def test_evaluation_media_is_reported_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(settings, 'windows-11-ltsc2024', client_factory=lambda s: FakeClient())
    licence = next(check for check in plan.checks if check.name == 'media licence')
    assert licence.status == 'warn'
    assert 'expires' in licence.detail


def test_dry_run_redacts_secrets_in_rendered_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings,
        'windows-11-ltsc2024',
        client_factory=lambda s: FakeClient(),
        redact_secrets=True,
    )
    rendered = (plan.answer_dir / 'Autounattend.xml').read_text()
    assert 'pvepack-dry-run' in rendered
    assert plan.values['ADMIN_PASSWORD'] == 'pvepack-dry-run'
    assert plan.values['BUILD_PASSWORD'] == 'pvepack-dry-run'


def test_linux_build_rejects_static_network_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    linux = SimpleNamespace(
        id='debian-13', profiles=[], media=['debian-13.7-amd64-dvd-1'],
        is_linux=True, is_installation_only=False, mode='customized',
        short_name='debian13', hardware=SimpleNamespace(image_index=1),
    )
    overlay = tmp_path / 'packer' / 'os' / 'debian-13'
    overlay.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(plan_module, 'get_release', lambda release_id: linux)
    monkeypatch.setattr(plan_module, 'get_media', lambda media_id: _media())
    with pytest.raises(BuildError, match='DHCP only'):
        plan_module.plan_build(
            settings,
            'debian-13',
            network_mode='ephemeral-static',
            build_ip='192.168.1.120/24',
            build_gateway='192.168.1.1',
            build_dns='192.168.1.1',
            client_factory=lambda s: FakeClient(),
        )


def test_profile_script_is_shared_and_conservative() -> None:
    overlays = ('windows-10-ltsc2021', 'windows-11-ltsc2024')
    bodies = {
        name: (REPO_ROOT / 'packer' / 'os' / name / 'apply-lightweight-profile.ps1').read_text(
            encoding='utf-8'
        )
        for name in overlays
    }
    assert bodies[overlays[0]] == bodies[overlays[1]], 'overlay copies drifted'
    body = bodies[overlays[0]]
    # Keep the profile additive: no removal of Edge/Defender/Windows Update and
    # no unsupported-setup bypasses.
    for banned in ('BypassNRO', 'LabConfig', 'wuauserv', 'DisableAntiSpyware', 'MicrosoftEdge'):
        assert banned not in body
    # A failed cosmetic action must be recorded, not thrown at the provisioner.
    assert 'Add-Action -Name $Name -Status' in body
    assert 'pvepack-profile-report:' in body
    assert 'HiberbootEnabled' in body
    assert 'cleanup-update-download-cache' in body
    # Packer's elevated wrapper exits with $LastExitCode, so the script must not
    # let a recorded native-command failure fail the provisioner.
    assert body.rstrip().endswith('exit 0')
    # PVEPACK_PROFILE is delivered as an elevated environment variable.
    assert '$env:PVEPACK_PROFILE' in body


class ExistingTemplateClient(FakeClient):
    """A client that already has a template named like this build's output."""

    def cluster_resources(self):
        name = f"{_release().short_name}-standard"
        return [
            {'vmid': 100, 'type': 'qemu'},
            {'vmid': 9105, 'type': 'qemu', 'template': 1, 'name': name},
        ]


def test_existing_template_blocks_a_rebuild_without_replace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings, 'windows-11-ltsc2024', client_factory=lambda s: ExistingTemplateClient()
    )
    assert plan.failed
    check = next(check for check in plan.checks if check.name == 'existing template')
    assert '--replace' in check.detail


def test_replace_rebuild_keeps_the_old_template_until_verified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = _settings(tmp_path, monkeypatch)
    _prepare(tmp_path, monkeypatch)
    plan = plan_module.plan_build(
        settings,
        'windows-11-ltsc2024',
        client_factory=lambda s: ExistingTemplateClient(),
        replace=True,
    )
    assert not plan.failed, [check for check in plan.checks if check.failed]
    assert plan.replace_vmid == 9105
    assert plan.vmid != 9105
