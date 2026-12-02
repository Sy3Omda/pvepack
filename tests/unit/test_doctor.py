from __future__ import annotations

from pathlib import Path

import pytest

from conftest import write_valid_env
from pvepack import doctor as doctor_module
from pvepack.config.loader import load_settings


class FakeClient:
    def version(self) -> dict[str, str]:
        return {'version': '9.2.14'}

    def nodes(self) -> list[dict[str, str]]:
        return [{'node': 'pve'}]

    def node_storages(self, node: str) -> list[dict[str, str]]:
        return [
            {'storage': 'local', 'content': 'iso,vztmpl'},
            {'storage': 'local-lvm', 'content': 'images,rootdir'},
        ]

    def nextid(self) -> int:
        return 9100

    def storage_status(self, node: str, storage: str) -> dict[str, int]:
        return {'avail': 100 * 1024**3}

    def qemu_vms(self, node: str) -> list[dict[str, int]]:
        return [{'vmid': 100}]

    def cluster_resources(self) -> list[dict[str, object]]:
        return [{'vmid': 100, 'type': 'qemu'}]

    def network_interfaces(self, node: str) -> list[dict[str, str]]:
        return [{'iface': 'vmbr0', 'type': 'bridge'}]

    def network_interface(self, node: str, iface: str):
        return None

    def permissions(self) -> dict[str, dict[str, int]]:
        return {'': {privilege: 1 for privilege in doctor_module.REQUIRED_PRIVILEGES}}

    def close(self) -> None:
        pass


def test_offline_doctor_reports_tools(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.chdir(Path.cwd())
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(loaded, offline=True)
    by_name = {check.name: check for check in checks}
    assert {'env file', 'packer', 'catalog', 'state dir'} <= set(by_name)
    for name in ('env file', 'packer', 'catalog', 'state dir'):
        assert by_name[name].status == 'ok'
    # Missing media/assets are requirements, not warnings: the build refuses
    # them, so the preflight must fail too.
    assert by_name['media win10-ltsc2021-eval-en-us'].failed
    assert by_name['cloudbase msi'].failed


def test_doctor_rejects_unpinned_packer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer v1.9.4')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(loaded, offline=True)
    packer = next(check for check in checks if check.name == 'packer')
    assert packer.failed
    assert '1.16.2' in packer.detail


class FallbackCollisionClient(FakeClient):
    def cluster_resources(self) -> list[dict[str, object]]:
        from pvepack.errors import PveApiError

        raise PveApiError('denied', 403, 'cluster/resources')

    def qemu_vms(self, node: str) -> list[dict[str, int]]:
        return [{'vmid': 9100}]


def test_pve_doctor_detects_vmid_collision_on_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: FallbackCollisionClient()
    )
    assert any(check.name == 'vmid ranges' and check.failed for check in checks)


class TemplateInRangeClient(FakeClient):
    def cluster_resources(self) -> list[dict[str, object]]:
        return [
            {'vmid': 100, 'type': 'qemu'},
            {'vmid': 9100, 'type': 'qemu', 'template': 1},
        ]


def test_pve_doctor_accepts_templates_inside_template_range(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: TemplateInRangeClient()
    )
    ranges = next(check for check in checks if check.name == 'vmid ranges')
    assert ranges.status == 'ok'
    assert 'template' in ranges.detail


class FullTemplateRangeClient(FakeClient):
    def cluster_resources(self) -> list[dict[str, object]]:
        return [
            {'vmid': 100, 'type': 'qemu'},
        ] + [
            {'vmid': vmid, 'type': 'qemu', 'template': 1}
            for vmid in range(9100, 9200)
        ]


def test_pve_doctor_rejects_exhausted_template_range(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: FullTemplateRangeClient()
    )
    ranges = next(check for check in checks if check.name == 'vmid ranges')
    assert ranges.failed
    assert 'no free template VMID' in ranges.detail


def test_pve_doctor_with_fake_client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(loaded, offline=False, client_factory=lambda settings: FakeClient())
    assert any(check.name == 'iso storage' and check.status == 'ok' for check in checks)
    assert any(check.name == 'pve node' and check.status == 'ok' for check in checks)


class DeniedClient(FakeClient):
    def version(self) -> dict[str, str]:
        from pvepack.errors import PveApiError

        raise PveApiError('Proxmox authorization failed', 401, '/version')


def test_pve_auth_failure_detail_includes_url_and_hint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: DeniedClient()
    )
    check = next(check for check in checks if check.name == 'pve api')
    assert check.failed
    assert 'https://pve.test:8006/api2/json' in check.detail
    assert 'PVE_TOKEN_ID' in check.detail


def test_missing_packer_points_at_runtime_home(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv('PVEPACK_HOME', str(tmp_path / '.pvepack'))
    tools = tmp_path / '.pvepack' / 'tools'
    tools.mkdir(parents=True)
    (tools / 'packer').write_text('', encoding='utf-8')
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: None)
    checks = doctor_module._check_tools()
    check = next(check for check in checks if check.name == 'packer')
    assert check.failed
    assert '.pvepack/tools' in check.detail


class NoBridgeClient(FakeClient):
    def network_interfaces(self, node: str) -> list[dict[str, str]]:
        return [{'iface': 'nic0', 'type': 'eth'}]


def test_bridge_failure_explains_how_to_create_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: NoBridgeClient()
    )
    check = next(check for check in checks if check.name == 'network bridge')
    assert check.failed
    assert 'not found on node' in check.detail


def test_explicit_template_vmid_free_and_in_range(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    settings = loaded.settings.model_copy(update={'template_vmid': 9150})
    from pvepack.config.loader import LoadedSettings

    checks = doctor_module.run_doctor(
        LoadedSettings(settings=settings, env_file=loaded.env_file, warnings=[]),
        offline=False,
        client_factory=lambda s: FakeClient(),
    )
    check = next(check for check in checks if check.name == 'template vmid')
    assert check.status == 'ok'
    assert '9150' in check.detail


class OccupiedVmidClient(FakeClient):
    def cluster_resources(self) -> list[dict[str, object]]:
        return [{'vmid': 9150, 'type': 'qemu'}]


def test_explicit_template_vmid_occupied_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    settings = loaded.settings.model_copy(update={'template_vmid': 9150})
    from pvepack.config.loader import LoadedSettings

    checks = doctor_module.run_doctor(
        LoadedSettings(settings=settings, env_file=loaded.env_file, warnings=[]),
        offline=False,
        client_factory=lambda s: OccupiedVmidClient(),
    )
    check = next(check for check in checks if check.name == 'template vmid')
    assert check.failed
    assert 'already in use' in check.detail


class PartialListClient(FakeClient):
    """PVE 9.2 can omit bridges from the node list; the per-iface API has them."""

    def network_interfaces(self, node: str) -> list[dict[str, str]]:
        return [{'iface': 'nic0', 'type': 'eth'}]

    def network_interface(self, node: str, iface: str):
        if iface == 'vmbr0':
            return {'iface': 'vmbr0', 'type': 'bridge', 'active': 1}
        return None


def test_bridge_found_via_interface_detail(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(doctor_module, 'find_packer', lambda: '/bin/packer')
    monkeypatch.setattr(doctor_module, 'packer_version', lambda binary=None: 'Packer 1.16.2')
    loaded = load_settings(explicit_path=write_valid_env(tmp_path), environ={})
    checks = doctor_module.run_doctor(
        loaded, offline=False, client_factory=lambda settings: PartialListClient()
    )
    check = next(check for check in checks if check.name == 'network bridge')
    assert check.status == 'ok'
    assert 'per-interface' in check.detail


def test_doctor_asset_check_fails_when_missing(tmp_path, monkeypatch) -> None:
    from conftest import write_valid_env
    from pvepack import doctor as doctor_module
    from pvepack.config.loader import load_settings

    settings = load_settings(explicit_path=write_valid_env(tmp_path), environ={}).settings
    monkeypatch.setattr(doctor_module, 'asset_path', lambda pin: tmp_path / pin.file_name)
    monkeypatch.setattr(doctor_module, '_asset_target', lambda settings, pin: tmp_path / pin.file_name)
    checks = doctor_module._check_assets(settings)
    assert any(check.name == 'cloudbase msi' and check.status == 'fail' for check in checks)


def test_catalog_reference_mismatch_fails(tmp_path, monkeypatch) -> None:
    from pvepack import doctor as doctor_module
    from pvepack.catalog.models import Hardware, Release
    from pvepack.media.models import MediaPin

    releases = [
        Release(
            id='r1',
            display_name='R1',
            family='windows-11',
            edition='R1',
            media=['missing-media'],
            hardware=Hardware(pve_os='win11', memory_mb=4096, disk_gb=64),
        )
    ]
    monkeypatch.setattr(doctor_module, 'load_releases', lambda: releases)
    monkeypatch.setattr(doctor_module, 'load_media', lambda: [])
    checks = doctor_module._check_catalog()
    assert any(check.name == 'catalog references' and check.failed for check in checks)

    pin = MediaPin(
        id='missing-media', release='other-release', file_name='x.iso', url='https://example.test/x.iso'
    )
    monkeypatch.setattr(doctor_module, 'load_media', lambda: [pin])
    checks = doctor_module._check_catalog()
    detail = next(check.detail for check in checks if check.name == 'catalog references')
    assert 'unknown release' in detail
