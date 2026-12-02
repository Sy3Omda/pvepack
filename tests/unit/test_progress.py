from __future__ import annotations

import io

from pvepack.progress import DownloadProgress, format_duration, format_size, human_rate


def test_format_size() -> None:
    assert format_size(0) == '0 B'
    assert format_size(1023) == '1023 B'
    assert format_size(1024) == '1.0 KiB'
    assert format_size(5112850432) == '4.8 GiB'


def test_format_duration() -> None:
    assert format_duration(0) == '00:00'
    assert format_duration(59) == '00:59'
    assert format_duration(61) == '01:01'
    assert format_duration(3661) == '1:01:01'
    assert format_duration(float('nan')) == '--:--'
    assert format_duration(float('inf')) == '--:--'
    assert format_duration(-5) == '--:--'


def test_human_rate() -> None:
    assert human_rate(1024 * 1024) == '1.0 MiB/s'


def test_progress_reports_percent_speed_and_eta() -> None:
    stream = io.StringIO()
    progress = DownloadProgress(label='test', stream=stream, min_interval=0)
    for written in (0, 1024, 2048, 4096):
        progress(written, 4096)
    output = stream.getvalue()
    assert 'test:' in output
    assert '100.0%' in output
    assert '/s' in output
    assert 'ETA' in output


def test_progress_plain_mode_throttles_to_ten_percent() -> None:
    stream = io.StringIO()
    progress = DownloadProgress(label='test', stream=stream, min_interval=0)
    progress(0, 1000)
    progress(5, 1000)   # under 10%, but first update prints at 0%
    progress(100, 1000)
    lines = [line for line in stream.getvalue().splitlines() if line]
    assert len(lines) == 2


class TtyStream(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_progress_tty_rewrites_line_and_finishes_with_newline() -> None:
    stream = TtyStream()
    progress = DownloadProgress(label='test', stream=stream, min_interval=0)
    progress(0, 100)
    progress(100, 100)
    progress.finish()
    output = stream.getvalue()
    assert '\r' in output
    assert '100.0%' in output
    assert output.endswith('\n')
