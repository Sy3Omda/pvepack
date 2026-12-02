"""Privileges required for a pvepack build, and a checker for them."""

from __future__ import annotations

from pvepack.proxmox.client import ProxmoxClient

REQUIRED_PRIVILEGES: frozenset[str] = frozenset(
    {
        'VM.Allocate',
        'VM.Audit',
        'VM.Console',
        'VM.Config.CDROM',
        'VM.Config.Cloudinit',
        'VM.Config.CPU',
        'VM.Config.Disk',
        'VM.Config.HWType',
        'VM.Config.Memory',
        'VM.Config.Network',
        'VM.Config.Options',
        'VM.GuestAgent.Audit',
        'VM.PowerMgmt',
        'Datastore.Allocate',
        'Datastore.AllocateSpace',
        'Datastore.AllocateTemplate',
        'Datastore.Audit',
        'SDN.Use',
        'Sys.Audit',
    }
)


def visible_privileges(client: ProxmoxClient) -> set[str]:
    permissions = client.permissions()
    return {
        privilege
        for value in permissions.values()
        if isinstance(value, dict)
        for privilege in value
    }


def missing_privileges(client: ProxmoxClient) -> list[str]:
    return sorted(REQUIRED_PRIVILEGES - visible_privileges(client))


def role_modify_hint() -> str:
    return 'pveum role modify PackerImageBuild --privs "' + ' '.join(sorted(REQUIRED_PRIVILEGES)) + '"'
