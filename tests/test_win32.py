"""Тесты билдеров клавиатурных событий и пакетной отправки SendInput."""

from __future__ import annotations

import pytest

from layoutfix import win32


def test_backspace_events() -> None:
    """Каждый Backspace — пара keydown+keyup с VK_BACK и нулевым scan."""
    events = win32.backspace_events(3)
    assert len(events) == 6
    for index, event in enumerate(events):
        assert event.wVk == win32.VK_BACK
        assert event.wScan == 0
        assert event.time == 0
        assert event.dwExtraInfo == 0
        expected = 0 if index % 2 == 0 else win32.KEYEVENTF_KEYUP
        assert event.dwFlags == expected


def test_unicode_events_bmp() -> None:
    """Символы BMP печатаются парами UNICODE keydown+keyup при wVk=0."""
    events = win32.unicode_events("ab")
    assert len(events) == 4
    assert [event.wScan for event in events] == [
        ord("a"),
        ord("a"),
        ord("b"),
        ord("b"),
    ]
    assert all(event.wVk == 0 for event in events)
    assert events[0].dwFlags == win32.KEYEVENTF_UNICODE
    assert events[1].dwFlags == win32.KEYEVENTF_UNICODE | win32.KEYEVENTF_KEYUP
    assert events[2].dwFlags == win32.KEYEVENTF_UNICODE
    assert events[3].dwFlags == win32.KEYEVENTF_UNICODE | win32.KEYEVENTF_KEYUP


def test_unicode_events_surrogate_pair() -> None:
    """Символы вне BMP раскрываются в две суррогатные пары keydown+keyup."""
    events = win32.unicode_events("\U0001f600")
    assert len(events) == 4
    code = 0x1F600 - 0x10000
    high = 0xD800 + (code >> 10)
    low = 0xDC00 + (code & 0x3FF)
    assert [event.wScan for event in events] == [high, high, low, low]
    assert all(event.dwFlags & win32.KEYEVENTF_UNICODE for event in events)


def test_vk_events() -> None:
    """Виртуальный клавиш: keydown без флага KEYUP, затем keyup с ним."""
    events = win32.vk_events(0x0D)
    assert len(events) == 2
    assert events[0].wVk == 0x0D
    assert events[0].dwFlags == 0
    assert events[1].wVk == 0x0D
    assert events[1].dwFlags == win32.KEYEVENTF_KEYUP


def test_send_key_events_empty_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Пустой список не вызывает SendInput."""

    def fake(count: int, array: object, size: int) -> int:
        raise AssertionError("SendInput не должен вызываться для пустого списка")

    monkeypatch.setattr(win32.user32, "SendInput", fake)
    win32.send_key_events([])


def test_send_key_events_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    """События уходят чанками не более _SENDINPUT_CHUNK за вызов SendInput."""
    calls: list[int] = []

    def fake(count: int, array: object, size: int) -> int:
        calls.append(count)
        return count

    monkeypatch.setattr(win32.user32, "SendInput", fake)
    events = win32.backspace_events(100)
    assert len(events) == 200
    win32.send_key_events(events)
    chunk = win32._SENDINPUT_CHUNK
    assert calls == [chunk, 200 - chunk]


def test_send_key_events_raises_on_short(monkeypatch: pytest.MonkeyPatch) -> None:
    """Если SendInput отправил меньше событий, чем запросили — OSError."""

    def fake(count: int, array: object, size: int) -> int:
        return count - 1

    monkeypatch.setattr(win32.user32, "SendInput", fake)
    with pytest.raises(OSError):
        win32.send_key_events(win32.vk_events(0x41))
