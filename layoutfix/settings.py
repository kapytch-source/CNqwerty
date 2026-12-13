"""Настройки layoutfix: разбор хоткеев, JSON-хранилище и автозапуск.

Чистая логика без окон: окном настроек управляет ``settings_window``,
а регистрацию хоткея — ``tray`` (RegisterHotKey на окне трея).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import sys
import winreg
from pathlib import Path

logger = logging.getLogger(__name__)

# --- модификаторы и клавиши для RegisterHotKey -----------------------------

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
# Не повторять хоткей при удержании: одно нажатие — одно переключение.
MOD_NOREPEAT = 0x4000

VK_SPACE = 0x20
VK_PAUSE = 0x13
_VK_F1 = 0x70

_MODIFIER_NAMES: dict[str, int] = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "windows": MOD_WIN,
    "super": MOD_WIN,
}

# Именованные клавиши (кроме модификаторов): редактирование, навигация, F-клавиши.
_KEY_NAMES: dict[str, int] = {
    "space": VK_SPACE,
    "pause": VK_PAUSE,
    "enter": 0x0D,
    "tab": 0x09,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pgup": 0x21,
    "pgdn": 0x22,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
}


def parse_hotkey(text: str) -> tuple[int, int] | None:
    """Разбирает ``'Ctrl+Alt+P'`` в пару (модификаторы, VK-код).

    Возвращает ``None``, если строка не разобрана. Требуется минимум один
    модификатор: одиночная клавиша перехватила бы весь ввод. Пустую строку
    («хоткей выключен») вызывающий проверяет через ``text.strip()`` до разбора.
    """
    parts = [part.strip().lower() for part in text.split("+") if part.strip()]
    if len(parts) < 2:
        return None
    mods = 0
    for part in parts[:-1]:
        mod = _MODIFIER_NAMES.get(part)
        if mod is None or mods & mod:  # неизвестный модификатор или дубль
            return None
        mods |= mod
    vk = _resolve_vk(parts[-1])
    if vk is None:
        return None
    return mods | MOD_NOREPEAT, vk


def _resolve_vk(name: str) -> int | None:
    """VK-код по имени клавиши: A–Z, 0–9, F1–F24 и именованные (_KEY_NAMES)."""
    if len(name) == 1 and "a" <= name <= "z":
        return ord(name.upper())
    if len(name) == 1 and name.isdigit():
        return 0x30 + int(name)  # VK_0..VK_9 идут подряд
    if name in _KEY_NAMES:
        return _KEY_NAMES[name]
    if name.startswith("f") and name[1:].isdigit():
        number = int(name[1:])
        if 1 <= number <= 24:
            return _VK_F1 + number - 1
    return None


# --- автозапуск (HKCU\...\Run) ----------------------------------------------

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_VALUE = "LayoutFix"


def autostart_command() -> str:
    """Команда автозапуска: pythonw из текущего окружения + модуль в трее."""
    pythonw = Path(sys.executable).parent / "pythonw.exe"
    return f'"{pythonw}" -m layoutfix --tray'


def autostart_is_set(value_name: str = _RUN_VALUE) -> bool:
    """True, если в HKCU\\...\\Run есть запись автозапуска."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, value_name)
    except OSError:
        return False
    return bool(value)


def autostart_set(enabled: bool, value_name: str = _RUN_VALUE) -> None:
    """Включает (True) или убирает (False) автозапуск с Windows."""
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE
    ) as key:
        if enabled:
            winreg.SetValueEx(key, value_name, 0, winreg.REG_SZ, autostart_command())
        else:
            # Уже удалено — не ошибка.
            with contextlib.suppress(OSError):
                winreg.DeleteValue(key, value_name)


# --- JSON-хранилище ----------------------------------------------------------


def settings_path() -> Path:
    """Путь к settings.json рядом с логом: %LOCALAPPDATA%\\layoutfix\\."""
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "layoutfix"
    base.mkdir(parents=True, exist_ok=True)
    return base / "settings.json"


class SettingsStore:
    """Хранит настройки в JSON: хоткеи, флаг автозапуска и путь к словарю.

    Файл намеренно простой (плоский dict строк): его можно поправить руками,
    а повреждённый файл не роняет запуск — настройки считаются пустыми.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._data: dict[str, str] = {}
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("Настройки не прочитаны (%s): %s", path, exc)
                return
            if isinstance(loaded, dict):
                self._data = {str(k): str(v) for k, v in loaded.items()}

    @property
    def hotkey(self) -> str:
        """Текст хоткеев паузы ('' — хоткей выключен)."""
        return self._data.get("hotkey", "")

    @property
    def word_hotkey(self) -> str:
        """Текст хоткея добавления слова ('' — хоткей выключен)."""
        return self._data.get("word_hotkey", "")

    @property
    def autostart(self) -> bool:
        """Флаг автозапуска из файла (реестр — источник истины для UI)."""
        return self._data.get("autostart", "") == "true"

    @property
    def dict_path(self) -> str:
        """Абсолютный путь к словарю (пустая строка, если не задан)."""
        return self._data.get("dict_path", "")

    @property
    def log_enabled(self) -> bool:
        """Флаг ведения лога (по умолчанию включён)."""
        return self._data.get("log_enabled", "true") == "true"

    def save(
        self,
        hotkey: str,
        autostart: bool,
        dict_path: str = "",
        word_hotkey: str = "",
        log_enabled: bool = True,
    ) -> None:
        """Сохраняет настройки; ошибка записи только логируется."""
        self._data = {
            "hotkey": hotkey.strip(),
            "word_hotkey": word_hotkey.strip(),
            "autostart": "true" if autostart else "false",
            "dict_path": dict_path.strip(),
            "log_enabled": "true" if log_enabled else "false",
        }
        try:
            self._path.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            logger.warning("Настройки не сохранены: %s", exc)
