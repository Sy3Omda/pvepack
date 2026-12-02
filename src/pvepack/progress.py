"""Progress reporting for long-running downloads.

``pvepack media download`` and any future download command should reuse
:class:`DownloadProgress` so operators always see transferred bytes, percentage,
speed and ETA without waiting for the 10% milestones.

Progress goes to ``sys.stderr`` so it never corrupts machine-readable output on
stdout. On a TTY a single line is rewritten in place; in logs/pipes it emits a
line at most every 10%.
"""

from __future__ import annotations

import math
import sys
import time
from dataclasses import dataclass, field
from typing import TextIO

_UNITS = ('B', 'KiB', 'MiB', 'GiB', 'TiB')


def format_size(value: float) -> str:
    size = float(value)
    for unit in _UNITS:
        if size < 1024 or unit == _UNITS[-1]:
            return f'{int(size)} B' if unit == 'B' else f'{size:.1f} {unit}'
        size /= 1024
    return f'{size:.1f} TiB'


def format_duration(seconds: float) -> str:
    if seconds < 0 or not math.isfinite(seconds):  # missing/invalid estimate
        return '--:--'
    total = int(seconds)
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f'{hours}:{minutes:02d}:{secs:02d}'
    return f'{minutes:02d}:{secs:02d}'


def human_rate(bytes_per_second: float) -> str:
    return f'{format_size(bytes_per_second)}/s'


@dataclass
class DownloadProgress:
    """Callable progress sink compatible with ``download_media(progress=...)``."""

    label: str = 'download'
    enabled: bool = True
    stream: TextIO | None = field(default=None)
    min_interval: float = 0.5
    _start: float = field(default=0.0, init=False)
    _last_time: float = field(default=0.0, init=False)
    _last_bytes: int = field(default=0, init=False)
    _last_pct: int = field(default=-1, init=False)
    _tty: bool = field(default=False, init=False)
    _line_len: int = field(default=0, init=False)

    def __post_init__(self) -> None:
        if self.stream is None:
            self.stream = sys.stderr
        self._tty = bool(getattr(self.stream, 'isatty', lambda: False)())

    def _initialise(self, written: int) -> None:
        now = time.monotonic()
        self._start = now
        self._last_time = now
        self._last_bytes = written

    def __call__(self, written: int, total: int | None) -> None:
        if not self.enabled:
            return
        if not self._start:
            self._initialise(written)
        now = time.monotonic()
        elapsed = now - self._start
        delta_time = now - self._last_time
        delta_bytes = max(0, written - self._last_bytes)
        speed = delta_bytes / delta_time if delta_time > 0.001 else 0.0
        average = written / elapsed if elapsed > 0.001 else 0.0
        rate = speed or average

        if total:
            pct = int(written * 100 / total)
            if (
                not self._tty
                and self._last_pct >= 0
                and pct != 100
                and pct < self._last_pct + 10
                and now - self._last_time < 10
            ):
                return
            if pct != 100 and self._last_pct >= 0 and now - self._last_time < self.min_interval:
                return
            remaining = max(0, total - written)
            eta = remaining / rate if rate > 0 else float('nan')
            shown = written * 100 / total
            line = (
                f'{self.label}: {shown:5.1f}%  {format_size(written)} / {format_size(total)}'
                f'  {human_rate(rate)}  ETA {format_duration(eta)}'
            )
            self._last_pct = pct
        else:
            if now - self._last_time < self.min_interval:
                return
            line = f'{self.label}: {format_size(written)}  {human_rate(rate)}'

        self._last_time = now
        self._last_bytes = written
        self._write(line)

    def _write(self, line: str) -> None:
        stream = self.stream
        if stream is None:
            return
        if not self._tty:
            stream.write(line + '\n')
            stream.flush()
            return
        padding = max(0, self._line_len - len(line))
        stream.write('\r' + line + ' ' * padding)
        stream.flush()
        self._line_len = len(line)

    def finish(self) -> None:
        if self.enabled and self._tty and self.stream is not None:
            self.stream.write('\n')
            self.stream.flush()
            self._line_len = 0
