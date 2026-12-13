"""Тесты канала остановки через стоп-флаг."""

from __future__ import annotations

import time
from pathlib import Path

from layoutfix.__main__ import _wait_until_stop


def test_wait_until_stop_returns_when_flag_exists(tmp_path: Path) -> None:
    """Стоп-флаг существует — функция возвращается при первом же опросе."""
    flag = tmp_path / "stop.flag"
    flag.write_text("", encoding="utf-8")
    started = time.monotonic()
    _wait_until_stop(flag)
    assert time.monotonic() - started < 2.0
