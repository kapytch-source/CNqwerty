"""Тесты настроек: разбор хоткеев, JSON-хранилище, автозапуск, живой хоткей."""

from __future__ import annotations

import ctypes
import threading
import time
import uuid
import winreg
from contextlib import suppress
from pathlib import Path

import pytest

from layoutfix import tray, win32
from layoutfix.settings import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    MOD_WIN,
    SettingsStore,
    autostart_is_set,
    autostart_set,
    parse_hotkey,
)
from layoutfix.settings_window import ID_SAVE, WM_COMMAND
from layoutfix.tray import WM_RBUTTONUP, WM_TRAYICON, TrayApp
from layoutfix.win32 import VK_LCONTROL

user32 = win32.user32

VK_MENU = 0x12  # VK_MENU (Alt)
VK_P = 0x50
VK_J = 0x4A
VK_K = 0x4B
VK_DOWN = 0x28
VK_RETURN = 0x0D


class FakeSwitcher:
    """Заглушка AutoSwitcher для тестов трея."""

    def __init__(self) -> None:
        self.paused = False
        self.calls: list[bool] = []

    def set_paused(self, paused: bool) -> None:
        self.calls.append(paused)
        self.paused = paused

    def is_paused(self) -> bool:
        return self.paused


def _press_combo(*vks: int) -> None:
    """Зажать и отпустить комбинацию (SendInput, как физическая клавиатура)."""
    for vk in vks:
        win32.press_vk(vk)
    for vk in reversed(vks):
        win32.press_vk(vk, keyup=True)


def _press(vk: int) -> None:
    """Одиночное нажатие-отпускание клавиши."""
    win32.press_vk(vk)
    win32.press_vk(vk, keyup=True)


# --- parse_hotkey ------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Ctrl+Alt+P", (MOD_CONTROL | MOD_ALT, VK_P)),
        ("ctrl+alt+insert", (MOD_CONTROL | MOD_ALT, 0x2D)),
        ("Alt+F4", (MOD_ALT, 0x73)),
        ("Shift+Home", (MOD_SHIFT, 0x24)),
        ("Ctrl+F13", (MOD_CONTROL, 0x7C)),
        ("Win+E", (MOD_WIN, 0x45)),
        ("Ctrl+Space", (MOD_CONTROL, 0x20)),
        ("Ctrl+1", (MOD_CONTROL, 0x31)),
    ],
)
def test_parse_hotkey(text: str, expected: tuple[int, int]) -> None:
    mods, vk = expected
    # parse_hotkey всегда добавляет MOD_NOREPEAT (одно нажатие — одно срабатывание).
    assert parse_hotkey(text) == (mods | MOD_NOREPEAT, vk)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "   ",
        "Ctrl",
        "Ctrl+Shift",  # модификаторы без клавиши
        "Space",  # клавиша без модификатора
        "Ctrl+Shift+Ctrl",
        "F",
        "Ctrl+Ф",
        "Shift+",
        "Home+PgUp",
    ],
)
def test_parse_hotkey_bad(text: str) -> None:
    assert parse_hotkey(text) is None


# --- SettingsStore -----------------------------------------------------------


def test_settings_store_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    assert store.hotkey == ""
    assert store.word_hotkey == ""
    assert store.autostart is False
    assert store.dict_path == ""

    store.save(
        hotkey="Ctrl+Alt+P",
        autostart=True,
        dict_path="E:/dict.txt",
        word_hotkey="Ctrl+Alt+D",
    )
    store2 = SettingsStore(path)
    assert store2.hotkey == "Ctrl+Alt+P"
    assert store2.word_hotkey == "Ctrl+Alt+D"
    assert store2.autostart is True
    assert store2.dict_path == "E:/dict.txt"

    store.save(hotkey="  ", autostart=False)  # пробелы очищают хоткей
    assert SettingsStore(path).hotkey == ""
    # Старый файл без word_hotkey читается как пустая строка.
    store.save(hotkey="Ctrl+Alt+P", autostart=False, word_hotkey=" Ctrl+Alt+D ")
    assert SettingsStore(path).word_hotkey == "Ctrl+Alt+D"


def test_settings_store_log_enabled(tmp_path: Path) -> None:
    """log_enabled по умолчанию True; сохранение сохраняет флаг."""
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    # В свежем файле нет ключа log_enabled — лог включён по умолчанию.
    assert store.log_enabled is True

    store.save(hotkey="Ctrl+Alt+P", autostart=False, log_enabled=False)
    assert SettingsStore(path).log_enabled is False

    store.save(hotkey="Ctrl+Alt+P", autostart=False, log_enabled=True)
    assert SettingsStore(path).log_enabled is True

    # Старый файл без поля log_enabled читается как включённый.
    path.write_text('{"hotkey": "Ctrl+Alt+P"}', encoding="utf-8")
    assert SettingsStore(path).log_enabled is True


def test_settings_store_corrupt(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    path.write_text("{сломанный json", encoding="utf-8")
    store = SettingsStore(path)
    assert store.hotkey == ""
    assert store.autostart is False
    store.save(hotkey="Ctrl+Alt+P", autostart=False)  # запись поверх мусора
    assert SettingsStore(path).hotkey == "Ctrl+Alt+P"


# --- автозапуск --------------------------------------------------------------


def test_autostart_roundtrip() -> None:
    name = f"LayoutFixTest_{uuid.uuid4().hex[:8]}"
    try:
        autostart_set(True, value_name=name)
        assert autostart_is_set(value_name=name) is True
        autostart_set(False, value_name=name)
        assert autostart_is_set(value_name=name) is False
    finally:
        with suppress(OSError):
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Run",
                0,
                winreg.KEY_SET_VALUE,
            )
            winreg.DeleteValue(key, name)
            winreg.CloseKey(key)


# --- живой хоткей в трее -----------------------------------------------------


def test_tray_app_hotkey_pause(tmp_path: Path) -> None:
    """Сохранённый хоткей регистрируется при старте и переключает паузу.

    Комбинация — функционально свободная (Ctrl+Alt+J/K): живой трей
    пользователя мог занять свою (например, Ctrl+Alt+P), а Ctrl+Alt+F9
    на этой системе перехватывает сторонний процесс — RegisterHotKey
    проходит, но WM_HOTKEY не приходит.
    """
    store = SettingsStore(tmp_path / "settings.json")
    store.save(hotkey="Ctrl+Alt+J", autostart=False)
    switcher = FakeSwitcher()
    app = TrayApp(switcher, tmp_path / "log.txt", tmp_path / "stop.flag", store=store)
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    time.sleep(0.7)  # окно трея создано, RegisterHotKey выполнен
    try:
        _press_combo(VK_LCONTROL, VK_MENU, VK_J)
        time.sleep(0.3)
        assert switcher.is_paused(), "хоткей не поставил паузу"
        _press_combo(VK_LCONTROL, VK_MENU, VK_J)
        time.sleep(0.3)
        assert not switcher.is_paused(), "хоткей не снял паузу"
        assert thread.is_alive(), "хоткей не должен останавливать цикл"
    finally:
        app.quit()
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_tray_app_word_hotkey_registered(tmp_path: Path) -> None:
    """Второй хоткей (добавление слова) регистрируется при старте отдельно от паузы."""
    store = SettingsStore(tmp_path / "settings.json")
    store.save(hotkey="", autostart=False, word_hotkey="Ctrl+Alt+K")
    app = TrayApp(
        FakeSwitcher(), tmp_path / "log.txt", tmp_path / "stop.flag", store=store
    )
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    time.sleep(0.7)
    try:
        assert tray.HOTKEY_WORD in app._hotkeys, (
            "хоткей добавления слова не зарегистрирован"
        )
        assert tray.HOTKEY_PAUSE not in app._hotkeys, (
            "хоткей паузы не должен регистрироваться из пустого поля"
        )
        assert thread.is_alive(), "регистрация не должна останавливать цикл"
    finally:
        app.quit()
        thread.join(timeout=5)
        assert not thread.is_alive()


# --- окно настроек -----------------------------------------------------------


def test_apply_settings_bad_hotkey(tmp_path: Path) -> None:
    """Битый хоткей — ошибка, реестр и хранилище не трогаются."""
    store = SettingsStore(tmp_path / "s.json")
    dictionary = tmp_path / "dict.txt"
    dictionary.write_text("тест\n", encoding="utf-8")
    app = TrayApp(FakeSwitcher(), tmp_path / "l", tmp_path / "f", store=store)
    error = app._apply_settings(store, "мусор", False, str(dictionary))
    assert error is not None and "не разобран" in error
    assert store.hotkey == ""


def test_apply_settings_bad_dict(tmp_path: Path) -> None:
    """Несуществующий словарь — ошибка, настройки не сохраняются."""
    store = SettingsStore(tmp_path / "s.json")
    app = TrayApp(FakeSwitcher(), tmp_path / "l", tmp_path / "f", store=store)
    error = app._apply_settings(store, "", False, str(tmp_path / "нет.txt"))
    assert error is not None and "не найден" in error
    assert store.hotkey == ""


def test_apply_settings_dict_reload(tmp_path: Path) -> None:
    """Смена пути к словарю зовёт ре загрузчик с новым путём."""
    old = tmp_path / "old.txt"
    old.write_text("старое\n", encoding="utf-8")
    new = tmp_path / "new.txt"
    new.write_text("новое\n", encoding="utf-8")
    store = SettingsStore(tmp_path / "s.json")
    calls: list[Path] = []

    def reload(path: Path) -> str | None:
        calls.append(path)
        return None

    was_autostart = autostart_is_set()
    try:
        app = TrayApp(
            FakeSwitcher(),
            tmp_path / "l",
            tmp_path / "f",
            store=store,
            dict_path=old,
            on_dict_change=reload,
        )
        assert app._apply_settings(store, "", False, str(new)) is None
        assert calls == [new]
        assert store.dict_path == str(new)
        # Тот же путь — повторной загрузки нет.
        assert app._apply_settings(store, "", False, str(new)) is None
        assert calls == [new]
    finally:
        autostart_set(was_autostart)


def test_settings_window_via_menu(tmp_path: Path) -> None:
    """Меню -> Настройки…: окно живёт в цикле трея, «Сохранить» закрывает его."""
    store = SettingsStore(tmp_path / "settings.json")
    store.save(hotkey="Ctrl+Alt+J", autostart=False)
    dictionary = tmp_path / "dict.txt"
    dictionary.write_text("тест\n", encoding="utf-8")
    switcher = FakeSwitcher()
    app = TrayApp(
        switcher,
        tmp_path / "log.txt",
        tmp_path / "stop.flag",
        store=store,
        dict_path=dictionary,
    )
    thread = threading.Thread(target=app.run, daemon=True)
    thread.start()
    time.sleep(0.7)
    was_autostart = autostart_is_set()
    try:
        autostart_set(False)  # тест не должен менять боевой автозапуск
        # Правый клик -> меню; DOWN×2 + ENTER -> «Настройки…».
        user32.PostMessageW(app._hwnd, WM_TRAYICON, 1, WM_RBUTTONUP)
        time.sleep(0.5)
        for _ in range(2):  # Пауза -> Настройки…
            _press(VK_DOWN)
            time.sleep(0.15)
        _press(VK_RETURN)
        time.sleep(0.6)
        window = app._settings_window
        assert window is not None and window.hwnd is not None, "окно не открылось"
        # Комбобокс заполнен текущим хоткеем из настроек.
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(window._combo, buf, 256)
        assert buf.value == "Ctrl+Alt+J", "комбобокс не заполнен текущим хоткеем"
        # Поле словаря предзаполнено текущим путём.
        buf2 = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(window._edit, buf2, 512)
        assert buf2.value == str(dictionary), "поле словаря не предзаполнено"
        # «Сохранить» (WM_COMMAND/ID_SAVE) — окно закрывается, хоткей на месте.
        user32.PostMessageW(window.hwnd, WM_COMMAND, ID_SAVE, 0)
        time.sleep(0.5)
        assert not user32.IsWindow(window.hwnd), "окно не закрылось после сохранения"
        assert SettingsStore(tmp_path / "settings.json").hotkey == "Ctrl+Alt+J"
        assert SettingsStore(tmp_path / "settings.json").dict_path == str(dictionary)
    finally:
        autostart_set(was_autostart)
        app.quit()
        thread.join(timeout=5)
        assert not thread.is_alive()


def test_openfilenamew_layout() -> None:
    """Раскладка OPENFILENAMEW: размер и смещения должны совпадать с SDK.

    Неправильный тип dwReserved (c_void_p вместо DWORD) увеличивал
    структуру до 160 байт — GetOpenFileNameW отвечал ошибкой 87,
    и диалог «Обзор…» не открывался.
    """
    from layoutfix.settings_window import OPENFILENAMEW

    assert ctypes.sizeof(OPENFILENAMEW) == 152
    assert OPENFILENAMEW.lpstrFile.offset == 48
    assert OPENFILENAMEW.Flags.offset == 96
    assert OPENFILENAMEW.FlagsEx.offset == 148
