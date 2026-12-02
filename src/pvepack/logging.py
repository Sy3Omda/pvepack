"""Logging with secret redaction. Never log field values from Settings."""

from __future__ import annotations

import logging
import re

_SECRET_PATTERNS = [
    re.compile(r'(?i)(token[_-]?secret|password|secret)\s*[=:]\s*[^\s,;]+'),
    re.compile(r'(?i)(PVEAPIToken=)[^\s,;]+'),
]


def redact_text(value: str) -> str:
    for pattern in _SECRET_PATTERNS:
        value = pattern.sub(lambda m: m.group(1) + '***' if m.groups() else '***', value)
    return value


class RedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        record.msg = redact_text(message)
        record.args = ()
        return True


def setup_logging(verbosity: int = 0) -> None:
    """Configure root logging: 0 = warnings only, 1 = info, 2+ = debug."""
    if verbosity >= 2:
        level = logging.DEBUG
    elif verbosity == 1:
        level = logging.INFO
    else:
        level = logging.WARNING
    handler = logging.StreamHandler()
    handler.addFilter(RedactionFilter())
    handler.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s', '%H:%M:%S'))
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

