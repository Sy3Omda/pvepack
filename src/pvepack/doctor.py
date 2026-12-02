"""Read-only environment diagnostics used by pvepack doctor."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from pvepack.assets import SoftwarePin, asset_path, load_software, verify_asset
from pvepack.catalog.loader import implemented_release_ids, load_releases
from pvepack.config.loader import LoadedSettings
from pvepack.config.models import Settings
from pvepack.errors import PveApiError, PvepackError
from pvepack.media.inbox import find_complete, part_path
from pvepack.media.loader import load_media
from pvepack.packer.runner import PACKER_VERSION, find_packer, packer_version, parse_packer_version
from pvepack.paths import runtime_home
from pvepack.proxmox.client import ProxmoxClient
from pvepack.proxmox.network import find_bridge
from pvepack.proxmox.privileges import REQUIRED_PRIVILEGES, role_modify_hint


@dataclass
class Check:
    name: str
    status: str
    detail: str

    @property
    def failed(self) -> bool:
        return self.status == 'fail'


ClientFactory = Callable[[Settings], ProxmoxClient]


def _ok(name: str, detail: str) -> Check:
    return Check(name, 'ok', detail)


def _warn(name: str, detail: str) -> Check:
    return Check(name, 'warn', detail)


def _fail(name: str, detail: str) -> Check:
    return Check(name, 'fail', detail)


def _check_env_file(loaded: LoadedSettings) -> list[Check]:
    checks: list[Check] = []
    path = loaded.env_file
    if path is None or not path.exists():
        checks.append(_fail('env file', 'no .env found; run pvepack setup'))
        return checks
    mode = os.stat(path).st_mode & 0o777
    checks.append(_ok('env file', f'{path} (mode {oct(mode)})'))
    if loaded.warnings:
        checks.append(_warn('env warnings', '; '.join(loaded.warnings)))
    return checks


def _check_tools() -> list[Check]:
    checks: list[Check] = []
    packer = find_packer()
    if packer is None:
        local = runtime_home() / 'tools' / 'packer'
        if local.is_file():
            checks.append(
                _fail(
                    'packer',
                    f'packer not on PATH; found {local} — export PATH="{local.parent}:$PATH"',
                )
            )
        else:
            checks.append(
                _fail('packer', 'packer not found on PATH; run ./pvepack to install the pinned Packer')
            )
    else:
        version = packer_version(packer)
        parsed = parse_packer_version(version)
        if parsed is None:
            checks.append(_fail('packer', f'cannot determine Packer version: {version or "no output"}'))
        elif parsed != PACKER_VERSION:
            checks.append(
                _fail(
                    'packer',
                    f'Packer {parsed} found; this project pins {PACKER_VERSION}. '
                    'Run ./scripts/pvepack to install the pinned local Packer.',
                )
            )
        else:
            checks.append(_ok('packer', f'Packer v{parsed} (pinned)'))
    if shutil.which('xorriso') or shutil.which('mkisofs'):
        checks.append(_ok('iso builder', 'xorriso/mkisofs available'))
    else:
        checks.append(
            _fail('iso builder', 'xorriso/mkisofs missing; install it (apt install xorriso)')
        )
    return checks


def _check_paths(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    if settings.iso_inbox.is_dir():
        checks.append(_ok('iso inbox', str(settings.iso_inbox)))
    else:
        checks.append(_fail('iso inbox', f'missing directory: {settings.iso_inbox}'))
    path = settings.state_dir
    if path.exists() and not path.is_dir():
        checks.append(_fail('state dir', f'not a directory: {path}'))
    else:
        checks.append(_ok('state dir', str(path)))
    return checks


def _check_catalog() -> list[Check]:
    try:
        releases = load_releases()
        pins = load_media()
    except Exception as error:  # noqa: BLE001 - report as a failed check
        return [_fail('catalog', str(error))]
    names = ', '.join(release.id for release in releases)
    by_id = {pin.id: pin for pin in pins}
    problems: list[str] = []
    for release in releases:
        if len(release.media) != 1:
            problems.append(f'{release.id} pins {len(release.media)} media (expected 1)')
            continue
        media_id = release.media[0]
        pin = by_id.get(media_id)
        if pin is None:
            problems.append(f'{release.id} references unknown media {media_id!r}')
        elif pin.release != release.id:
            problems.append(f'media {media_id!r} points at release {pin.release!r}, not {release.id!r}')
    known = {release.id for release in releases}
    for pin in pins:
        if pin.release not in known:
            problems.append(f'media {pin.id!r} references unknown release {pin.release!r}')
    if problems:
        return [_fail('catalog', names), _fail('catalog references', '; '.join(problems))]
    return [_ok('catalog', names), _ok('catalog references', 'release/media references resolve')]


def _check_media(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    try:
        pins = load_media()
    except Exception as error:  # noqa: BLE001
        return [_warn('media catalog', str(error))]
    # Only nag about media for releases that actually have a pack overlay. The
    # catalog media for releases without a pack overlay is skipped.
    implemented = implemented_release_ids()
    for pin in pins:
        if implemented is not None and pin.release not in implemented:
            continue
        complete = find_complete(settings, pin)
        partial = part_path(settings, pin)
        if complete is not None:
            checks.append(_ok(f'media {pin.id}', f'{pin.file_name} present'))
        elif partial.exists():
            checks.append(
                _warn(f'media {pin.id}', f'partial download present ({partial.stat().st_size} bytes)')
            )
        else:
            checks.append(_fail(f'media {pin.id}', 'not present in ISO inbox; run `pvepack media download`'))
    return checks


def _asset_target(settings: Settings, pin: SoftwarePin) -> Path:
    if pin.file_name.lower().endswith('.iso'):
        return settings.iso_inbox.expanduser() / pin.file_name
    return asset_path(pin)


def _check_assets(settings: Settings) -> list[Check]:
    """Both build assets are required locally: the virtio-win ISO in the PVE ISO
    store (ISO_INBOX) and the Cloudbase MSI in the runtime assets directory."""
    checks: list[Check] = []
    for component, label in (('cloudbase-init', 'cloudbase msi'), ('virtio-win', 'virtio asset')):
        try:
            pin = load_software(component)
        except PvepackError as error:
            checks.append(_fail(label, str(error)))
            continue
        target = _asset_target(settings, pin)
        if not target.is_file():
            checks.append(
                _fail(
                    label,
                    f'{target} missing; run `pvepack media download --asset {component}`',
                )
            )
            continue
        try:
            verify_asset(pin, target)
        except PvepackError as error:
            checks.append(_fail(label, str(error)))
        else:
            checks.append(_ok(label, f'{target.name} (present)'))
    return checks


def _pve_failure_detail(settings: Settings, error: PveApiError) -> str:
    detail = f'{settings.pve_url}: {error}'
    if error.status_code in (401, 403):
        if settings.pve_auth_mode == 'token':
            detail += ' (check PVE_TOKEN_ID/PVE_TOKEN_SECRET and the token ACL)'
        else:
            detail += ' (check PVE_USERNAME/PVE_PASSWORD)'
    return detail


def _check_pve(settings: Settings, client_factory: ClientFactory | None) -> list[Check]:
    checks: list[Check] = []
    client = client_factory(settings) if client_factory else ProxmoxClient(settings)
    try:
        version = client.version()
        checks.append(_ok('pve api', str(version.get('version', 'reachable'))))
        nodes = client.nodes()
        node_names = {item.get('node') for item in nodes if isinstance(item, dict)}
        if settings.pve_node not in node_names:
            available = sorted(str(name) for name in node_names if name is not None)
            checks.append(_fail('pve node', f'{settings.pve_node!r} not in {available}'))
        else:
            checks.append(_ok('pve node', settings.pve_node))
        storages = client.node_storages(settings.pve_node)
        by_id = {item.get('storage'): item for item in storages if isinstance(item, dict)}
        iso = by_id.get(settings.pve_iso_storage)
        if iso is None:
            checks.append(_fail('iso storage', f'{settings.pve_iso_storage} not found'))
        elif 'iso' not in str(iso.get('content', '')).split(','):
            checks.append(_fail('iso storage', f'{settings.pve_iso_storage} does not serve iso content'))
        else:
            checks.append(_ok('iso storage', str(settings.pve_iso_storage)))
        vm_storage = by_id.get(settings.pve_vm_storage)
        if vm_storage is None:
            checks.append(_fail('vm storage', f'{settings.pve_vm_storage} not returned by the node'))
        elif 'images' not in str(vm_storage.get('content', '')).split(','):
            checks.append(_fail('vm storage', f'{settings.pve_vm_storage} does not serve images content'))
        else:
            checks.append(_ok('vm storage', str(settings.pve_vm_storage)))
        try:
            checks.append(_ok('next vmid', str(client.nextid())))
        except PveApiError as error:
            checks.append(_warn('next vmid', str(error)))

        for storage_name, label, minimum_gb in (
            (settings.pve_iso_storage, 'iso free space', 10),
            (settings.pve_vm_storage, 'vm free space', 20),
        ):
            try:
                status = client.storage_status(settings.pve_node, storage_name)
                avail = status.get('avail')
                if isinstance(avail, (int, float)):
                    free_gb = float(avail) / (1024**3)
                    check = _ok if free_gb >= minimum_gb else _fail
                    checks.append(check(label, f'{free_gb:.1f} GiB free; need >= {minimum_gb}'))
                else:
                    checks.append(_warn(label, 'storage status did not report avail'))
            except PveApiError as error:
                checks.append(_warn(label, str(error)))

        try:
            cluster_wide = True
            try:
                resources = client.cluster_resources()
            except PveApiError:
                cluster_wide = False
                resources = [
                    {**vm, 'type': 'qemu'}
                    for vm in client.qemu_vms(settings.pve_node)
                    if isinstance(vm, dict)
                ]
            occupied = {
                int(vm['vmid'])
                for vm in resources
                if isinstance(vm, dict)
                and vm.get('type') == 'qemu'
                and str(vm.get('vmid', '')).isdigit()
            }
            # Templates created by pvepack are supposed to live in the template
            # range, so only foreign guests there are a contract violation. The
            # check must still fail when the range is exhausted: the next build
            # would have no VMID left to allocate.
            templates = {
                int(vm['vmid'])
                for vm in resources
                if isinstance(vm, dict)
                and vm.get('type') == 'qemu'
                and str(vm.get('vmid', '')).isdigit()
                and int(vm.get('template', 0) or 0) == 1
            }
            template_start, template_end = settings.template_vmid_range
            foreign = sorted(
                vmid
                for vmid in occupied - templates
                if template_start <= vmid <= template_end
            )
            template_free = [
                vmid for vmid in range(template_start, template_end + 1) if vmid not in occupied
            ]
            if settings.template_vmid is not None:
                if settings.template_vmid in occupied:
                    checks.append(
                        _fail(
                            'template vmid',
                            f'{settings.template_vmid} is already in use',
                        )
                    )
                elif not cluster_wide:
                    checks.append(
                        _warn(
                            'template vmid',
                            f'{settings.template_vmid} looks free locally; cluster-wide inventory unavailable',
                        )
                    )
                elif not (template_start <= settings.template_vmid <= template_end):
                    checks.append(
                        _warn(
                            'template vmid',
                            f'{settings.template_vmid} is free but outside '
                            f'{template_start}-{template_end}',
                        )
                    )
                else:
                    checks.append(_ok('template vmid', f'{settings.template_vmid} is free'))
            names: dict[str, list[int]] = {}
            for vm in resources:
                if not isinstance(vm, dict):
                    continue
                vmid_text = str(vm.get('vmid', ''))
                if not vmid_text.isdigit() or int(vm.get('template', 0) or 0) != 1:
                    continue
                label = str(vm.get('name') or '')
                if label:
                    names.setdefault(label, []).append(int(vm['vmid']))
            duplicates = {label: ids for label, ids in names.items() if len(ids) > 1}
            if duplicates:
                detail = '; '.join(f'{label}: {ids}' for label, ids in sorted(duplicates.items()))
                checks.append(
                    _warn('template names', f'duplicate template names ({detail}); rebuild with --replace')
                )
            problems = []
            if foreign:
                problems.append(f'foreign guests in reserved ranges: {foreign}')
            if not template_free:
                problems.append(f'no free template VMID in {template_start}-{template_end}')
            if problems:
                checks.append(_fail('vmid ranges', '; '.join(problems)))
            elif cluster_wide:
                checks.append(
                    _ok(
                        'vmid ranges',
                        f'{len(template_free)} template VMIDs free',
                    )
                )
            else:
                checks.append(
                    _warn(
                        'vmid ranges',
                        'local node only; cluster-wide inventory unavailable, cannot certify free',
                    )
                )
        except PveApiError as error:
            checks.append(_warn('vmid ranges', str(error)))

        try:
            present, source = find_bridge(client, settings.pve_node, settings.pve_bridge)
            if present:
                note = '' if source == 'list' else ' (confirmed via per-interface API; node list omitted it)'
                checks.append(_ok('network bridge', f'{settings.pve_bridge}{note}'))
            else:
                checks.append(
                    _fail(
                        'network bridge',
                        f'{settings.pve_bridge} not found on node {settings.pve_node}. '
                        'Create a Linux bridge on the PVE node and set PVE_BRIDGE; '
                        'pvepack never changes host networking.',
                    )
                )
        except PveApiError as error:
            checks.append(_warn('network bridge', str(error)))

        try:
            permissions = client.permissions()
            flattened = {
                privilege
                for value in permissions.values()
                if isinstance(value, dict)
                for privilege in value
            }
            missing = sorted(REQUIRED_PRIVILEGES - flattened)
            checks.append(
                _ok('token permissions', 'all required privileges visible')
                if not missing
                else _fail(
                    'token permissions',
                    f'not visible: {missing}. Ensure the token was created with '
                    '`pveum user token add pvepack@pve build --privsep 0` and the '
                    f'role covers them: {role_modify_hint()}',
                )
            )
        except PveApiError as error:
            checks.append(_fail('token permissions', str(error)))
    except PveApiError as error:
        checks.append(_fail('pve api', _pve_failure_detail(settings, error)))
    finally:
        client.close()
    return checks


def run_doctor(
    loaded: LoadedSettings,
    offline: bool = False,
    client_factory: ClientFactory | None = None,
) -> list[Check]:
    checks = _check_env_file(loaded)
    checks.extend(_check_tools())
    checks.extend(_check_paths(loaded.settings))
    checks.extend(_check_catalog())
    checks.extend(_check_media(loaded.settings))
    checks.extend(_check_assets(loaded.settings))
    if not offline:
        checks.extend(_check_pve(loaded.settings, client_factory))
    return checks
