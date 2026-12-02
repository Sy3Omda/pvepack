"""Build planning: preflight checks, VMID selection and rendered artifacts.

This module performs no Proxmox mutations: every API call is read-only. The
same plan is used by ``--dry-run`` and by the live Packer build.
"""

from __future__ import annotations

import json
import os
import secrets
import string
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from ipaddress import IPv4Address, IPv4Interface, ip_address, ip_interface
from pathlib import Path

from pvepack.assets import asset_path, load_software
from pvepack.build.render import render_tree
from pvepack.catalog.loader import get_release
from pvepack.catalog.models import Release
from pvepack.config.models import Settings
from pvepack.errors import BuildError, PveApiError
from pvepack.media.inbox import media_path
from pvepack.media.loader import get_media
from pvepack.media.models import MediaPin
from pvepack.packer.runner import find_packer
from pvepack.paths import repo_root
from pvepack.proxmox.client import ProxmoxClient
from pvepack.proxmox.network import find_bridge
from pvepack.proxmox.privileges import missing_privileges, role_modify_hint

ClientFactory = Callable[[Settings], ProxmoxClient]


@dataclass
class PlanCheck:
    name: str
    status: str
    detail: str

    @property
    def failed(self) -> bool:
        return self.status == 'fail'


@dataclass
class BuildPlan:
    release: Release
    profile: str
    network_mode: str
    vmid: int
    vm_name: str
    run_id: str
    run_dir: Path
    answer_dir: Path
    template_dir: Path
    media: MediaPin
    iso_file: str
    update_passes: int = 0
    replace_vmid: int | None = None
    values: dict[str, str] = field(default_factory=dict)
    checks: list[PlanCheck] = field(default_factory=list)
    rendered: list[Path] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(check.failed for check in self.checks)


def _check(name: str, status: str, detail: str) -> PlanCheck:
    return PlanCheck(name, status, detail)


def _password(length: int = 24) -> str:
    alphabet = string.ascii_letters + string.digits + '!@#%^*-_=+'
    return ''.join(secrets.choice(alphabet) for _ in range(length))


def _packer_auth(settings: Settings) -> dict[str, str]:
    """Packer credentials for the configured auth mode.

    The proxmox plugin uses token auth whenever ``token`` is non-empty and
    password auth otherwise, so exactly one credential may be emitted.
    """
    if settings.pve_auth_mode == 'password':
        return {
            'proxmox_username': settings.pve_username or '',
            'proxmox_password': settings.secret_value('pve_password') or '',
            'proxmox_token_secret': '',
        }
    return {
        'proxmox_username': settings.pve_token_id or '',
        'proxmox_password': '',
        'proxmox_token_secret': settings.secret_value('pve_token_secret') or '',
    }


def _vm_name(release: Release, profile: str) -> str:
    base = release.short_name or release.id
    return (f'{base}-{profile}' if profile != 'none' else base)[:40]


def _network_values(
    network_mode: str,
    build_ip: str | None,
    build_gateway: str | None,
    build_dns: str | None,
) -> dict[str, str]:
    if network_mode == 'dhcp':
        if any((build_ip, build_gateway, build_dns)):
            raise BuildError('build network values require network_mode=ephemeral-static')
        return {
            'BUILD_NETWORK_MODE': 'dhcp',
            'BUILD_IP': '',
            'BUILD_PREFIX': '',
            'BUILD_GATEWAY': '',
            'BUILD_DNS': '',
        }
    if network_mode != 'ephemeral-static':
        raise BuildError("network_mode must be 'dhcp' or 'ephemeral-static'")
    for name, value in (
        ('build_ip', build_ip),
        ('build_gateway', build_gateway),
        ('build_dns', build_dns),
    ):
        if not value:
            raise BuildError(f'{name} is required for network_mode=ephemeral-static')
    assert build_ip is not None
    assert build_gateway is not None
    assert build_dns is not None
    try:
        interface = ip_interface(build_ip)
        gateway = ip_address(build_gateway)
        dns = ip_address(build_dns)
    except ValueError as error:
        raise BuildError(f'invalid ephemeral-static network value: {error}') from error
    if not isinstance(interface, IPv4Interface) or not isinstance(gateway, IPv4Address) or not isinstance(dns, IPv4Address):
        raise BuildError('ephemeral-static supports IPv4 only')
    if gateway not in interface.network:
        raise BuildError('build_gateway must be in the build_ip subnet')
    return {
        'BUILD_NETWORK_MODE': 'ephemeral-static',
        'BUILD_IP': str(interface.ip),
        'BUILD_PREFIX': str(interface.network.prefixlen),
        'BUILD_GATEWAY': str(gateway),
        'BUILD_DNS': str(dns),
    }


def _occupied_vmids(client: ProxmoxClient, node: str) -> set[int]:
    try:
        resources = client.cluster_resources()
    except PveApiError:
        resources = [
            {**vm, 'type': 'qemu'} for vm in client.qemu_vms(node) if isinstance(vm, dict)
        ]
    return {
        int(vm['vmid'])
        for vm in resources
        if isinstance(vm, dict) and str(vm.get('vmid', '')).isdigit()
    }


def _existing_template(settings: Settings, client: ProxmoxClient, vm_name: str) -> int | None:
    """VMID of a template that already carries this build's name."""
    try:
        resources = client.cluster_resources()
    except PveApiError:
        resources = [
            {**vm, 'type': 'qemu'} for vm in client.qemu_vms(settings.pve_node) if isinstance(vm, dict)
        ]
    for vm in resources:
        if not isinstance(vm, dict):
            continue
        if (
            str(vm.get('vmid', '')).isdigit()
            and int(vm.get('template', 0) or 0) == 1
            and str(vm.get('name') or '') == vm_name
        ):
            return int(vm['vmid'])
    return None


def _resolve_vmid(
    settings: Settings,
    client: ProxmoxClient,
    override: int | None,
    checks: list[PlanCheck],
) -> int:
    occupied = _occupied_vmids(client, settings.pve_node)
    if override is not None:
        chosen = override
        source = '--vmid'
    elif settings.template_vmid is not None:
        chosen = settings.template_vmid
        source = 'PVE_TEMPLATE_VMID'
    else:
        start, end = settings.template_vmid_range
        free = [vmid for vmid in range(start, end + 1) if vmid not in occupied]
        if not free:
            checks.append(_check('vmid', 'fail', f'no free VMID in {start}-{end}'))
            return 0
        chosen = free[0]
        source = 'template range'
    if chosen in occupied:
        checks.append(_check('vmid', 'fail', f'{chosen} ({source}) is already in use'))
    else:
        checks.append(_check('vmid', 'ok', f'{chosen} ({source}) is free'))
    return chosen


def _preflight_checks(
    settings: Settings,
    release: Release,
    media: MediaPin,
    client: ProxmoxClient,
) -> list[PlanCheck]:
    checks: list[PlanCheck] = []

    inbox = media_path(settings, media)
    if not inbox.is_file():
        checks.append(_check('media file', 'fail', f'{inbox} is missing'))
    else:
        checks.append(_check('media file', 'ok', inbox.name))
    if media.evaluation_only:
        checks.append(
            _check(
                'media licence',
                'warn',
                'evaluation media: the Windows installation expires after the evaluation '
                'period; activate or replace it in the clone',
            )
        )

    try:
        nodes = client.nodes()
        names = {item.get('node') for item in nodes if isinstance(item, dict)}
        if settings.pve_node not in names:
            checks.append(_check('pve node', 'fail', f'{settings.pve_node} not found'))
        else:
            checks.append(_check('pve node', 'ok', settings.pve_node))
    except PveApiError as error:
        checks.append(_check('pve node', 'fail', str(error)))
        return checks

    try:
        storages = {
            item.get('storage'): item
            for item in client.node_storages(settings.pve_node)
            if isinstance(item, dict)
        }
        iso = storages.get(settings.pve_iso_storage)
        vm = storages.get(settings.pve_vm_storage)
        if iso is None or 'iso' not in str(iso.get('content', '')).split(','):
            checks.append(_check('iso storage', 'fail', f'{settings.pve_iso_storage} does not serve iso'))
        else:
            checks.append(_check('iso storage', 'ok', str(settings.pve_iso_storage)))
        if vm is None:
            checks.append(_check('vm storage', 'fail', f'{settings.pve_vm_storage} not found'))
        elif 'images' not in str(vm.get('content', '')).split(','):
            checks.append(_check('vm storage', 'fail', f'{settings.pve_vm_storage} does not serve images'))
        else:
            checks.append(_check('vm storage', 'ok', str(settings.pve_vm_storage)))
    except PveApiError as error:
        checks.append(_check('storage', 'fail', str(error)))

    try:
        bridge_present, bridge_source = find_bridge(client, settings.pve_node, settings.pve_bridge)
        if bridge_present:
            note = '' if bridge_source == 'list' else ' (verified via per-interface API)'
            checks.append(_check('network bridge', 'ok', f'{settings.pve_bridge}{note}'))
        else:
            checks.append(
                _check(
                    'network bridge',
                    'fail',
                    f'{settings.pve_bridge} not found on node {settings.pve_node}; create it on the PVE node',
                )
            )
    except PveApiError as error:
        checks.append(_check('network bridge', 'fail', str(error)))

    try:
        content = client.storage_content(settings.pve_node, settings.pve_iso_storage, 'iso')
        present = {str(item.get('volid', '')).rsplit('/', 1)[-1] for item in content if isinstance(item, dict)}
    except PveApiError as error:
        checks.append(_check('pve iso', 'warn', f'cannot list ISO storage: {error}'))
    else:
        if media.file_name in present:
            checks.append(_check('pve iso', 'ok', f'{settings.pve_iso_storage}:iso/{media.file_name}'))
        else:
            checks.append(
                _check(
                    'pve iso',
                    'fail',
                    f'{media.file_name} is not in {settings.pve_iso_storage}:iso; '
                    f'place it in ISO_INBOX ({settings.iso_inbox}), the PVE ISO store',
                )
            )
        if release.is_linux:
            checks.append(_check('virtio iso', 'ok', 'linux: not required'))
        else:
            try:
                virtio = load_software('virtio-win')
                virtio_name = virtio.file_name
                if virtio_name in present:
                    checks.append(_check('virtio iso', 'ok', f'{settings.pve_iso_storage}:iso/{virtio_name}'))
                else:
                    checks.append(
                        _check(
                            'virtio iso',
                            'fail',
                            f'{virtio_name} is not in {settings.pve_iso_storage}:iso; '
                            'place it in ISO_INBOX (the PVE ISO store) or run `pvepack media download --asset virtio-win`',
                        )
                    )
            except BuildError as error:
                checks.append(_check('virtio iso', 'fail', str(error)))

    if release.is_linux:
        checks.append(_check('cloudbase msi', 'ok', 'linux: not required'))
    elif not release.is_installation_only:
        try:
            cloudbase = load_software('cloudbase-init')
            asset = asset_path(cloudbase)
            if not asset.is_file():
                checks.append(
                    _check('cloudbase msi', 'fail', f'{asset} is missing; run `pvepack media download --asset cloudbase-init`')
                )
            else:
                checks.append(_check('cloudbase msi', 'ok', asset.name))
        except BuildError as error:
            checks.append(_check('cloudbase msi', 'fail', str(error)))
    else:
        checks.append(_check('cloudbase msi', 'ok', 'installation-only: not required'))

    try:
        missing = missing_privileges(client)
        if missing:
            checks.append(
                _check(
                    'token privileges',
                    'fail',
                    f'missing: {", ".join(missing)}; run on the PVE node: {role_modify_hint()}',
                )
            )
        else:
            checks.append(_check('token privileges', 'ok', 'all required privileges visible'))
    except PveApiError as error:
        checks.append(_check('token privileges', 'warn', f'cannot read /access/permissions: {error}'))

    try:
        leftovers = [
            str(item.get('volid'))
            for item in client.storage_content(settings.pve_node, settings.pve_iso_storage, 'iso')
            if isinstance(item, dict) and 'packer' in str(item.get('volid', '')).rsplit('/', 1)[-1]
        ]
        if leftovers:
            checks.append(
                _check(
                    'stale answer CDs',
                    'warn',
                    f'leftover generated ISO(s) from an earlier run: {", ".join(leftovers)}; delete them',
                )
            )
    except PveApiError:
        pass

    if find_packer() is None:
        checks.append(_check('packer', 'fail', 'packer not on PATH'))
    else:
        checks.append(_check('packer', 'ok', 'on PATH'))

    if release.mode not in {'customized', 'installation_only'}:
        checks.append(_check('release', 'fail', f'unknown build mode {release.mode!r}'))
    else:
        checks.append(_check('release', 'ok', f'{release.id} ({release.mode})'))
    return checks


def plan_build(
    settings: Settings,
    release_id: str,
    profile: str = 'standard',
    vmid_override: int | None = None,
    network_mode: str = 'dhcp',
    build_ip: str | None = None,
    build_gateway: str | None = None,
    build_dns: str | None = None,
    *,
    client_factory: ClientFactory | None = None,
    render: bool = True,
    update_passes: int = 0,
    redact_secrets: bool = False,
    replace: bool = False,
) -> BuildPlan:
    release = get_release(release_id)
    template_dir = repo_root() / 'packer' / 'os' / release.id
    if not template_dir.is_dir():
        raise BuildError(f'overlay not implemented for {release.id}: missing {template_dir}')
    if release.is_installation_only or not release.profiles:
        profile = 'none'
    else:
        profile = profile.lower()
        if profile not in release.profiles:
            allowed = ', '.join(release.profiles) or 'none'
            raise BuildError(
                f'profile {profile!r} is not supported for {release.id}; choose: {allowed}'
            )
    if len(release.media) != 1:
        raise BuildError(
            f'release {release.id} must pin exactly one Media (found {len(release.media)})'
        )
    media = get_media(release.media[0])
    if release.is_linux and network_mode != 'dhcp':
        raise BuildError(
            f'{release.id} builds with DHCP only; --network-mode ephemeral-static is '
            'supported for the Windows packs'
        )
    network_values = _network_values(network_mode, build_ip, build_gateway, build_dns)
    vm_name = _vm_name(release, profile)
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    checks: list[PlanCheck] = []
    replace_vmid: int | None = None
    try:
        checks.extend(_preflight_checks(settings, release, media, client))
        # Rebuilding must not silently create a second template with the same
        # name: the old one is only destroyed once the new one is verified.
        existing = _existing_template(settings, client, vm_name)
        if existing is not None and replace:
            replace_vmid = existing
            checks.append(
                _check('existing template', 'ok', f'VM {existing} will be replaced after the new one is verified')
            )
        elif existing is not None:
            checks.append(
                _check(
                    'existing template',
                    'fail',
                    f'{vm_name} already exists as VM {existing}; rerun with --replace to rebuild it',
                )
            )
        else:
            checks.append(_check('existing template', 'ok', 'none'))
        selected = _resolve_vmid(settings, client, vmid_override, checks)
    finally:
        client.close()

    stamp = datetime.now(UTC)
    run_id = f'{stamp.strftime("%Y%m%d-%H%M%S")}-{secrets.token_hex(3)}'
    run_dir = settings.state_dir.expanduser() / 'builds' / run_id
    answer_dir = run_dir / 'answer'
    build_password = settings.secret_value('winrm_password') or _password()
    suffix = secrets.token_hex(3).upper()
    values = {
        'ADMIN_PASSWORD': build_password,
        'WINRM_PASSWORD': build_password,
        'BUILD_PASSWORD': build_password,
        'COMPUTER_NAME': f'PVEPACK-{suffix}'[:15],
        'BUILD_USER': f'pvbuild-{secrets.token_hex(2)}',
        'TIMEZONE': 'UTC',
        'IMAGE_INDEX': str(release.hardware.image_index),
        **network_values,
    }
    plan = BuildPlan(
        release=release,
        profile=profile,
        network_mode=network_mode,
        vmid=selected,
        vm_name=vm_name,
        replace_vmid=replace_vmid,
        run_id=run_id,
        run_dir=run_dir,
        answer_dir=answer_dir,
        template_dir=template_dir,
        media=media,
        iso_file=f'{settings.pve_iso_storage}:iso/{media.file_name}',
        update_passes=update_passes,
        values=values,
        checks=checks,
    )
    if redact_secrets:
        # A dry run still renders (that is what it validates) but must not leave
        # working credentials in the run directory.
        for key in ('ADMIN_PASSWORD', 'WINRM_PASSWORD', 'BUILD_PASSWORD'):
            plan.values[key] = 'pvepack-dry-run'
    if render:
        plan.rendered = render_tree(template_dir, answer_dir, plan.values)
        plan.checks.append(
            _check('answer templates', 'ok', f'{len(plan.rendered)} file(s) rendered')
        )
    return plan


def write_plan(plan: BuildPlan) -> Path:
    """Persist a secret-free summary of the plan inside the run directory."""
    plan.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(plan.run_dir, 0o700)
    payload = {
        'run_id': plan.run_id,
        'release': plan.release.id,
        'mode': plan.release.mode,
        'profile': plan.profile,
        'network_mode': plan.network_mode,
        'vmid': plan.vmid,
        'vm_name': plan.vm_name,
        'iso_file': plan.iso_file,
        'media_id': plan.media.id,
        'checks': [
            {'name': check.name, 'status': check.status, 'detail': check.detail}
            for check in plan.checks
        ],
        'rendered': [str(path.relative_to(plan.run_dir)) for path in plan.rendered],
        'placeholders': sorted(plan.values),
    }
    path = plan.run_dir / 'plan.json'
    path.write_text(json.dumps(payload, indent=2) + '\n', encoding='utf-8')
    os.chmod(path, 0o600)
    return path


def _hcl(value: object) -> str:
    if isinstance(value, bool):
        return 'true' if value else 'false'
    if isinstance(value, int):
        return str(value)
    if isinstance(value, (list, tuple)):
        inner = ', '.join(_hcl(item) for item in value)
        return f'[{inner}]'
    text = str(value).replace('\\', '\\\\').replace('"', '\\"')
    return f'"{text}"'


def _answer_cd_files(plan: BuildPlan) -> list[str]:
    """Answer-CD files for the run: overlay handoff scripts plus cloudbase (customized only)."""
    answer_dir = plan.answer_dir.resolve()
    names = [
        'Autounattend.xml',
        'bootstrap-specialize.cmd',
        'bootstrap-system.ps1',
        'bootstrap-firstlogon.ps1',
        'sysprep-unattend.xml',
    ]
    if not plan.release.is_installation_only:
        names += ['cloudbase-init.conf', 'cloudbase-init-unattend.conf']
    files = [str(answer_dir / name) for name in names]
    if not plan.release.is_installation_only:
        cloudbase = load_software('cloudbase-init')
        files.append(str(asset_path(cloudbase)))
    return files


def write_var_file(plan: BuildPlan, settings: Settings) -> Path:
    """Write the Packer var-file for this run (0600: contains the build password)."""
    if plan.release.is_linux:
        return _write_linux_var_file(plan, settings)
    virtio = load_software('virtio-win')
    iso_checksum = 'none'
    hardware = plan.release.hardware
    values: dict[str, object] = {
        'proxmox_url': settings.pve_url,
        'insecure_skip_tls_verify': not settings.pve_tls_verify,
        **_packer_auth(settings),
        'proxmox_node': settings.pve_node,
        'proxmox_pool': settings.pve_pool or '',
        'iso_storage': settings.pve_iso_storage,
        'vm_storage': settings.pve_vm_storage,
        'vm_id': plan.vmid,
        'vm_name': plan.vm_name,
        'os_type': hardware.pve_os,
        'iso_file': plan.iso_file,
        'iso_checksum': iso_checksum,
        'winrm_username': plan.values['BUILD_USER'],
        'winrm_password': plan.values['WINRM_PASSWORD'],
        'cpu_type': hardware.cpu_type,
        'cores': hardware.cores,
        'memory_mb': hardware.memory_mb,
        'disk_gb': hardware.disk_gb,
        'update_passes': plan.update_passes,
        'machine': hardware.machine,
        'bios': hardware.firmware.bios,
        'efi': hardware.firmware.efi,
        'secure_boot': hardware.firmware.secure_boot,
        'tpm_enabled': hardware.tpm.enabled,
        'tpm_version': hardware.tpm.version,
        'os_dir': f'os/{plan.release.id}',
        'build_mode': plan.release.mode,
        'answer_files': _answer_cd_files(plan),
        'bridge': settings.pve_bridge,
        'vlan_tag': str(settings.pve_vlan) if settings.pve_vlan is not None else '',
        'virtio_iso_file': f'{settings.pve_iso_storage}:iso/{virtio.file_name}',
        'virtio_iso_checksum': 'none',
        'skip_convert_to_template': True,
        'cloud_init': not plan.release.is_installation_only,
        'profile': plan.profile,
        'winrm_host': plan.values['BUILD_IP'],
        'build_network_mode': plan.network_mode,
    }
    return _write_var(plan, values)


def _write_var(plan: BuildPlan, values: dict[str, object]) -> Path:
    plan.run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = plan.run_dir / 'build.pkrvars.hcl'
    lines = ['# Generated by pvepack build. Contains the build password; keep 0600.']
    lines.extend(f'{name} = {_hcl(value)}' for name, value in values.items())
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    os.chmod(path, 0o600)
    return path


def _write_linux_var_file(plan: BuildPlan, settings: Settings) -> Path:
    """Var-file for the SSH-based Linux packer directory."""
    iso_checksum = 'none'
    hardware = plan.release.hardware
    values: dict[str, object] = {
        'proxmox_url': settings.pve_url,
        'insecure_skip_tls_verify': not settings.pve_tls_verify,
        **_packer_auth(settings),
        'proxmox_node': settings.pve_node,
        'proxmox_pool': settings.pve_pool or '',
        'iso_storage': settings.pve_iso_storage,
        'vm_storage': settings.pve_vm_storage,
        'vm_id': plan.vmid,
        'vm_name': plan.vm_name,
        'os_type': hardware.pve_os,
        'iso_file': plan.iso_file,
        'iso_checksum': iso_checksum,
        'ssh_username': plan.values['BUILD_USER'],
        'ssh_password': plan.values['BUILD_PASSWORD'],
        'cpu_type': hardware.cpu_type,
        'cores': hardware.cores,
        'memory_mb': hardware.memory_mb,
        'disk_gb': hardware.disk_gb,
        'machine': hardware.machine,
        'bios': hardware.firmware.bios,
        'efi': hardware.firmware.efi,
        'secure_boot': hardware.firmware.secure_boot,
        'bridge': settings.pve_bridge,
        'http_interface': settings.pve_bridge,
        'vlan_tag': str(settings.pve_vlan) if settings.pve_vlan is not None else '',
        'answer_dir': str(plan.answer_dir.resolve()),
        'skip_convert_to_template': True,
    }
    return _write_var(plan, values)
