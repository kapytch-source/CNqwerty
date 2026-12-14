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


@pytest.mark.parametrize(
    "shift_vk",
    [0x10, 0xA0, 0xA1],  # VK_SHIFT, VK_LSHIFT, VK_RSHIFT
    ids=["VK_SHIFT", "VK_LSHIFT", "VK_RSHIFT"],
)
def test_shift_keydown_does_not_reset_buffer(
    monkeypatch: pytest.MonkeyPatch, shift_vk: int
) -> None:
    """Регрессия на «!», «?», «:» — keydown самого модификатора Shift не должен
    сбрасывать буфер слова. Эти знаки печатаются через Shift, а раньше keydown
    Shift доходил до feed с char=None и стирал накопленное слово раньше прихода
    знака — из-за чего замена не срабатывала. В LL-хуке физический Shift приходит
    как VK_LSHIFT/VK_RSHIFT (0xA0/0xA1), а не генерический VK_SHIFT (0x10) —
    ловим все три."""
    monkeypatch.setattr(win32, "any_modifier_held", lambda: False)
    monkeypatch.setattr(win32, "foreground_thread_hkl", lambda: 0)
    switcher = AutoSwitcher(VALID, dry_run=True)
    for char in "ghbdtn":
        switcher._handler.feed(KeyEvent(char=char))
    assert switcher._handler.buffer.word == "ghbdtn"
    # Shift keydown: с фиксом пропускается, буфер живёт.
    assert switcher.on_key(shift_vk, 0x2A, 0x00, 0x0100) is False
    assert switcher._handler.buffer.word == "ghbdtn", (
        "keydown Shift сбросил буфер слова — «!», «?», «:» перестанут работать"
    )


def test_shift_then_exclamation_triggers_correction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """End-to-end воспроизведение сценария пользователя: набираем ghbdtn,
    затем жмём «!» (Shift+1). keydown Shift должен быть пропущен, а «!» —
    сработать как граница слова и конвертировать накопленное слово."""
    monkeypatch.setattr(win32, "any_modifier_held", lambda: False)
    monkeypatch.setattr(win32, "foreground_thread_hkl", lambda: 0)
    # «1» (vk=0x31) при зажатом Shift даёт «!»; прочие клавиши — None.
    monkeypatch.setattr(
        "layoutfix.__main__.key_to_char",
        lambda vk, scan, hkl: "!" if vk == 0x31 else None,
    )
    switcher = AutoSwitcher(VALID, dry_run=True)
    corrections: list[Correction] = []
    switcher._handler._on_correction = corrections.append
    for char in "ghbdtn":
        switcher._handler.feed(KeyEvent(char=char))
    # keydown Shift (VK_LSHIFT = 0xA0 — физический левый Shift): пропускается,
    # буфер сохраняется.
    switcher.on_key(0xA0, 0x2A, 0x00, 0x0100)
    assert switcher._handler.buffer.word == "ghbdtn"
    # «1» с Shift (= «!»): граница — слово конвертируется.
    switcher.on_key(0x31, 0x02, 0x00, 0x0100)
    assert len(corrections) == 1, "«!» после Shift не дал замены"
    assert corrections[0].replacement == "привет"
    assert corrections[0].boundary == "!"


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
