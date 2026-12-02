from __future__ import annotations

import io

from pvepack.download import stream_to_file


def test_stream_to_file_writes_all_chunks_skipping_empty() -> None:
    buffer = io.BytesIO()
    written = stream_to_file([b'abc', b'', b'def'], buffer)
    assert written == 6
    assert buffer.getvalue() == b'abcdef'


def test_stream_to_file_resume_start() -> None:
    buffer = io.BytesIO(b'abc')
    buffer.seek(0, io.SEEK_END)
    written = stream_to_file([b'def'], buffer, start=3)
    assert written == 6
    assert buffer.getvalue() == b'abcdef'


def test_stream_to_file_reports_progress() -> None:
    seen: list[int] = []
    stream_to_file(
        [b'ab', b'cd'],
        io.BytesIO(),
        progress=lambda written, total: seen.append(written),
    )
    assert seen == [2, 4]
