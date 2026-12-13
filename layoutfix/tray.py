"""Трей-режим layoutfix: значок в области уведомлений через чистый Win32.

Без сторонних зависимостей: message-only окно (HWND_MESSAGE) получает
сообщения от Shell_NotifyIconW. Двойной левый клик — пауза/возобновление,
правый клик — контекстное меню (Пауза/Возобновить, Настройки, Открыть лог,
Пользовательский словарь, Выход).
Таймер следит за стоп-флагом (stop.bat работает и в трей-режиме).
"""

from __future__ import annotations

import contextlib
import ctypes
import itertools
import logging
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Protocol

from layoutfix.settings import (
    SettingsStore,
    autostart_is_set,
    autostart_set,
    parse_hotkey,
)
from layoutfix.settings_window import SettingsWindow
from layoutfix.win32 import WNDCLASSEXW, WNDPROC, kernel32, load_app_icon, user32
from layoutfix.wordadder import WordAdder

logger = logging.getLogger(__name__)

shell32 = ctypes.windll.shell32

# ---------------------------------------------------------------------------
# Константы Win32
# ---------------------------------------------------------------------------

WM_TIMER = 0x0113
WM_QUIT = 0x0012
WM_COMMAND = 0x0111  # выбор пункта меню (wParam — id пункта)
WM_APP = 0x8000
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_HOTKEY = 0x0312  # RegisterHotKey: нажатие глобального хоткея

WM_TRAYICON = WM_APP + 1  # callback-сообщение от Shell_NotifyIconW

NIF_MESSAGE = 0x1
NIF_ICON = 0x2
NIF_TIP = 0x4
NIF_INFO = 0x10  # показать балун-уведомление
NIM_ADD = 0x0
NIM_MODIFY = 0x1
NIM_DELETE = 0x2
NIIF_INFO = 0x1  # балун-иконка: информация

IDI_APPLICATION = 32512  # MAKEINTRESOURCE(32512) — стандартная иконка приложения
IDC_ARROW = 32512  # MAKEINTRESOURCE(32512) — стандартный курсор

MF_STRING = 0x0
MF_SEPARATOR = 0x2
TPM_RIGHTBUTTON = 0x0002
TPM_RETURNCMD = 0x0100

SW_SHOWNORMAL = 1

ID_PAUSE = 1
ID_SETTINGS = 2
ID_LOG = 3
ID_EXIT = 4
ID_DICT = 5

# id для RegisterHotKey: два хоткея на окно трея (пауза и добавление слова).
HOTKEY_PAUSE = 1
HOTKEY_WORD = 2

TIMER_ID = 1
TIMER_MS = 500  # период опроса стоп-флага

# Уникальное имя класса окна на экземпляр (RegisterClassExW не терпит дублей
# в одном процессе — например, при нескольких smoke-тестах).
_CLASS_SEQ = itertools.count(1)


class TrayError(RuntimeError):
    """Ошибка инициализации трей-режима."""


class Pauseable(Protocol):
    """Минимальный интерфейс паузы; реализует AutoSwitcher из __main__."""

    def is_paused(self) -> bool: ...

    def set_paused(self, paused: bool) -> None: ...


# ---------------------------------------------------------------------------
# Структуры и прототипы
# ---------------------------------------------------------------------------

TIMERPROC = ctypes.WINFUNCTYPE(
    None, wintypes.HWND, ctypes.c_uint, ctypes.c_uint, ctypes.c_uint
)


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class NOTIFYICONDATAW(ctypes.Structure):
    """NOTIFYICONDATAW (w-версия) — структура для Shell_NotifyIconW."""

    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", ctypes.c_ubyte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.ATOM

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,  # dwExStyle
    wintypes.LPCWSTR,  # lpClassName
    wintypes.LPCWSTR,  # lpWindowName
    wintypes.DWORD,  # dwStyle
    ctypes.c_int,  # X
    ctypes.c_int,  # Y
    ctypes.c_int,  # nWidth
    ctypes.c_int,  # nHeight
    wintypes.HWND,  # hWndParent — сюда передаётся HWND_MESSAGE
    wintypes.HMENU,  # hMenu
    wintypes.HINSTANCE,  # hInstance
    wintypes.LPARAM,  # lpParam
]
user32.CreateWindowExW.restype = wintypes.HWND

user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.DefWindowProcW.restype = ctypes.c_ssize_t

user32.GetMessageW.argtypes = [
    ctypes.POINTER(wintypes.MSG),
    wintypes.HWND,
    ctypes.c_uint,
    ctypes.c_uint,
]
user32.GetMessageW.restype = ctypes.c_int

user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.TranslateMessage.restype = wintypes.BOOL

user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]

user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.PostThreadMessageW.argtypes = [
    wintypes.DWORD,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
]

user32.LoadIconW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadIconW.restype = wintypes.HICON

user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = ctypes.c_void_p

user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_uint, TIMERPROC]
user32.SetTimer.restype = ctypes.c_void_p

user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_uint]

user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU

user32.GetMenuItemCount.argtypes = [wintypes.HMENU]
user32.GetMenuItemCount.restype = ctypes.c_int

user32.RegisterHotKey.argtypes = [
    wintypes.HWND,
    ctypes.c_int,
    ctypes.c_uint,
    ctypes.c_uint,
]
user32.RegisterHotKey.restype = wintypes.BOOL

user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
user32.UnregisterHotKey.restype = wintypes.BOOL

user32.AppendMenuW.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    wintypes.UINT,
    wintypes.LPCWSTR,
]
user32.AppendMenuW.restype = wintypes.BOOL

user32.DestroyMenu.argtypes = [wintypes.HMENU]

user32.SetForegroundWindow.argtypes = [wintypes.HWND]

user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
user32.GetCursorPos.restype = wintypes.BOOL

user32.TrackPopupMenu.argtypes = [
    wintypes.HMENU,
    wintypes.UINT,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.LPARAM,
]
user32.TrackPopupMenu.restype = wintypes.UINT

kernel32.GetCurrentThreadId.argtypes = []
kernel32.GetCurrentThreadId.restype = wintypes.DWORD

kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL

shell32.ShellExecuteW.argtypes = [
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    ctypes.c_int,
]
shell32.ShellExecuteW.restype = wintypes.HINSTANCE

HWND_MESSAGE = -3  # (HWND)-3 — родитель message-only окна


class TrayApp:
    """Трей-приложение layoutfix.

    run() блокирует вызывающий поток (message loop) до выхода: по пункту меню
    «Выход», либо по стоп-флагу/quit().
    """

    def __init__(
        self,
        switcher: Pauseable,
        log_path: Path,
        stop_flag: Path,
        store: SettingsStore | None = None,
        dict_path: Path | None = None,
        on_dict_change: Callable[[Path], str | None] | None = None,
        word_adder: WordAdder | None = None,
        on_log_toggle: Callable[[bool], None] | None = None,
    ) -> None:
        self._switcher = switcher
        self._log_path = log_path
        self._stop_flag = stop_flag
        self._store = store
        self._dict_path = dict_path
        self._on_dict_change = on_dict_change
        self._word_adder = word_adder
        self._on_log_toggle = on_log_toggle
        self._hwnd: int | None = None
        self._nid: NOTIFYICONDATAW | None = None
        self._proc: object | None = None  # держим ссылку, иначе GC соберёт колбэк
        self._thread_id: int = 0
        # id -> (модификаторы, VK): зарегистрированные хоткеи.
        self._hotkeys: dict[int, tuple[int, int]] = {}
        self._settings_window: SettingsWindow | None = None

    # -- публичное API ----------------------------------------------------

    def run(self) -> None:
        """Создаёт окно/значок и крутит message loop до выхода."""
        self._thread_id = kernel32.GetCurrentThreadId()
        hwnd = self._create_window()
        logger.info("Окно трея: hwnd=%s", hwnd)
        self._add_icon(hwnd)
        self._restore_hotkey()
        user32.SetTimer(hwnd, TIMER_ID, TIMER_MS, TIMERPROC())
        try:
            self._message_loop()
        finally:
            user32.KillTimer(hwnd, TIMER_ID)
            self._unregister_hotkey()
            self._remove_icon()

    def quit(self) -> None:
        """Останавливает message loop (можно из другого потока)."""
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)

    # -- окно и значок ----------------------------------------------------

    def _create_window(self) -> int:
        hinst = kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        proc = WNDPROC(self._on_msg)
        self._proc = proc  # держим ссылку, иначе GC соберёт колбэк
        wc.lpfnWndProc = proc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        class_name = f"layoutfix_tray_{next(_CLASS_SEQ)}"
        wc.lpszClassName = class_name
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise TrayError(f"RegisterClassExW: код {ctypes.GetLastError()}")
        hwnd = user32.CreateWindowExW(
            0, class_name, "layoutfix", 0, 0, 0, 0, 0, HWND_MESSAGE, None, hinst, 0
        )
        if not hwnd:
            raise TrayError(f"CreateWindowExW: код {ctypes.GetLastError()}")
        self._hwnd = hwnd
        return int(hwnd)

    def _add_icon(self, hwnd: int) -> None:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        icon = load_app_icon(32, paused=self._switcher.is_paused())
        nid.hIcon = (
            wintypes.HICON(icon)
            if icon
            else user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
        )
        nid.szTip = self._tooltip()
        if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            raise TrayError(f"Shell_NotifyIconW(NIM_ADD): код {ctypes.GetLastError()}")
        self._nid = nid

    def _remove_icon(self) -> None:
        if self._nid is None:
            return
        self._nid.uFlags = 0  # для NIM_DELETE важны только hWnd и uID
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
        self._nid = None

    def _message_loop(self) -> None:
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    # -- обработка сообщений ----------------------------------------------

    def _on_msg(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_HOTKEY:
            if wparam == HOTKEY_WORD:
                self._add_word()
            else:
                self._toggle_pause()
            return 0
        if msg == WM_TRAYICON:
            event = lparam & 0xFFFF  # в lParam — код мышиного события
            if event == WM_LBUTTONDBLCLK:
                self._toggle_pause()
            elif event == WM_RBUTTONUP:
                self._show_menu(hwnd)
            return 0
        if msg == WM_COMMAND:
            # Пункт меню выбран (в т.ч. из тестов): тот же диспетчер, что и
            # после возврата TrackPopupMenu.
            self._handle_menu_command(wparam & 0xFFFF)
            return 0
        if msg == WM_TIMER:
            if self._stop_flag.exists():
                user32.PostQuitMessage(0)
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    # -- действия меню ----------------------------------------------------

    def _build_menu(self) -> int:
        """Создаёт popup-меню трея и возвращает HMENU (без показа)."""
        menu = user32.CreatePopupMenu()
        label = "Возобновить" if self._switcher.is_paused() else "Пауза"
        user32.AppendMenuW(menu, MF_STRING, ID_PAUSE, label)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_SETTINGS, "Настройки…")
        user32.AppendMenuW(menu, MF_STRING, ID_LOG, "Открыть лог")
        if self._word_adder is not None:
            user32.AppendMenuW(menu, MF_STRING, ID_DICT, "Основной словарь…")
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, ID_EXIT, "Выход")
        return int(menu)  # HMENU -> int: mypy не знает restype ctypes

    def _handle_menu_command(self, cmd: int) -> None:
        """Диспетчер выбора пункта меню (общий для TrackPopupMenu и WM_COMMAND)."""
        if cmd == ID_PAUSE:
            self._toggle_pause()
        elif cmd == ID_SETTINGS:
            self._open_settings()
        elif cmd == ID_LOG:
            self._open_log()
        elif cmd == ID_DICT:
            self._open_dict()
        elif cmd == ID_EXIT:
            user32.PostQuitMessage(0)

    def _show_menu(self, hwnd: int) -> None:
        pt = POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        menu = self._build_menu()
        user32.SetForegroundWindow(hwnd)  # иначе меню «залипает» после закрытия
        logger.debug(
            "Меню трея: у (%s, %s), пунктов: %s",
            pt.x,
            pt.y,
            user32.GetMenuItemCount(menu),
        )
        cmd = user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD, pt.x, pt.y, 0, hwnd, 0
        )
        logger.debug("Меню трея закрыто, команда: %s", cmd)
        user32.DestroyMenu(menu)
        if cmd:
            self._handle_menu_command(cmd)

    def _toggle_pause(self) -> None:
        self._switcher.set_paused(not self._switcher.is_paused())
        self._update_tooltip()
        self._update_icon()

    def _add_word(self) -> None:
        """Хоткей «добавить слово»: сценарий WordAdder с балун-уведомлением."""
        if self._word_adder is None:
            return
        self._word_adder.run(notify=self._show_balloon)

    def _show_balloon(self, text: str) -> None:
        """Всплывающее уведомление от значка (NIM_MODIFY + NIF_INFO)."""
        if self._nid is None:
            return
        self._nid.szInfo = text[:255]
        self._nid.szInfoTitle = "layoutfix"
        self._nid.uFlags = NIF_INFO
        self._nid.dwInfoFlags = NIIF_INFO
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))

    def _update_icon(self) -> None:
        """Меняет иконку трея по состоянию паузы (NIM_MODIFY)."""
        if self._nid is None:
            return
        icon = load_app_icon(32, paused=self._switcher.is_paused())
        if not icon:
            return
        self._nid.hIcon = wintypes.HICON(icon)
        self._nid.uFlags = NIF_ICON
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))

    # -- настройки и хоткей паузы -------------------------------------------

    def _restore_hotkey(self) -> None:
        """Регистрирует сохранённые хоткеи (пауза и добавление слова)."""
        store = self._store
        if store is None:
            return
        self._restore_one_hotkey(HOTKEY_PAUSE, store.hotkey, "паузы")
        self._restore_one_hotkey(HOTKEY_WORD, store.word_hotkey, "добавления слова")

    def _restore_one_hotkey(self, hid: int, text: str, label: str) -> None:
        """Регистрирует один хоткей из настроек; ошибки только логирует."""
        if not text:
            return
        parsed = parse_hotkey(text)
        if parsed is None:
            logger.warning("Хоткей %s не разобран: %r", label, text)
            return
        if self._register_hotkey(hid, parsed):
            logger.info("Хоткей %s: %s", label, text)
        else:
            logger.warning(
                "Хоткей %r не зарегистрирован — занят другим приложением",
                text,
            )

    def _register_hotkey(self, hid: int, hotkey: tuple[int, int]) -> bool:
        """Регистрирует хоткей с id=hid; при неудаче возвращает прежний."""
        hwnd = self._hwnd
        if hwnd is None:
            return False
        old = self._hotkeys.get(hid)
        self._unregister_hotkey(hid)
        mods, vk = hotkey
        if user32.RegisterHotKey(hwnd, hid, mods, vk):
            self._hotkeys[hid] = hotkey
            return True
        if old is not None:  # не потеряли прежний хоткей из-за неудачной попытки
            mods, vk = old
            if user32.RegisterHotKey(hwnd, hid, mods, vk):
                self._hotkeys[hid] = old
        return False

    def _unregister_hotkey(self, hid: int | None = None) -> None:
        """Снимает один хоткей (по id) или все, если id не задан."""
        ids = [hid] if hid is not None else list(self._hotkeys)
        for key in ids:
            if key in self._hotkeys and self._hwnd is not None:
                user32.UnregisterHotKey(self._hwnd, key)
            self._hotkeys.pop(key, None)

    def _open_settings(self) -> None:
        """Открывает окно настроек; живёт в общем message loop."""
        store = self._store
        if store is None:
            logger.warning("Окно настроек: хранилище не задано")
            return
        window = self._settings_window
        if (
            window is not None
            and window.hwnd is not None
            and user32.IsWindow(window.hwnd)
        ):
            user32.SetForegroundWindow(window.hwnd)
            return
        self._settings_window = SettingsWindow(
            current_hotkey=store.hotkey,
            autostart=autostart_is_set(),
            current_dict=str(self._dict_path) if self._dict_path else "",
            current_word_hotkey=store.word_hotkey,
            current_log_enabled=store.log_enabled,
            log_path=str(self._log_path),
            on_apply=lambda hk, whk, auto, dp, le: self._apply_settings(
                store, hk, auto, dp, whk, le
            ),
        )
        try:
            self._settings_window.open()
        except OSError as exc:
            logger.error("Окно настроек: %s", exc)

    def _apply_settings(
        self,
        store: SettingsStore,
        hotkey_text: str,
        autostart: bool,
        dict_text: str,
        word_hotkey_text: str = "",
        log_enabled: bool = True,
    ) -> str | None:
        """Применяет настройки из окна; текст ошибки или None при успехе."""
        text = hotkey_text.strip()
        word_text = word_hotkey_text.strip()
        # Сначала дешёвая валидация — до side effects (реестр, хоткей, словарь).
        parsed = parse_hotkey(text) if text else None
        if text and parsed is None:
            return (
                f"Хоткей «{text}» не разобран.\n"
                "Нужен модификатор и клавиша, например Ctrl+Alt+P."
            )
        word_parsed = parse_hotkey(word_text) if word_text else None
        if word_text and word_parsed is None:
            return (
                f"Хоткей «{word_text}» не разобран.\n"
                "Нужен модификатор и клавиша, например Ctrl+Alt+D."
            )
        dict_path = Path(dict_text.strip())
        if not dict_path.is_file():
            return f"Словарь не найден: {dict_path}"
        # Словарь перезагружаем до side effects: при ошибке загрузки
        # настройки не меняются вовсе.
        if self._dict_path != dict_path and self._on_dict_change is not None:
            error = self._on_dict_change(dict_path)
            if error:
                return error
        try:
            autostart_set(autostart)
        except OSError as exc:
            return f"Не удалось изменить автозапуск: {exc}"
        if parsed is not None:
            if not self._register_hotkey(HOTKEY_PAUSE, parsed):
                return (
                    "Хоткей паузы не зарегистрирован:"
                    " вероятно, занят другим приложением."
                )
        else:
            self._unregister_hotkey(HOTKEY_PAUSE)
        if word_parsed is not None:
            if not self._register_hotkey(HOTKEY_WORD, word_parsed):
                return (
                    "Хоткей добавления слова не зарегистрирован: вероятно,"
                    " занят другим приложением или дублирует хоткей паузы."
                )
        else:
            self._unregister_hotkey(HOTKEY_WORD)
        store.save(
            hotkey=text,
            autostart=autostart,
            dict_path=str(dict_path),
            word_hotkey=word_text,
            log_enabled=log_enabled,
        )
        self._dict_path = dict_path
        logger.info(
            "Настройки: пауза=%s, добавление слова=%s, автозапуск=%s,"
            " словарь=%s, лог=%s",
            text or "выключен",
            word_text or "выключен",
            autostart,
            dict_path,
            log_enabled,
        )
        if self._on_log_toggle is not None:
            self._on_log_toggle(log_enabled)
        return None

    def _open_log(self) -> None:
        # Не удалось открыть лог — не критично, молча пропускаем.
        with contextlib.suppress(OSError):
            shell32.ShellExecuteW(
                None, "open", str(self._log_path), None, None, SW_SHOWNORMAL
            )

    def _open_dict(self) -> None:
        """Открывает основной словарь редактором по умолчанию."""
        adder = self._word_adder
        if adder is None:
            return
        path = adder.dict_path
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch(exist_ok=True)
        except OSError as exc:
            logger.error("Словарь (%s): %s", path, exc)
            return
        # Не удалось открыть — не критично, молча пропускаем.
        with contextlib.suppress(OSError):
            shell32.ShellExecuteW(None, "open", str(path), None, None, SW_SHOWNORMAL)

    def _update_tooltip(self) -> None:
        if self._nid is None:
            return
        self._nid.szTip = self._tooltip()
        self._nid.uFlags = NIF_TIP
        shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._nid))

    def _tooltip(self) -> str:
        state = "на паузе" if self._switcher.is_paused() else "работает"
        return f"layoutfix — {state}"
