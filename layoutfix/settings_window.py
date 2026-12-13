"""Окно настроек layoutfix: чистый Win32 (ctypes), без tkinter и pystray.

Открывается из трей-меню и живёт в общем message loop трея: ShowWindow
возвращает сразу, сообщения окна диспетчеризует основной цикл. Колбэк
``on_apply`` применяет настройки (хоткей паузы, хоткей добавления слова,
автозапуск, путь к словарю) и возвращает текст ошибки — при ошибке окно
остаётся открытым с MessageBox.
"""

from __future__ import annotations

import ctypes
import itertools
import logging
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from layoutfix import win32
from layoutfix.win32 import WNDCLASSEXW, WNDPROC, load_app_icon

logger = logging.getLogger(__name__)

user32 = win32.user32

# --- сообщения и стили -------------------------------------------------------

WM_COMMAND = 0x0111
WM_CLOSE = 0x0010
WM_DESTROY = 0x0002
WM_SETTEXT = 0x000C

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_TABSTOP = 0x00010000
WS_CAPTION = 0x00C00000
WS_SYSMENU = 0x00080000
WS_VSCROLL = 0x00200000
WS_BORDER = 0x00800000
BS_AUTOCHECKBOX = 0x0003
CBS_DROPDOWN = 0x0002
CBS_AUTOHSCROLL = 0x0040
ES_AUTOHSCROLL = 0x0080
SW_SHOWNORMAL = 0x01
MB_OK = 0x00000000
MB_ICONWARNING = 0x00000030

ID_SAVE = 100
ID_CLOSE = 101
ID_BROWSE = 102

IDC_ARROW = 32512  # MAKEINTRESOURCE(32512) — стандартный курсор

# Пресеты хоткеев: поле редактируемое, можно ввести свой.
HOTKEY_PRESETS = ("Ctrl+Alt+P", "Ctrl+Alt+D", "Ctrl+Alt+Space", "Ctrl+Alt+N")

# Колбэк применения: (хоткей паузы, хоткей добавления слова, автозапуск,
# путь к словарю, флаг ведения лога) -> текст ошибки или None.
ApplyCallback = Callable[[str, str, bool, str, bool], str | None]

_CLASS_SEQ = itertools.count(1)


# --- прототипы ----------------------------------------------------------------
# RegisterClassExW.argtypes объявляет tray.py (единый WNDCLASSEXW из win32);
# здесь не дублируем, иначе последний импорт затрёт чужую сигнатуру.

user32.CreateWindowExW.argtypes = [
    wintypes.DWORD,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.DWORD,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wintypes.HWND,
    wintypes.HMENU,
    wintypes.HINSTANCE,
    wintypes.LPARAM,
]
user32.CreateWindowExW.restype = wintypes.HWND

user32.DefWindowProcW.argtypes = [
    wintypes.HWND,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.DefWindowProcW.restype = ctypes.c_ssize_t

user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL

user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.ShowWindow.restype = wintypes.BOOL

user32.IsWindow.argtypes = [wintypes.HWND]
user32.IsWindow.restype = wintypes.BOOL

user32.SendMessageW.argtypes = [
    wintypes.HWND,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
]
user32.SendMessageW.restype = ctypes.c_ssize_t

user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int

user32.AdjustWindowRectEx.argtypes = [
    ctypes.POINTER(wintypes.RECT),
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
]
user32.AdjustWindowRectEx.restype = wintypes.BOOL

user32.MessageBoxW.argtypes = [
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.UINT,
]
user32.MessageBoxW.restype = ctypes.c_int

user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL

user32.LoadCursorW.argtypes = [wintypes.HINSTANCE, ctypes.c_void_p]
user32.LoadCursorW.restype = ctypes.c_void_p

# --- comdlg32: нативный выбор файла для кнопки «Обзор…» ----------------------

comdlg32 = ctypes.windll.comdlg32


class OPENFILENAMEW(ctypes.Structure):
    """OPENFILENAMEW — параметры диалога открытия файла."""

    _fields_ = [
        ("lStructSize", wintypes.DWORD),
        ("hwndOwner", wintypes.HWND),
        ("hInstance", wintypes.HINSTANCE),
        ("lpstrFilter", wintypes.LPCWSTR),
        ("lpstrCustomFilter", ctypes.c_void_p),
        ("nMaxCustFilter", wintypes.DWORD),
        ("nFilterIndex", wintypes.DWORD),
        ("lpstrFile", wintypes.LPWSTR),
        ("nMaxFile", wintypes.DWORD),
        ("lpstrFileTitle", ctypes.c_void_p),
        ("nMaxFileTitle", wintypes.DWORD),
        ("lpstrInitialDir", wintypes.LPCWSTR),
        ("lpstrTitle", wintypes.LPCWSTR),
        ("Flags", wintypes.DWORD),
        ("nFileOffset", wintypes.WORD),
        ("nFileExtension", wintypes.WORD),
        ("lpstrDefExt", wintypes.LPCWSTR),
        ("lCustData", ctypes.c_ssize_t),
        ("lpfnHook", ctypes.c_void_p),
        ("lpTemplateName", wintypes.LPCWSTR),
        ("pvReserved", ctypes.c_void_p),
        ("dwReserved", wintypes.DWORD),
        ("FlagsEx", wintypes.DWORD),
    ]


comdlg32.GetOpenFileNameW.argtypes = [ctypes.POINTER(OPENFILENAMEW)]
comdlg32.GetOpenFileNameW.restype = wintypes.BOOL

# Флаги диалога: стиль Explorer, файл и путь должны существовать,
# кнопка «Только чтение» скрыта.
_OFN_EXPLORER = 0x00080000
_OFN_FILEMUSTEXIST = 0x00001000
_OFN_PATHMUSTEXIST = 0x00000800
_OFN_HIDEREADONLY = 0x00000004
_OFN_FLAGS = _OFN_EXPLORER | _OFN_FILEMUSTEXIST | _OFN_PATHMUSTEXIST | _OFN_HIDEREADONLY

win32.kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
win32.kernel32.GetModuleHandleW.restype = wintypes.HMODULE

# WNDPROC/WNDCLASSEXW — общие с tray (импортированы выше).

# Размеры окна: клиентская область и раскладка элементов.
_CLIENT_W = 440
_CLIENT_H = 330


class SettingsWindow:
    """Модальное по смыслу окно настроек (обычное, в общем message loop)."""

    def __init__(
        self,
        current_hotkey: str,
        autostart: bool,
        on_apply: ApplyCallback,
        current_dict: str = "",
        current_word_hotkey: str = "",
        current_log_enabled: bool = True,
        log_path: str = "",
    ) -> None:
        self._hotkey = current_hotkey
        self._word_hotkey = current_word_hotkey
        self._autostart = autostart
        self._dict_path = current_dict
        self._log_enabled = current_log_enabled
        self._log_path = log_path
        self._on_apply = on_apply
        self._hwnd: int | None = None
        self._combo: int | None = None
        self._word_combo: int | None = None
        self._edit: int | None = None
        self._checkbox: int | None = None
        self._log_checkbox: int | None = None
        # Колбэк окна: держим ссылку, иначе GC соберёт WNDPROC.
        self._proc: object | None = None

    # -- создание -------------------------------------------------------------

    def open(self) -> int:
        """Создаёт окно (или поднимает существующее) и показывает его."""
        if self._hwnd is not None and user32.IsWindow(self._hwnd):
            user32.SetForegroundWindow(self._hwnd)
            return self._hwnd
        hwnd = self._create()
        self._hwnd = hwnd
        user32.ShowWindow(hwnd, SW_SHOWNORMAL)
        user32.SetForegroundWindow(hwnd)
        return hwnd

    @property
    def hwnd(self) -> int | None:
        """Хендл окна или None, если окно ещё не создано/уже закрыто."""
        return self._hwnd

    def _create(self) -> int:
        hinst = win32.kernel32.GetModuleHandleW(None)
        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        icon = load_app_icon(32)
        wc.hIcon = wintypes.HICON(icon or 0)
        wc.hIconSm = wc.hIcon
        proc = WNDPROC(self._on_msg)
        self._proc = proc
        wc.lpfnWndProc = proc
        wc.hInstance = hinst
        wc.hCursor = user32.LoadCursorW(None, ctypes.c_void_p(IDC_ARROW))
        wc.lpszClassName = f"layoutfix_settings_{next(_CLASS_SEQ)}"
        # Фон окна: системный цвет окна (COLOR_WINDOW+1 = 6).
        wc.hbrBackground = ctypes.c_void_p(6)
        if not user32.RegisterClassExW(ctypes.byref(wc)):
            raise OSError(f"RegisterClassExW: код {ctypes.GetLastError()}")

        style = WS_CAPTION | WS_SYSMENU  # без строк заголовка и изменения размера
        ex_style = 0
        rect = wintypes.RECT(0, 0, _CLIENT_W, _CLIENT_H)
        user32.AdjustWindowRectEx(ctypes.byref(rect), style, False, ex_style)
        width = rect.right - rect.left
        height = rect.bottom - rect.top

        hwnd = user32.CreateWindowExW(
            ex_style,
            wc.lpszClassName,
            "LayoutFix — настройки",
            style,
            0,
            0,
            width,
            height,
            None,
            None,
            hinst,
            0,
        )
        if not hwnd:
            raise OSError(f"CreateWindowExW: код {ctypes.GetLastError()}")
        self._build_controls(int(hwnd))
        return int(hwnd)

    def _send_text(self, hwnd: int, msg: int, text: str) -> None:
        """SendMessage с lParam-указателем на UTF-16 строку.

        Строковый параметр передаём адресом буфера (ctypes не приводит str
        к типу lParam автоматически); буфер живёт до конца вызова.
        """
        buf = ctypes.create_unicode_buffer(text)
        user32.SendMessageW(wintypes.HWND(hwnd), msg, 0, ctypes.addressof(buf))

    def _build_controls(self, hwnd: int) -> None:
        """Создаёт дочерние элементы: метка, комбобокс, чекбокс, кнопки."""
        static = "STATIC"
        button = "BUTTON"
        combo = "COMBOBOX"

        self._make_control(
            hwnd, static, "Хоткей паузы / возобновления:", 12, 14, 300, 18, 0
        )
        self._combo = self._make_control(
            hwnd,
            combo,
            "",
            12,
            34,
            250,
            200,
            CBS_DROPDOWN | CBS_AUTOHSCROLL | WS_VSCROLL | WS_TABSTOP,
        )
        for preset in HOTKEY_PRESETS:
            self._send_text(self._combo, 0x0143, preset)  # CB_ADDSTRING
        if self._hotkey:
            # Текст в редактируемой части комбобокса.
            self._send_text(self._combo, WM_SETTEXT, self._hotkey)

        self._make_control(
            hwnd, static, "Пустое поле — хоткей выключен.", 12, 64, 340, 16, 0
        )
        self._make_control(
            hwnd, static, "Хоткей добавления выделенного слова:", 12, 88, 300, 18, 0
        )
        self._word_combo = self._make_control(
            hwnd,
            combo,
            "",
            12,
            108,
            250,
            200,
            CBS_DROPDOWN | CBS_AUTOHSCROLL | WS_VSCROLL | WS_TABSTOP,
        )
        for preset in HOTKEY_PRESETS:
            self._send_text(self._word_combo, 0x0143, preset)  # CB_ADDSTRING
        if self._word_hotkey:
            self._send_text(self._word_combo, WM_SETTEXT, self._word_hotkey)

        self._make_control(
            hwnd,
            static,
            "Выделите слово в любом окне и нажмите хоткей —"
            " появится запрос на добавление.",
            12,
            138,
            356,
            16,
            0,
        )
        self._make_control(hwnd, static, "Путь к словарю:", 12, 162, 300, 18, 0)
        self._edit = self._make_control(
            hwnd,
            "EDIT",
            "",
            12,
            182,
            270,
            24,
            WS_BORDER | ES_AUTOHSCROLL | WS_TABSTOP,
        )
        if self._dict_path:
            self._send_text(self._edit, WM_SETTEXT, self._dict_path)
        self._make_control(
            hwnd, button, "Обзор…", 290, 181, 78, 26, WS_TABSTOP, ID_BROWSE
        )
        self._checkbox = self._make_control(
            hwnd,
            button,
            "Автозапуск с Windows",
            12,
            216,
            260,
            22,
            BS_AUTOCHECKBOX | WS_TABSTOP,
        )
        user32.SendMessageW(
            self._checkbox,
            0x00F1,
            int(self._autostart),
            0,  # BM_SETCHECK
        )
        self._log_checkbox = self._make_control(
            hwnd,
            button,
            "Вести лог",
            12,
            242,
            260,
            22,
            BS_AUTOCHECKBOX | WS_TABSTOP,
        )
        user32.SendMessageW(
            self._log_checkbox,
            0x00F1,
            int(self._log_enabled),
            0,  # BM_SETCHECK
        )
        log_label = (
            f"Лог: {self._log_path}" if self._log_path else "Лог: (путь недоступен)"
        )
        self._make_control(hwnd, static, log_label, 12, 268, 416, 16, 0)
        self._make_control(
            hwnd, button, "Сохранить", 12, 292, 120, 30, WS_TABSTOP, ID_SAVE
        )
        self._make_control(
            hwnd, button, "Закрыть", 144, 292, 120, 30, WS_TABSTOP, ID_CLOSE
        )

    def _make_control(
        self,
        parent_hwnd: int,
        class_name: str,
        text: str,
        x: int,
        y: int,
        w: int,
        h: int,
        style: int,
        id_: int = 0,
    ) -> int:
        """Создаёт WS_CHILD-элемент и возвращает его hwnd."""
        hwnd = user32.CreateWindowExW(
            0,
            class_name,
            text,
            style | WS_CHILD | WS_VISIBLE,
            x,
            y,
            w,
            h,
            wintypes.HWND(parent_hwnd),
            id_,
            win32.kernel32.GetModuleHandleW(None),
            0,
        )
        if not hwnd:
            raise OSError(f"CreateWindowExW({class_name}): код {ctypes.GetLastError()}")
        return int(hwnd)

    # -- обработка сообщений ----------------------------------------------------

    def _on_msg(self, hwnd: int, msg: int, wparam: int, lparam: int) -> int:
        if msg == WM_COMMAND:
            control = wparam & 0xFFFF
            if control == ID_SAVE:
                self._save(hwnd)
            elif control == ID_CLOSE:
                user32.DestroyWindow(hwnd)
            elif control == ID_BROWSE:
                self._browse(hwnd)
            return 0
        if msg == WM_CLOSE:
            user32.DestroyWindow(hwnd)
            return 0
        if msg == WM_DESTROY:
            # Message loop трея продолжает работать — WM_QUIT не шлём.
            if self._hwnd == hwnd:
                self._hwnd = None
            return 0
        return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))

    def _save(self, hwnd: int) -> None:
        """Читает элементы, применяет настройки; при ошибке — MessageBox."""
        hotkey_text = ""
        if self._combo:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(self._combo, buf, 256)
            hotkey_text = buf.value
        word_hotkey_text = ""
        if self._word_combo:
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(self._word_combo, buf, 256)
            word_hotkey_text = buf.value
        dict_text = ""
        if self._edit:
            buf = ctypes.create_unicode_buffer(512)
            user32.GetWindowTextW(self._edit, buf, 512)
            dict_text = buf.value
        checked = False
        if self._checkbox:
            checked = bool(
                user32.SendMessageW(self._checkbox, 0x00F0, 0, 0)
            )  # BM_GETCHECK
        log_checked = False
        if self._log_checkbox:
            log_checked = bool(
                user32.SendMessageW(self._log_checkbox, 0x00F0, 0, 0)
            )  # BM_GETCHECK
        error = self._on_apply(
            hotkey_text, word_hotkey_text, checked, dict_text, log_checked
        )
        if error:
            user32.MessageBoxW(hwnd, error, "Настройки", MB_OK | MB_ICONWARNING)
        else:
            user32.DestroyWindow(hwnd)

    def _browse(self, hwnd: int) -> None:
        """Нативный выбор файла; выбранный путь записывается в поле."""
        buf = ctypes.create_unicode_buffer(512)
        if self._edit:
            user32.GetWindowTextW(self._edit, buf, 512)
        current = buf.value
        ofn = OPENFILENAMEW()
        ofn.lStructSize = ctypes.sizeof(OPENFILENAMEW)
        ofn.hwndOwner = wintypes.HWND(hwnd)
        ofn.hInstance = win32.kernel32.GetModuleHandleW(None)
        ofn.lpstrFilter = "Текстовые файлы (*.txt)\0*.txt\0Все файлы (*.*)\0*.*\0\0"
        ofn.nFilterIndex = 1
        ofn.lpstrFile = ctypes.cast(buf, ctypes.c_wchar_p)
        ofn.nMaxFile = 512
        ofn.lpstrInitialDir = str(Path(current).parent) if current else None
        ofn.lpstrTitle = "Выберите файл словаря"
        ofn.Flags = _OFN_FLAGS
        try:
            result = comdlg32.GetOpenFileNameW(ctypes.byref(ofn))
        except Exception:
            logger.exception("GetOpenFileNameW завершился исключением")
            return
        if not result:
            logger.warning(
                "Файловый диалог не открылся: код ошибки %s", ctypes.GetLastError()
            )
            return
        if self._edit:
            self._send_text(self._edit, WM_SETTEXT, buf.value)
