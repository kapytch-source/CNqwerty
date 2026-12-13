"""Ассет иконки: наличие, валидность заголовка ICO и загружаемость Windows."""

from __future__ import annotations

from layoutfix.win32 import ICON_PATH, PAUSED_ICON_PATH, load_app_icon


def test_icon_asset_exists() -> None:
    """Файл иконки есть, заголовок ICO валиден, кадров не меньше четырёх."""
    assert ICON_PATH.is_file()
    data = ICON_PATH.read_bytes()
    assert data[:4] == b"\x00\x00\x01\x00"  # reserved=0, type=1 (ICO)
    assert int.from_bytes(data[4:6], "little") >= 4


def test_paused_icon_asset() -> None:
    """Иконка паузы есть, валидна и загружается отдельным хендлом."""
    assert PAUSED_ICON_PATH.is_file()
    data = PAUSED_ICON_PATH.read_bytes()
    assert data[:4] == b"\x00\x00\x01\x00"
    assert load_app_icon(32, paused=True)


def test_load_app_icon_returns_handle() -> None:
    """load_app_icon возвращает ненулевой хендл — Windows грузит файл."""
    assert load_app_icon(32)
