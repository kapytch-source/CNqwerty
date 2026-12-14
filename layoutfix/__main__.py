"""Точка входа layoutfix: связывает LL-хук, словарь и машину состояний.

Запуск: ``python -m layoutfix [--dict путь] [--dry-run] [-v]`` — консольный
режим; ``pythonw -m layoutfix --tray`` (или run_tray.bat) — режим значка
в трее без окна терминала. Программа висит в фоне и конвертирует слова,
набранные в неверной раскладке, на границах: пробел, точка, запятая, Enter.
"""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import logging
import os
import sys
import threading
import time
from ctypes import wintypes as wt
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import win32
from .dictionary import append_main_word, load_word_set
from .engine import Correction, KeyEvent, KeyHandler
from .settings import SettingsStore, settings_path
from .tray import TrayApp, TrayError
from .win32 import (
    LLKHF_INJECTED,
    VK_BACK,
    VK_LSHIFT,
    VK_RETURN,
    VK_RSHIFT,
    VK_SHIFT,
    KeyboardHook,
    current_layout_lang,
    key_to_char,
    toggle_layout,
)
from .wordadder import WordAdder

logger = logging.getLogger("layoutfix")

# Словарь Mahou по умолчанию — в корне проекта; путь считается от этого файла,
# поэтому проект можно переносить вместе с словарём.
DEFAULT_DICT = Path(__file__).resolve().parent.parent / "AS_dict.txt"
# Стоп-файл: канал остановки, не зависящий от консольных сигналов.
STOP_FLAG = Path(__file__).resolve().parent.parent / "stop.flag"
# Порог «медленного» колбэка LL-хука (мс): дольше — пишем предупреждение,
# потому что затяжной keydown-колбэк задерживает ввод в активном окне.
_SLOW_CALLBACK_MS = 10.0

# --- прототипы Win32 для мьютекса и диалога «уже запущен» ------------------
_kernel32 = win32.kernel32
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.LPCWSTR]
_kernel32.CreateMutexW.restype = wt.HANDLE
_kernel32.GetLastError.argtypes = []
_kernel32.GetLastError.restype = wt.DWORD

_message_box = win32.user32.MessageBoxW
_message_box.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
_message_box.restype = ctypes.c_int

# Именованный мьютекс: два экземпляра ставили бы два LL-хука и ломали ввод.
_MUTEX_NAME = "layoutfix-single-instance"
_ERROR_ALREADY_EXISTS = 183
_MB_ICONINFORMATION = 0x40
# Хендл держим глобально до выхода процесса: мьютекс освобождается
# автоматически при закрытии последнего хендла.
_mutex_handle: int | None = None


def _acquire_single_instance() -> bool:
    """True, если этот экземпляр единственный; иначе уже есть запущенный."""
    global _mutex_handle
    _mutex_handle = _kernel32.CreateMutexW(None, False, _MUTEX_NAME)
    return bool(_kernel32.GetLastError() != _ERROR_ALREADY_EXISTS)


def _replacement_events(correction: Correction) -> list[win32._KEYBDINPUT]:
    """Список клавиатурных событий для замены слова: backspace + слово + граница.

    Enter передаётся настоящей клавишей VK_RETURN (unicode-символ '\n' не
    даёт Enter во всех приложениях), остальные границы — unicode-символом:
    точка и запятая в русской раскладке стоят на других клавишах, чем в
    американской, а unicode-ввод от раскладки не зависит.
    """
    events = win32.backspace_events(len(correction.typed))
    events += win32.unicode_events(correction.replacement)
    if correction.boundary == "\n":
        events += win32.vk_events(VK_RETURN)
    else:
        events += win32.unicode_events(correction.boundary)
    return events


class AutoSwitcher:
    """Прослойка между хуком Windows и чистой логикой KeyHandler."""

    def __init__(
        self,
        valid: frozenset[str],
        dry_run: bool = False,
        dict_path: Path | None = None,
    ) -> None:
        self._dry_run = dry_run
        self._dict_path = dict_path
        self._base = valid
        self._handler = KeyHandler(self._base, self._apply, dry_run=dry_run)
        self._paused = threading.Event()

    def _refresh_valid(self) -> None:
        """Подменяет словарь движка: основной + добавленные слова."""
        self._handler.set_valid(self._base)

    def add_word(self, word: str) -> str:
        """Дописывает слово в основной словарь.

        Возвращает 'added' (записано), 'exists' (уже есть в словаре) или
        'error' (путь к словарю не задан либо запись не удалась).
        """
        if self._dict_path is None:
            return "error"
        low = word.lower()
        if low in self._base:
            return "exists"
        try:
            append_main_word(self._dict_path, low)
        except OSError:
            logger.exception("Не удалось записать основной словарь")
            return "error"
        self._base = self._base | {low}
        self._refresh_valid()
        logger.info("Слово добавлено в основной словарь: %r", low)
        return "added"

    def is_paused(self) -> bool:
        """True, если обработка слов на паузе (переключается из трей-меню)."""
        return self._paused.is_set()

    def set_paused(self, paused: bool) -> None:
        """Ставит обработку на паузу (True) или снимает её (False)."""
        if paused:
            self._paused.set()
        else:
            self._paused.clear()

    def reload_dict(self, path: Path) -> str | None:
        """Загружает новый словарь и подменяет его в движке.

        Возвращает текст ошибки или None при успехе.
        """
        if not path.is_file():
            return f"Словарь не найден: {path}"
        try:
            valid = load_word_set(path)
        except OSError as exc:
            return f"Словарь не прочитан: {exc}"
        if not valid:
            return f"Словарь пуст: {path}"
        self._base = valid
        self._dict_path = path
        self._refresh_valid()
        logger.info("Словарь переключён: %s (%d слов)", path, len(valid))
        return None

    def on_key(self, vk: int, scan: int, flags: int, message: int) -> bool:
        """Колбэк LL-хука: замеряет время и делегирует обработке клавиши.

        Колбэк вызывается на каждый keydown в потоке хука и блокирует ввод,
        пока выполняется, — затяжные колбэки (например, замена длинного
        слова) логируем предупреждением: они ощущаются как задержка клавиатуры.
        """
        started = time.monotonic()
        try:
            return self._handle_key(vk, scan, flags, message)
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000.0
            if elapsed_ms > _SLOW_CALLBACK_MS:
                logger.warning(
                    "Колбэк хука %.1f мс (vk=0x%02X) — возможна задержка ввода",
                    elapsed_ms,
                    vk,
                )

    def _handle_key(self, vk: int, scan: int, flags: int, message: int) -> bool:
        """Фильтрация и подавление события клавиши (тело прежнего on_key).

        Возвращает True — подавить событие клавиши.
        """
        if flags & LLKHF_INJECTED:
            # Собственный ввод (backspace/слова от SendInput): буфер не трогаем,
            # иначе замена слова зациклится.
            return False
        if self._paused.is_set():
            # Пауза: события идут мимо буфера и ничего не подавляется.
            return False
        if win32.any_modifier_held():
            return self._handler.feed(KeyEvent(char=None, modifier_held=True))
        if vk == VK_BACK:
            return self._handler.feed(KeyEvent(char=None, is_backspace=True))
        if vk == VK_RETURN:
            # Enter — граница слова. ToUnicodeEx для VK_RETURN возвращает 0
            # (Enter — управляющая клавиша, не символ), поэтому подаём '\n'
            # явно: он есть в STRONG_BOUNDARIES, движок проверит токен.
            return self._handler.feed(KeyEvent(char="\n"))
        if vk in (VK_SHIFT, VK_LSHIFT, VK_RSHIFT):
            # Shift — чистый модификатор: сам по себе не вводит текст и не
            # двигает курсор. Но его keydown даёт char=None, а feed при
            # char=None сбрасывает буфер слова. «!», «?», «:», «&» печатаются
            # через Shift, поэтому этот сброс стирал накопленное слово раньше
            # прихода знака (и ломал слова с заглавными буквами внутри).
            # В LL-хуке физический Shift приходит как VK_LSHIFT/VK_RSHIFT
            # (0xA0/0xA1), а не генерический VK_SHIFT (0x10) — ловим все три.
            # Пропускаем Shift — буфер не трогаем.
            return False
        hkl = win32.foreground_thread_hkl()
        char = key_to_char(vk, scan, hkl)
        return self._handler.feed(KeyEvent(char=char))

    def _apply(self, correction: Correction) -> None:
        """Выполняет замену: удалить неверное слово, вставить правильное."""
        logger.info(
            "Замена: %r -> %r (раскладка: %s)",
            correction.typed,
            correction.replacement,
            correction.target_lang,
        )
        if self._dry_run:
            # В dry-режиме только логируем: текст и раскладку не трогаем.
            return
        # Все события инъекции (backspace + слово + граница) уходят одним
        # пакетом SendInput: меньше системных вызовов, и замена атомарна —
        # ввод пользователя не вмешивается между backspace и новым словом.
        win32.send_key_events(_replacement_events(correction))
        # Переключаем раскладку, если слово было набрано в другой.
        current = current_layout_lang()
        if current != correction.target_lang and current in ("ru", "en"):
            logger.debug("Раскладка %s -> %s", current, correction.target_lang)
            toggle_layout()
        elif current not in ("ru", "en"):
            logger.debug("Раскладка %s не ru/en — переключение пропущено", current)


def _wait_until_stop(stop_flag: Path) -> None:
    """Ждёт остановки: Ctrl+C (KeyboardInterrupt) или появление стоп-флага.

    Опрос с пробуждениями раз в 0.25 с вместо одиночного Event().wait():
    Ctrl+C гарантированно обрабатывается на границе байткода, и есть
    запасной канал остановки, не зависящий от доставки консольных сигналов.
    """
    stop = threading.Event()
    while not stop.wait(0.25):
        if stop_flag.exists():
            logger.info("Стоп-флаг найден — остановка.")
            return


def _load_valid(dict_path: Path) -> frozenset[str] | None:
    """Загружает набор слов; при неудаче ошибка уже записана в лог."""
    if not dict_path.is_file():
        logger.error("Словарь не найден: %s", dict_path)
        return None
    logger.info("Загрузка словаря: %s", dict_path)
    valid = load_word_set(dict_path)
    if not valid:
        logger.error("Словарь пуст: %s", dict_path)
        return None
    logger.info("Словарь загружен: %d слов", len(valid))
    return valid


_log_handler: logging.Handler | None = None


def _setup_tray_logging(verbose: bool) -> Path:
    """Файловый лог для трей-режима: окна консоли нет, stderr тоже."""
    global _log_handler
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "layoutfix"
    base.mkdir(parents=True, exist_ok=True)
    path = base / "layoutfix.log"
    handler = RotatingFileHandler(
        path, maxBytes=512_000, backupCount=2, encoding="utf-8", delay=True
    )
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    )
    logger.setLevel(logging.DEBUG if verbose else logging.INFO)
    logger.addHandler(handler)
    _log_handler = handler
    return path


def set_logging_enabled(enabled: bool) -> None:
    """Включает/выключает запись в файловый лог (трей-режим).

    Выключение снимает handler с логгера ``layoutfix`` — записи дочерних
    логгеров (``layoutfix.*``) перестают доходить до файла. Включение
    возвращает тот же handler (файл не переоткрывается).
    """
    if _log_handler is None:
        return
    if enabled:
        if _log_handler not in logger.handlers:
            logger.addHandler(_log_handler)
    elif _log_handler in logger.handlers:
        logger.removeHandler(_log_handler)


def _run_tray(args: argparse.Namespace) -> int:
    """Трей-режим: значок в области уведомлений, message loop в main-потоке."""
    if not args.dry_run and not _acquire_single_instance():
        _message_box(
            None,
            "layoutfix уже запущен — смотрите значок в системном трее.",
            "layoutfix",
            _MB_ICONINFORMATION,
        )
        return 0
    log_path = _setup_tray_logging(args.verbose)
    store: SettingsStore | None
    try:
        store = SettingsStore(settings_path())
    except OSError as exc:
        logger.error("Хранилище настроек недоступно: %s", exc)
        store = None
    log_enabled = store.log_enabled if store else True
    set_logging_enabled(log_enabled)
    if log_enabled:
        logger.info("Запуск layoutfix (трей-режим), лог: %s", log_path)
    # Приоритет пути к словарю: --dict в CLI > сохранённый в настройках > дефолт.
    dict_path = (
        args.dict
        or (Path(store.dict_path) if store and store.dict_path else None)
        or DEFAULT_DICT
    )
    valid = _load_valid(dict_path)
    if valid is None:
        return 1
    switcher = AutoSwitcher(valid, dry_run=args.dry_run, dict_path=dict_path)
    hook = KeyboardHook(switcher.on_key)
    try:
        hook.start()
    except OSError as exc:
        logger.error("Не удалось установить хук клавиатуры: %s", exc)
        return 1
    logger.info("Запущено в трее%s.", " (dry-run)" if args.dry_run else "")
    STOP_FLAG.unlink(missing_ok=True)
    rc = 0
    app = TrayApp(
        switcher,
        log_path,
        STOP_FLAG,
        store=store,
        dict_path=dict_path,
        on_dict_change=switcher.reload_dict,
        word_adder=WordAdder(switcher, dict_path),
        on_log_toggle=set_logging_enabled,
    )
    try:
        app.run()
    except TrayError as exc:
        logger.error("Трей-режим: %s", exc)
        rc = 2
    finally:
        with contextlib.suppress(Exception):
            hook.stop()
        logger.info("Остановлено.")
    logging.shutdown()
    # Гарантированный выход, как в консольном режиме: os._exit не ждёт
    # финализаторов и зависших потоков.
    os._exit(rc)


def main() -> int:
    """Разбирает аргументы, грузит словарь и запускает хук до остановки."""
    parser = argparse.ArgumentParser(
        description="Автоконвертация слов, набранных в неверной раскладке."
    )
    parser.add_argument(
        "--dict",
        type=Path,
        default=None,
        help=(
            "путь к словарю AS_dict.txt; по умолчанию — сохранённый в "
            f"настройках или {DEFAULT_DICT}"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="только логировать замены, текст не изменять",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="отладка")
    parser.add_argument(
        "--tray",
        action="store_true",
        help="трей-режим: значок в области уведомлений без окна терминала",
    )
    args = parser.parse_args()

    if args.tray:
        return _run_tray(args)

    if not args.dry_run and not _acquire_single_instance():
        logger.info("layoutfix уже запущен — второй экземпляр завершается.")
        return 0

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%H:%M:%S",
    )

    dict_path = args.dict or DEFAULT_DICT
    valid = _load_valid(dict_path)
    if valid is None:
        return 1

    switcher = AutoSwitcher(valid, dry_run=args.dry_run, dict_path=dict_path)
    hook = KeyboardHook(switcher.on_key)
    try:
        hook.start()
    except OSError as exc:
        logger.error("Не удалось установить хук клавиатуры: %s", exc)
        return 1

    logger.info(
        "Запущено%s. Границы: пробел, точка, запятая, Enter."
        " Остановка: Ctrl+C или stop.flag (stop.bat).",
        " (dry-run)" if args.dry_run else "",
    )
    STOP_FLAG.unlink(missing_ok=True)
    with contextlib.suppress(KeyboardInterrupt):
        _wait_until_stop(STOP_FLAG)
    try:
        hook.stop()
        logger.info("Остановлено.")
    except Exception:
        logger.exception("Ошибка при остановке хука — принудительный выход")
    logging.shutdown()
    # Гарантированный выход процесса, даже если поток хука завис на системном
    # вызове: os._exit не ждёт финализатора интерпретатора и зависших потоков.
    os._exit(0)


if __name__ == "__main__":
    sys.exit(main())
