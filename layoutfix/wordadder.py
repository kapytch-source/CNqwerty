"""Добавление выделенного слова в основной словарь по хоткею.

Сценарий: пользователь выделяет слово в любом окне и нажимает глобальный
хоткей. Выделенный текст забирается эмуляцией Ctrl+C (SendInput уходит в
фокусное окно — то, где стоит выделение), читается из буфера обмена, а
прежний текст буфера возвращается на место. Дальше — подтверждение и
запись слова в конец основного словаря Mahou (AS_dict.txt из папки
проекта); движок сразу начинает считать его правильным.

Ограничение: из буфера обмена восстанавливается только текстовый формат
(CF_UNICODETEXT); нетекстовые данные (картинка, файлы) при этом теряются.
"""

from __future__ import annotations

import ctypes
import logging
import re
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from typing import Protocol

from layoutfix.win32 import (
    VK_CONTROL,
    VK_INSERT,
    any_modifier_held,
    kernel32,
    press_vk,
    user32,
)

logger = logging.getLogger(__name__)

# --- буфер обмена --------------------------------------------------------------

CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

user32.OpenClipboard.argtypes = [wintypes.HWND]
user32.OpenClipboard.restype = wintypes.BOOL
user32.CloseClipboard.argtypes = []
user32.CloseClipboard.restype = wintypes.BOOL
user32.IsClipboardFormatAvailable.argtypes = [wintypes.UINT]
user32.IsClipboardFormatAvailable.restype = wintypes.BOOL
user32.GetClipboardData.argtypes = [wintypes.UINT]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.EmptyClipboard.argtypes = []
user32.EmptyClipboard.restype = wintypes.BOOL
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
user32.SetClipboardData.restype = wintypes.HANDLE
user32.GetClipboardSequenceNumber.argtypes = []
user32.GetClipboardSequenceNumber.restype = wintypes.DWORD

kernel32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
kernel32.GlobalAlloc.restype = wintypes.HANDLE
kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
kernel32.GlobalUnlock.restype = wintypes.BOOL
kernel32.GlobalFree.argtypes = [wintypes.HANDLE]
kernel32.GlobalFree.restype = wintypes.HANDLE


def _clipboard_seq() -> int:
    """Номер изменения буфера: растёт при любом Empty/Set ClipboardData."""
    return int(user32.GetClipboardSequenceNumber())


PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
kernel32.OpenProcess.restype = wintypes.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    wintypes.LPWSTR,
    ctypes.POINTER(wintypes.DWORD),
]
kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL


def _foreground_info() -> str:
    """Кто в фокусе: pid и имя процесса — для диагностики «буфер не отозвался».

    Если фокус на процессе от администратора, инъецированный Ctrl+C до него
    не доходит (UIPI), и выделение не копируется — это видно по имени процесса.
    """
    hwnd = user32.GetForegroundWindow()
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return "окно не определено"
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return f"pid={pid.value} (процесс недоступен для запроса)"
    try:
        buf = ctypes.create_unicode_buffer(260)
        size = wintypes.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            name = buf.value.rsplit("\\", 1)[-1]
            return f"pid={pid.value}, процесс={name}"
        return f"pid={pid.value} (имя неизвестно)"
    finally:
        kernel32.CloseHandle(handle)


# --- диалог подтверждения --------------------------------------------------------

MB_YESNO = 0x0004
MB_ICONQUESTION = 0x0020
IDYES = 6

user32.MessageBoxW.argtypes = [
    wintypes.HWND,
    wintypes.LPCWSTR,
    wintypes.LPCWSTR,
    wintypes.UINT,
]
user32.MessageBoxW.restype = ctypes.c_int

# --- извлечение слова -------------------------------------------------------------

# Слово: начинается с буквы/цифры (\w), внутри — дефис и апостроф.
_WORD = re.compile(r"\w[\w'-]*", re.UNICODE)
MIN_WORD_LEN = 2
MAX_WORD_LEN = 45


def _read_clipboard_text() -> str | None:
    """Текст из буфера обмена или None (нет текстового формата/нет доступа)."""
    if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
        return None
    if not user32.OpenClipboard(None):
        return None
    try:
        handle = user32.GetClipboardData(CF_UNICODETEXT)
        if not handle:
            return None
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            return None
        try:
            return ctypes.c_wchar_p(ptr).value
        finally:
            kernel32.GlobalUnlock(handle)
    finally:
        user32.CloseClipboard()


def _write_clipboard_text(text: str | None) -> None:
    """Заменяет содержимое буфера обмена текстом (None — очищает)."""
    if not user32.OpenClipboard(None):
        logger.warning("Буфер обмена не открыт — прежний текст не восстановлен")
        return
    try:
        user32.EmptyClipboard()
        if not text:
            return
        data = text.encode("utf-16-le") + b"\x00\x00"
        handle = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not handle:
            return
        ptr = kernel32.GlobalLock(handle)
        if not ptr:
            kernel32.GlobalFree(handle)
            return
        ctypes.memmove(ptr, data, len(data))
        kernel32.GlobalUnlock(handle)
        # При успехе буфер забирает блок себе; при неудаче освобождаем сами.
        if not user32.SetClipboardData(CF_UNICODETEXT, handle):
            kernel32.GlobalFree(handle)
    finally:
        user32.CloseClipboard()


def _try_copy(
    key_vk: int, saved: str | None, timeout: float, poll: float
) -> str | None:
    """Одна попытка копирования: Ctrl + клавиша, ожидание отклика буфера.

    События помечены LLKHF_INJECTED, собственный LL-хук их игнорирует.
    При отклике буфера прежний текст восстанавливается, возвращается новый;
    при таймауте буфер не тронут — None.
    """
    seq_before = _clipboard_seq()
    press_vk(VK_CONTROL)
    press_vk(key_vk)
    press_vk(key_vk, keyup=True)
    press_vk(VK_CONTROL, keyup=True)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(poll)
        if _clipboard_seq() == seq_before:
            continue
        current = _read_clipboard_text()
        _write_clipboard_text(saved)
        logger.info(
            "Буфер отозвался (seq %s -> %s), текст: %r",
            seq_before,
            _clipboard_seq(),
            (current or "")[:60],
        )
        return current
    return None


def _wait_modifiers_released(timeout: float = 0.5, poll: float = 0.02) -> bool:
    """Ждёт отпускания физических Ctrl/Alt/Win; True — отпущены, False — таймаут.

    Хоткей добавления срабатывает, пока пользователь держит Ctrl+Alt. Если
    инъецировать Ctrl+C в этот момент, приложение видит зажатые модификаторы
    и трактует нажатие как Ctrl+Alt+C — выделение не копируется. Даём клавишам
    отпуститься прежде, чем слать копию.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not any_modifier_held():
            return True
        time.sleep(poll)
    return not any_modifier_held()


def get_selected_text(timeout: float = 1.0, poll: float = 0.05) -> str | None:
    """Забирает выделенный текст через буфер обмена (или None).

    Основной способ — Ctrl+C; запасной — Ctrl+Insert (терминалы и часть
    приложений, где Ctrl+C занят прерыванием или не привязан к копированию).
    Изменение буфера определяется по номеру последовательности
    (GetClipboardSequenceNumber): он растёт, даже если в буфере уже лежал
    тот же текст — сравнение содержимого такую копию пропустило бы.
    Возвращает None, если буфер не отозвался ни на одну комбинацию.
    Прежний текст буфера всегда восстанавливается.
    """
    saved = _read_clipboard_text()
    logger.info("Захват выделения, фокус: %s", _foreground_info())
    # Хоткей нажат с зажатыми Ctrl/Alt — ждём, пока их отпустят, иначе
    # приложение увидит Ctrl+Alt+C и не скопирует выделение.
    if not _wait_modifiers_released():
        logger.info("Модификаторы ещё зажаты — инъецирую копию как есть")
    for key_vk, label in ((ord("C"), "Ctrl+C"), (VK_INSERT, "Ctrl+Insert")):
        result = _try_copy(key_vk, saved, timeout, poll)
        if result is not None:
            logger.info("%s: выделение скопировано", label)
            return result
        logger.info("%s: буфер не отозвался за %.1f с", label, timeout)
    # Ничего не скопировано — буфер возвращается как был.
    _write_clipboard_text(saved)
    return None


def extract_word(text: str) -> str | None:
    """Первое слово из выделенного текста (lowercase) или None.

    Длина ограничена как у движка (2..45): односимвольные «слова»
    конвертер всё равно не трогает.
    """
    match = _WORD.search(text)
    if match is None:
        return None
    word = match.group(0).strip("'-_").lower()
    if not MIN_WORD_LEN <= len(word) <= MAX_WORD_LEN:
        return None
    return word


def confirm_add(word: str, dict_path: Path) -> bool:
    """Модальный вопрос «добавить слово в словарь?» (Да/Нет)."""
    text = f"Добавить слово «{word}» в основной словарь?\n\nФайл: {dict_path}"
    result = user32.MessageBoxW(None, text, "layoutfix", MB_YESNO | MB_ICONQUESTION)
    return bool(result == IDYES)


class WordTarget(Protocol):
    """Минимальный интерфейс словаря; реализует AutoSwitcher из __main__."""

    def add_word(self, word: str) -> str: ...


class WordAdder:
    """Сценарий «хоткей → выделенное слово → подтверждение → словарь»."""

    def __init__(self, target: WordTarget, dict_path: Path) -> None:
        self._target = target
        self.dict_path = dict_path

    def run(self, notify: Callable[[str], None] | None = None) -> None:
        """Полный сценарий добавления; notify — показ результата (балун трея)."""

        def say(message: str) -> None:
            logger.info("%s", message)
            if notify is not None:
                notify(message)

        text = get_selected_text()
        word = extract_word(text or "")
        if word is None:
            say("Ничего не выделено — нечего добавлять.")
            return
        if not confirm_add(word, self.dict_path):
            say(f"Слово «{word}» не добавлено.")
            return
        status = self._target.add_word(word)
        if status == "added":
            say(f"Слово «{word}» добавлено в словарь.")
        elif status == "exists":
            say(f"Слово «{word}» уже есть в словаре.")
        else:
            say(f"Не удалось сохранить слово «{word}» — подробности в логе.")
