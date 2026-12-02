from __future__ import annotations

from pathlib import Path

import pytest

VALID_ENV = '''PVE_URL=https://pve.test:8006/api2/json
PVE_NODE=pve
PVE_AUTH_MODE=token
PVE_TOKEN_ID=pvepack@pve!build
PVE_TOKEN_SECRET=test-token-value
PVE_TLS_VERIFY=true
PVE_POOL=templates
PVE_ISO_STORAGE=local
PVE_VM_STORAGE=local-lvm
PVE_BRIDGE=vmbr0
PVE_VLAN=50
PVE_TEMPLATE_VMID_RANGE=9100-9199
ISO_INBOX={inbox}
MEDIA_DOWNLOAD_RESUME=true
WINRM_PASSWORD=test-winrm-value
PVEPACK_STATE_DIR={state}
'''


def write_valid_env(tmp_path: Path) -> Path:
    inbox = tmp_path / 'iso'
    inbox.mkdir()
    state = tmp_path / 'state'
    path = tmp_path / '.env'
    path.write_text(
        VALID_ENV.format(inbox=inbox, state=state),
        encoding='utf-8',
    )
    path.chmod(0o600)
    return path


@pytest.fixture
def valid_env(tmp_path: Path) -> Path:
    return write_valid_env(tmp_path)
