"""Bridge detection helpers.

Proxmox VE's ``/nodes/{node}/network`` list endpoint can omit configured
bridges (observed on PVE 9.2: the list returned only the physical NIC while
``/nodes/{node}/network/vmbr0`` returned the bridge). Always confirm a missing
bridge through the per-interface endpoint before declaring it absent.
"""

from __future__ import annotations

from pvepack.proxmox.client import ProxmoxClient


def find_bridge(client: ProxmoxClient, node: str, bridge: str) -> tuple[bool, str]:
    """Return (present, source) where source is 'list', 'detail' or 'missing'."""
    bridges = {
        str(item.get('iface'))
        for item in client.network_interfaces(node)
        if isinstance(item, dict) and item.get('type') == 'bridge'
    }
    if bridge in bridges:
        return True, 'list'
    detail = client.network_interface(node, bridge)
    if isinstance(detail, dict) and (
        detail.get('type') == 'bridge' or detail.get('bridge_ports') is not None
    ):
        return True, 'detail'
    return False, 'missing'
