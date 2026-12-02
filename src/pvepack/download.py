"""Shared HTTP streaming for media ISOs and pinned build assets."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

Progress = Callable[[int, int | None], None]


def stream_to_file(
    chunks: Iterable[bytes],
    handle: Any,
    *,
    start: int = 0,
    progress: Progress | None = None,
) -> int:
    """Write streamed chunks to ``handle`` and return the total byte count.

    ``start`` is the number of bytes already on disk (resume). Callers keep their
    own HTTP validation, file layout and error types; this is only the shared
    write/progress loop.
    """
    written = start
    for chunk in chunks:
        if not chunk:
            continue
        handle.write(chunk)
        written += len(chunk)
        if progress is not None:
            progress(written, None)
    return written
