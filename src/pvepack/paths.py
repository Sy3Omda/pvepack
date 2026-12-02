"""Repository data roots.

pvepack reads ``catalog/``, ``packer/`` and its runtime assets relative to the
checkout, never the caller's working directory, so it behaves the same from a
cron job, an SSH one-liner or the interactive console.

The launcher exports ``PVEPACK_ROOT`` and ``PVEPACK_HOME``; both fall back to
the current directory so running from inside the checkout keeps working.
"""

from __future__ import annotations

import os
from pathlib import Path

ROOT_ENV = 'PVEPACK_ROOT'
HOME_ENV = 'PVEPACK_HOME'


def repo_root() -> Path:
    configured = os.environ.get(ROOT_ENV)
    if configured:
        return Path(configured).expanduser()
    return Path.cwd()


def runtime_home() -> Path:
    configured = os.environ.get(HOME_ENV)
    if configured:
        return Path(configured).expanduser()
    return repo_root() / '.pvepack'
