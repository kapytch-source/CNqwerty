"""Тесты __main__: список событий замены слова и замер колбэка хука."""

from __future__ import annotations

import logging

import pytest

from layoutfix import win32
from layoutfix.__main__ import AutoSwitcher, _replacement_events
from layoutfix.engine import Correction

VALID = frozenset({"привет", "test"})


class _FakeClock:
    """Подставные показания time.monotonic() для детерминированного замера."""

    def __init__(self, readings: list[float]) -> None:
        self._readings = readings
        self._index = 0

    def monotonic(self) -> float:
        reading = self._readings[self._index]
        self._index += 1
        return reading


def test_replacement_events_space_boundary() -> None:
    """Граница-пробел: backspace + слово (unicode) + граница (unicode)."""
    correction = Correction(
        typed="ab", replacement="cd", target_lang="en", boundary=" "
    )
    events = _replacement_events(correction)
    # backspace_events(2)=4 + unicode_events("cd")=4 + unicode(" ")=2.
    assert len(events) == 10
    assert all(event.wVk == win32.VK_BACK for event in events[:4])
    assert events[4].wScan == ord("c")
    assert events[6].wScan == ord("d")
    assert events[8].wScan == ord(" ")
    assert events[8].dwFlags & win32.KEYEVENTF_UNICODE


def test_replacement_events_enter_uses_vk_return() -> None:
    """Граница-Enter — настоящая клавиша VK_RETURN, а не unicode-символ."""
    correction = Correction(
        typed="ab", replacement="cd", target_lang="en", boundary="\n"
    )
    events = _replacement_events(correction)
    assert len(events) == 10
    # Последние два — VK_RETURN keydown/keyup без флага UNICODE.
    assert events[8].wVk == win32.VK_RETURN
    assert events[8].dwFlags == 0
    assert events[9].wVk == win32.VK_RETURN
    assert events[9].dwFlags == win32.KEYEVENTF_KEYUP
    assert not (events[8].dwFlags & win32.KEYEVENTF_UNICODE)


def test_slow_callback_logs_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Колбэк дольше _SLOW_CALLBACK_MS (10 мс) логируется предупреждением."""
    monkeypatch.setattr(win32, "any_modifier_held", lambda: False)
    monkeypatch.setattr(win32, "foreground_thread_hkl", lambda: 0)
    monkeypatch.setattr("layoutfix.__main__.key_to_char", lambda vk, scan, hkl: None)
    # 0.0 -> 0.05 с = 50 мс > 10 мс: колбэк «медленный».
    monkeypatch.setattr("layoutfix.__main__.time", _FakeClock([0.0, 0.05]))
    switcher = AutoSwitcher(VALID, dry_run=True)
    with caplog.at_level(logging.WARNING):
        switcher.on_key(0x20, 0x00, 0x00, 0x0104)
    assert any("Колбэк хука" in record.getMessage() for record in caplog.records), (
        "медленный колбэк не залогировал предупреждение"
    )


def test_fast_callback_no_warning(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Колбэк быстрее порога не даёт ложных предупреждений."""
    monkeypatch.setattr(win32, "any_modifier_held", lambda: False)
    monkeypatch.setattr(win32, "foreground_thread_hkl", lambda: 0)
    monkeypatch.setattr("layoutfix.__main__.key_to_char", lambda vk, scan, hkl: None)
    # 0.0 -> 0.0001 с = 0.1 мс < 10 мс: колбэк «быстрый».
    monkeypatch.setattr("layoutfix.__main__.time", _FakeClock([0.0, 0.0001]))
    switcher = AutoSwitcher(VALID, dry_run=True)
    with caplog.at_level(logging.WARNING):
        switcher.on_key(0x20, 0x00, 0x00, 0x0104)
    assert not any("Колбэк хука" in record.getMessage() for record in caplog.records), (
        "быстрый колбэк дал ложное предупреждение"
    )
