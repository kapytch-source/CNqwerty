"""Низкоуровневый слой Windows: LL-хук клавиатуры, SendInput, раскладки.

Чистый ctypes, без внешних зависимостей. Ключевые моменты:

* Хук вешается через SetWindowsHookExW(WH_KEYBOARD_LL) в отдельном потоке
  с собственным消息-циклом — иначе колбэк не будет вызываться.
* События, внедрённые самой программой (SendInput), не должны обрабатываться
  логикой — иначе собственный ввод зациклит буфер слов. Флаг LLKHF_INJECTED
  позволяет их отличить.
* Возвращаемое значение колбэка 1 подавляет исходное событие клавиши (используется,
  чтобы «проглотить» пробел во время замены слова и вставить его заново).
* Печать исправленного слова идёт через KEYEVENTF_UNICODE — посимвольная
  вставка символов вне зависимости от текущей раскладки и раскладки цели.
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import logging
import threading
from collections.abc import Callable
from pathlib import Path

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Константы WinAPI
# ---------------------------------------------------------------------------

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_SYSKEYDOWN = 0x0104
WM_KEYUP = 0x0101
WM_SYSKEYUP = 0x0105
WM_QUIT = 0x0012

LLKHF_EXTENDED = 0x01
LLKHF_INJECTED = 0x10

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_UNICODE = 0x0004

VK_BACK = 0x08
VK_RETURN = 0x0D
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12  # Alt
VK_CAPITAL = 0x14
VK_SPACE = 0x20
VK_INSERT = 0x2D  # Копирование в терминалах и части редакторов (Ctrl+Insert)
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2  # Left Ctrl — часть хоткея переключения раскладки

LANGIDs = {0x0409: "en", 0x0419: "ru"}

user32 = ctypes.windll.user32

# ---------------------------------------------------------------------------
# Структуры
# ---------------------------------------------------------------------------


class KBDLLHOOKSTRUCT(ctypes.Structure):
    """Данные события низкоуровневого клавиатурного хука."""

    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wt.WORD),
        ("wScan", wt.WORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wt.LONG),
        ("dy", wt.LONG),
        ("mouseData", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wt.DWORD),
        ("wParamL", wt.WORD),
        ("wParamH", wt.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [
        ("ki", _KEYBDINPUT),
        ("mi", _MOUSEINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wt.DWORD),
        ("anonymous", _INPUTUNION),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_int, wt.WPARAM, wt.LPARAM)

# Колбэк оконной процедуры и класс окна — общие для tray и settings_window
# (единый объект класса важен: argtypes RegisterClassExW привязаны к типу).
WNDPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t, wt.HWND, ctypes.c_uint, wt.WPARAM, wt.LPARAM
)


class WNDCLASSEXW(ctypes.Structure):
    """WNDCLASSEXW — класс окна для RegisterClassExW."""

    _fields_ = [
        ("cbSize", wt.UINT),
        ("style", wt.UINT),
        ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wt.HINSTANCE),
        ("hIcon", wt.HICON),
        ("hCursor", ctypes.c_void_p),
        ("hbrBackground", wt.HBRUSH),
        ("lpszMenuName", wt.LPCWSTR),
        ("lpszClassName", wt.LPCWSTR),
        ("hIconSm", wt.HICON),
    ]


# ---------------------------------------------------------------------------
# Объявления сигнатур (иначе на x64 указатели возвращаются неверно)
# ---------------------------------------------------------------------------

user32.SetWindowsHookExW.restype = ctypes.c_void_p
user32.SetWindowsHookExW.argtypes = [
    ctypes.c_int,
    HOOKPROC,
    ctypes.c_void_p,
    wt.DWORD,
]
user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
user32.UnhookWindowsHookEx.restype = wt.BOOL
user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
user32.SendInput.restype = wt.UINT
user32.SendInput.argtypes = [
    wt.UINT,
    ctypes.POINTER(_INPUT),
    ctypes.c_int,
]
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.restype = wt.DWORD
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.GetKeyboardLayout.argtypes = [wt.DWORD]
user32.GetKeyboardState.restype = wt.BOOL
user32.GetKeyboardState.argtypes = [ctypes.POINTER(ctypes.c_ubyte)]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetKeyState.restype = ctypes.c_short
user32.GetKeyState.argtypes = [ctypes.c_int]
user32.ToUnicodeEx.restype = ctypes.c_int
user32.ToUnicodeEx.argtypes = [
    wt.UINT,  # vk
    wt.UINT,  # scan
    ctypes.POINTER(ctypes.c_ubyte),  # состояние клавиш
    ctypes.POINTER(wt.WCHAR),  # буфер результата
    ctypes.c_int,  # размер буфера
    wt.UINT,  # флаги
    ctypes.c_void_p,  # HKL раскладки
]

user32.GetMessageW.restype = ctypes.c_int
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
user32.PeekMessageW.restype = wt.BOOL
user32.PeekMessageW.argtypes = [
    ctypes.POINTER(wt.MSG),
    wt.HWND,
    wt.UINT,
    wt.UINT,
    wt.UINT,
]
user32.PostThreadMessageW.restype = wt.BOOL
user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.TranslateMessage.restype = wt.BOOL
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]

kernel32 = ctypes.windll.kernel32
kernel32.GetCurrentThreadId.restype = wt.DWORD

_KeyboardState = ctypes.c_ubyte * 256
_CharBuffer = wt.WCHAR * 16


# ---------------------------------------------------------------------------
# Раскладка и ввод
# ---------------------------------------------------------------------------


def foreground_thread_hkl() -> int | None:
    """HKL раскладки потока активного окна (или None, если окна нет)."""
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    thread_id = user32.GetWindowThreadProcessId(hwnd, None)
    if not thread_id:
        return None
    hkl = user32.GetKeyboardLayout(thread_id)
    return None if not hkl else int(hkl)


def current_layout_lang() -> str:
    """Язык раскладки активного окна: 'ru', 'en' или 'other:XXXX'."""
    hkl = foreground_thread_hkl()
    if hkl is None:
        return "unknown"
    return LANGIDs.get(hkl & 0xFFFF, f"other:{hkl & 0xFFFF:04X}")


def any_modifier_held() -> bool:
    """Зажат ли Ctrl/Alt/Win — тогда клавиша вводит команду, а не текст."""
    for vk in (VK_CONTROL, VK_MENU, VK_LWIN, VK_RWIN):
        if user32.GetAsyncKeyState(vk) & 0x8000:
            return True
    return False


def key_to_char(vk: int, scan: int, hkl: int | None) -> str | None:
    """Символ, который даст клавиша при текущем состоянии Shift/CapsLock.

    Использует ToUnicodeEx с HKL активного окна — результат совпадает
    с тем, что получит приложение. Возвращает None для спецклавиш.
    """
    if hkl is None:
        return None
    state = _KeyboardState()
    if not user32.GetKeyboardState(state):
        return None
    # Физически нажатый Shift учитываем явно (состояние потока-хоста может
    # не совпадать с потоком приложения).
    if user32.GetAsyncKeyState(VK_SHIFT) & 0x8000:
        state[VK_SHIFT] = 0x80
    buffer = _CharBuffer()
    length = user32.ToUnicodeEx(vk, scan, state, buffer, len(buffer), 0, hkl)
    if length <= 0:
        return None
    return buffer.value


def _send_input(keyboard_input: _KEYBDINPUT) -> None:
    """Отправляет одно событие клавиатуры через SendInput."""
    event = _INPUT(type=INPUT_KEYBOARD, anonymous=_INPUTUNION(ki=keyboard_input))
    sent = user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(_INPUT))
    if sent != 1:
        raise OSError(f"SendInput failed: error {ctypes.GetLastError()}")


def press_vk(vk: int, keyup: bool = False, unicode_char: int = 0) -> None:
    """Нажатие/отпускание клавиши; unicode_char печатает символ напрямую."""
    flags = 0
    if unicode_char:
        flags |= KEYEVENTF_UNICODE
    if keyup:
        flags |= KEYEVENTF_KEYUP
    # По MSDN для KEYEVENTF_UNICODE символ передаётся в wScan, а wVk=0.
    # В wVk символ класть нельзя — система инъецирует мусор (младшие байты).
    _send_input(
        _KEYBDINPUT(
            wVk=0 if unicode_char else vk,
            wScan=unicode_char,
            dwFlags=flags,
            time=0,
            dwExtraInfo=0,
        )
    )


def _kb(w_vk: int, w_scan: int, dw_flags: int) -> _KEYBDINPUT:
    """Собирает полностью инициализированный KEYBDINPUT (time/extraInfo = 0)."""
    return _KEYBDINPUT(wVk=w_vk, wScan=w_scan, dwFlags=dw_flags, time=0, dwExtraInfo=0)


# Максимум событий клавиатуры в одном вызове SendInput. Пакетная отправка при
# замене слова резко сокращает число системных вызовов; чанк ограничивает
# размер одного массива, сохраняя атомарность для реальных слов.
_SENDINPUT_CHUNK = 128


def send_key_events(events: list[_KEYBDINPUT]) -> None:
    """Отправляет список клавиатурных событий пакетом через SendInput.

    События отправляются чанками (до _SENDINPUT_CHUNK за вызов). Меньше
    системных вызовов — и замена слова атомарна: backspace-и и новые символы
    уходят одним пакетом, ввод пользователя не вмешивается между ними.
    """
    if not events:
        return
    for start in range(0, len(events), _SENDINPUT_CHUNK):
        chunk = events[start : start + _SENDINPUT_CHUNK]
        array = (_INPUT * len(chunk))(
            *[_INPUT(type=INPUT_KEYBOARD, anonymous=_INPUTUNION(ki=ki)) for ki in chunk]
        )
        sent = user32.SendInput(len(chunk), array, ctypes.sizeof(_INPUT))
        if sent != len(chunk):
            raise OSError(f"SendInput failed: error {ctypes.GetLastError()}")


def backspace_events(count: int) -> list[_KEYBDINPUT]:
    """Список событий для `count` нажатий Backspace (keydown+keyup каждое)."""
    events: list[_KEYBDINPUT] = []
    for _ in range(count):
        events.append(_kb(VK_BACK, 0, 0))
        events.append(_kb(VK_BACK, 0, KEYEVENTF_KEYUP))
    return events


def _append_unicode_pair(events: list[_KEYBDINPUT], code: int) -> None:
    """Добавляет в `events` пару keydown+keyup unicode-символа `code`."""
    events.append(_kb(0, code, KEYEVENTF_UNICODE))
    events.append(_kb(0, code, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP))


def unicode_events(text: str) -> list[_KEYBDINPUT]:
    """Список событий unicode-печати `text` вне зависимости от раскладки.

    Суррогатные пары (редкие символы вне BMP) раскрываются в две пары
    keydown+keyup — так же, как делал посимвольный SendInput.
    """
    events: list[_KEYBDINPUT] = []
    for char in text:
        code = ord(char)
        if code > 0xFFFF:
            code -= 0x10000
            _append_unicode_pair(events, 0xD800 + (code >> 10))
            _append_unicode_pair(events, 0xDC00 + (code & 0x3FF))
        else:
            _append_unicode_pair(events, code)
    return events


def vk_events(vk: int) -> list[_KEYBDINPUT]:
    """Список событий нажатия+отпускания виртуального клавиша `vk`."""
    return [_kb(vk, 0, 0), _kb(vk, 0, KEYEVENTF_KEYUP)]


def _press_combo(mod_vk: int, key_vk: int) -> None:
    """Нажатие комбинации: модификатор + клавиша, затем отпускание в
    обратном порядке (иначе клавиша-модификатор «залипает»)."""
    press_vk(mod_vk)
    press_vk(key_vk)
    press_vk(key_vk, keyup=True)
    press_vk(mod_vk, keyup=True)


def toggle_layout() -> None:
    """Эмулирует Ctrl+Shift — переключение раскладки в активном окне.

    На целевой системе штатный хоткей переключения — именно Ctrl+Shift
    (экспериментально подтверждено: Alt+Shift и Left Alt+Shift раскладку
    не меняют). События уходят через SendInput в очередь ввода фокусного
    окна, поэтому срабатывают в любом приложении.
    """
    _press_combo(VK_LCONTROL, VK_LSHIFT)


# ---------------------------------------------------------------------------
# Низкоуровневый хук
# ---------------------------------------------------------------------------


class KeyboardHook:
    """WH_KEYBOARD_LL с циклом сообщений в собственном потоке.

    ВАЖНО: хук устанавливается И обрабатывается в одном потоке — колбэк
    WH_KEYBOARD_LL вызывается только в потоке-установителе, и только
    когда этот поток извлекает сообщения. Если установить хук в одном
    потоке, а сообщения крутить в другом, колбэк не вызывается никогда.

    Колбэк `on_key(vk, scan, flags, message)` вызывается для каждого
    keydown; True означает «событие подавлено». Колбэк обязан быстрым:
    тяжёлую логику выноси в отдельный поток, здесь только маршрутизация.
    """

    def __init__(
        self,
        on_key: Callable[[int, int, int, int], bool],
    ) -> None:
        self._on_key = on_key
        self._hook = None
        self._proc: object | None = None  # удерживаем ссылку, иначе GC соберёт
        self._thread: threading.Thread | None = None
        self._thread_id = 0
        self._running = False
        self._error = 0

    def start(self) -> None:
        """Устанавливает хук в потоке-обработчике и ждёт подтверждения."""
        if self._running:
            return
        self._proc = HOOKPROC(self._dispatch)
        ready = threading.Event()

        def thread_main() -> None:
            self._thread_id = int(kernel32.GetCurrentThreadId())
            self._hook = user32.SetWindowsHookExW(
                WH_KEYBOARD_LL, self._proc, ctypes.c_void_p(0), 0
            )
            if not self._hook:
                self._error = int(ctypes.GetLastError())
                ready.set()
                return
            self._running = True
            ready.set()
            self._message_loop()

        self._thread = threading.Thread(target=thread_main, daemon=True)
        self._thread.start()
        ready.wait(timeout=5)
        if not self._running:
            raise OSError(f"SetWindowsHookExW failed: error {self._error}")

    def _dispatch(self, ncode: int, wparam: int, lparam: int) -> int:
        """Колбэк хука: маршрутизация keydown-событий в on_key."""
        if ncode >= 0 and wparam in (WM_KEYDOWN, WM_SYSKEYDOWN):
            info = ctypes.cast(lparam, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
            if self._on_key(info.vkCode, info.scanCode, info.flags, wparam):
                return 1  # событие подавлено
        return int(user32.CallNextHookEx(None, ncode, wparam, lparam))

    def _message_loop(self) -> None:
        """Цикл сообщений потока хука (без него колбэк не вызывается).

        Именно блокирующий GetMessage, а не PeekMessage+sleep: диспетчеризация
        вызовов LL-хука происходит внутри функций извлечения сообщений —
        пока поток заблокирован в GetMessage, система вызывает колбэк на
        каждое событие клавиатуры. Останов — WM_QUIT от stop() через
        PostThreadMessageW.
        """
        msg = wt.MSG()
        while self._running:
            result = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
            if result <= 0:  # 0 = WM_QUIT, -1 = ошибка
                break
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        self._running = False
        # Снимаем хук из того же потока, где он установлен.
        if self._hook:
            user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def stop(self) -> None:
        """Просит поток-обработчик снять хук и ждёт его завершения."""
        thread = self._thread
        if thread is not None and self._thread_id:
            user32.PostThreadMessageW(self._thread_id, WM_QUIT, 0, 0)
            thread.join(timeout=3)
            if thread.is_alive():
                logger.warning(
                    "Поток хука не завершился за 3 с — выход будет принудительным"
                )
        self._thread = None
        self._running = False


# ---------------------------------------------------------------------------
# Иконка приложения
# ---------------------------------------------------------------------------

ICON_PATH = Path(__file__).resolve().parent / "assets" / "icon.ico"
PAUSED_ICON_PATH = ICON_PATH.parent / "icon_paused.ico"

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010

user32.LoadImageW.argtypes = [
    wt.HINSTANCE,
    wt.LPCWSTR,
    ctypes.c_uint,
    ctypes.c_int,
    ctypes.c_int,
    wt.UINT,
]
user32.LoadImageW.restype = ctypes.c_void_p


def load_app_icon(size: int, paused: bool = False) -> int | None:
    """Загружает иконку проекта из assets; при paused=True — вариант паузы.

    None, если файла нет.
    """
    path = PAUSED_ICON_PATH if paused else ICON_PATH
    if not path.is_file():
        return None
    handle = user32.LoadImageW(None, str(path), IMAGE_ICON, size, size, LR_LOADFROMFILE)
    return int(handle) if handle else None
