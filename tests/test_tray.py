"""Тесты трей-режима: пауза AutoSwitcher, мьютекс и smoke TrayApp."""

from __future__ import annotations

import ctypes
import threading
import time
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

import pytest

from layoutfix import tray, win32
from layoutfix.__main__ import AutoSwitcher, _acquire_single_instance
from layoutfix.engine import Correction, KeyEvent
from layoutfix.tray import TrayApp, TrayError

VALID = frozenset({"привет", "test"})


def test_pause_toggles() -> None:
    """Флаг паузы включается и выключается."""
    switcher = AutoSwitcher(VALID, dry_run=True)
    assert not switcher.is_paused()
    switcher.set_paused(True)
    assert switcher.is_paused()
    switcher.set_paused(False)
    assert not switcher.is_paused()


def test_paused_on_key_returns_false() -> None:
    """На паузе нажатия не обрабатываются и не подавляются, буфер пуст."""
    switcher = AutoSwitcher(VALID, dry_run=True)
    switcher.set_paused(True)
    # VK_SPACE = 0x20, флаги без LLKHF_INJECTED.
    assert switcher.on_key(0x20, 0x00, 0x00, 0x0104) is False
    assert switcher._handler.buffer.word == ""


def test_on_key_enter_is_word_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enter — граница слова: on_key подаёт движку '\n' явно (ToUnicodeEx для
    VK_RETURN возвращает 0), поэтому накопленное слово проверяется и
    конвертируется, а не сбрасывается как спецклавиша."""
    monkeypatch.setattr(win32, "any_modifier_held", lambda: False)
    switcher = AutoSwitcher(VALID, dry_run=True)
    corrections: list[Correction] = []
    switcher._handler._on_correction = corrections.append
    for char in "ghbdtn":
        switcher._handler.feed(KeyEvent(char=char))
    # Enter (VK_RETURN = 0x0D, keydown) должен сработать как граница.
    switcher.on_key(0x0D, 0x28, 0x00, 0x0100)
    assert len(corrections) == 1, "Enter не сработал как граница слова"
    assert corrections[0].replacement == "привет"
    assert corrections[0].boundary == "\n"
    assert switcher._handler.buffer.word == ""


def test_single_instance_mutex(monkeypatch: pytest.MonkeyPatch) -> None:
    """Второй вызов в том же процессе видит существующий мьютекс."""
    # Имя мьютекса уникально: живой запущенный экземпляр не должен влиять.
    monkeypatch.setattr(
        "layoutfix.__main__._MUTEX_NAME", f"layoutfix-test-{uuid4().hex}"
    )
    assert _acquire_single_instance() is True
    assert _acquire_single_instance() is False


def test_tray_app_smoke(tmp_path: Path) -> None:
    """Окно и значок создаются, message loop крутится, quit() останавливает."""
    switcher = AutoSwitcher(VALID, dry_run=True)
    app = TrayApp(switcher, tmp_path / "test.log", tmp_path / "stop.flag")
    errors: list[BaseException] = []

    def run() -> None:
        try:
            app.run()
        except TrayError as exc:  # диагностика: ошибка инициализации трея
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    time.sleep(0.7)
    assert not errors, f"TrayApp.run() завершился с ошибкой: {errors}"
    assert thread.is_alive(), "message loop не крутится"
    app.quit()
    thread.join(timeout=3.0)
    assert not thread.is_alive(), "quit() не остановил message loop"


def test_tray_menu_commands(tmp_path: Path) -> None:
    """Детерминированная проверка пунктов меню через posted WM_COMMAND.

    Регрессия на диспетчеризацию команд меню (пауза/выход) без зависимости от
    фокуса модального TrackPopupMenu: на живом рабочем столе клавиши до него
    доходят не всегда (окно трея — message-only, фокус перехватывается).
    Структура меню проверяется напрямую через _build_menu.
    """
    user32 = win32.user32
    if user32.PostMessageW.argtypes is None:
        user32.PostMessageW.argtypes = [
            wintypes.HWND,
            ctypes.c_uint,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]

    switcher = AutoSwitcher(VALID, dry_run=True)
    app = TrayApp(switcher, tmp_path / "menu.log", tmp_path / "stop.flag")
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    time.sleep(0.7)
    try:
        assert thread.is_alive()
        # Структура меню: 4 выбираемых пункта + 2 разделителя = 6.
        menu = app._build_menu()
        assert user32.GetMenuItemCount(menu) == 6
        user32.DestroyMenu(menu)
        # «Пауза» через WM_COMMAND.
        user32.PostMessageW(app._hwnd, tray.WM_COMMAND, tray.ID_PAUSE, 0)
        time.sleep(0.4)
        assert switcher.is_paused(), "WM_COMMAND «Пауза» не сработал"
        assert thread.is_alive(), "пауза через меню не должна останавливать цикл"
        # «Выход» через WM_COMMAND.
        user32.PostMessageW(app._hwnd, tray.WM_COMMAND, tray.ID_EXIT, 0)
        thread.join(timeout=4.0)
        assert not thread.is_alive(), "«Выход» не остановил message loop"
    finally:
        if thread.is_alive():
            app.quit()
            thread.join(timeout=2.0)
