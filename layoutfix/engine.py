"""Чистая логика определения и замены слов — без платформозависимого кода.

Идея: программа копит посимвольно текущее слово (буфер) и на сильной границе
(пробел, Enter, «!», «?», «:», «&») проверяет его по словарю. Если слово не
найдено, но его конвертация в другую раскладку даёт слово из словаря — слово
считается набранным в неверной раскладке и подлежит замене.

«Запятая» и «точка» — особые символы-близнецы: в американской раскладке это
та же ',' и '.', но в русской на их клавишах стоят буквы «б» и «ю». Поэтому
они копятся в буфере вместе с буквами и разбираются только на сильной границе
(см. resolve_token): либо как буквы слова (конвертируются), либо как
пунктуация (остаются на месте).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .converter import apply_case, find_conversion

# Сильные границы слова: после них обрабатывается накопленный токен. Все они
# одинаковы в русской и американской раскладках, поэтому граница не создаёт
# двусмысленности при определении языка.
STRONG_BOUNDARIES: frozenset[str] = frozenset({" ", "\n", "!", "?", ":", "&"})

# Символы-близнецы: ',' и '.' одинаковы в обеих раскладках, но в русской стоят
# на клавишах букв «б» и «ю». Копятся в токене и разбираются на сильной
# границе (см. resolve_token): как буквы слова или как пунктуация.
SOFT_CHARS: frozenset[str] = frozenset({",", "."})

# Все символы, прерывающие или продолжающие слово (для справки и тестов).
BOUNDARIES: frozenset[str] = STRONG_BOUNDARIES | SOFT_CHARS

# Ограничения длины: короткие слова конвертировать опасно (много ложных
# срабатываний вида «ж» -> «z»), длинные — не имеют смысла для опечаток.
MIN_WORD_LEN = 2
MAX_WORD_LEN = 45

# Диапазон кодов юникодных кириллических символов (Ё/ё и А-Я/а-я).
_CYRILLIC_START = 0x0400
_CYRILLIC_END = 0x04FF


def lang_of(word: str) -> str:
    """Возвращает 'ru', если в слове есть кириллица, иначе 'en'."""
    for char in word:
        if _CYRILLIC_START <= ord(char) <= _CYRILLIC_END:
            return "ru"
    return "en"


@dataclass(frozen=True)
class Correction:
    """Решение заменить набранное слово на слово в другой раскладке."""

    typed: str  # что было набрано (с исходным регистром)
    replacement: str  # чем заменить (регистр сохранён)
    target_lang: str  # язык правиль слова: "ru" или "en"
    boundary: str  # сильная граница-триггер (см. STRONG_BOUNDARIES)


def decide(word: str, valid: frozenset[str], boundary: str) -> Correction | None:
    """Проверяет слово по словарю и возвращает решение о замене или None.

    Слово, которое уже есть в словаре, никогда не трогается — даже если
    его «конвертация» тоже даёт слово. Это защищает корректно набранные
    слова, у которых просто есть омонимы в другой раскладке.
    """
    low = word.lower()
    if not MIN_WORD_LEN <= len(low) <= MAX_WORD_LEN:
        return None
    variant = find_conversion(low, valid)
    if variant is None:
        return None
    return Correction(
        typed=word,
        replacement=apply_case(word, variant),
        target_lang=lang_of(variant),
        boundary=boundary,
    )


def resolve_token(
    token: str, valid: frozenset[str], boundary: str
) -> Correction | None:
    """Разбирает токен между сильными границами с учётом символов-близнецов.

    ',' и '.' в токене — либо пунктуация («привет,»), либо буквы «б»/«ю»
    («дуб», «изба», «юность»). Порядок разбора:

    1. Хвостовой ','/'.' как пунктуация: конвертируется остаток токена, а
       символ возвращается в конец замены («ghbdtn,» -> «привет,»).
    2. Весь токен целиком: «б»/«ю» внутри слова или в его начале («bp,f» ->
       «изба», «.yjcnv» -> «юность»), а также хвостовая «б»/«ю», когда
       остаток сам по себе словом не является («le,» -> «дуб»).

    Хвостовой символ проверяется первым: «слово,» в тексте встречается чаще,
    чем слово на «б»/«ю», у которого часть без этой буквы — тоже слово.
    """
    # 1. Хвостовая пунктуация: «слово,» / «слово.» — самый частый случай.
    if token and token[-1] in SOFT_CHARS:
        stem = decide(token[:-1], valid, boundary)
        if stem is not None:
            return Correction(
                typed=token,
                replacement=stem.replacement + token[-1],
                target_lang=stem.target_lang,
                boundary=boundary,
            )
    # 2. Весь токен: «б»/«ю» внутри слова или хвостовая, когда остаток — не слово.
    return decide(token, valid, boundary)


class WordBuffer:
    """Накопитель текущего слова с поддержкой backspace и сброса.

    Буфер отслеживает только то, что программа сама видела в хуке.
    На любом событии, ломающем предсказуемость текста (стрелки, вставка,
    переключение раскладки, ввод мышью), буфер нужно сбрасывать —
    иначе количество backspace при замене будет неверным.
    """

    __slots__ = ("_chars",)

    def __init__(self) -> None:
        self._chars: list[str] = []

    def push(self, char: str) -> None:
        """Добавляет символ в конец слова."""
        self._chars.append(char)

    def backspace(self) -> None:
        """Удаляет последний символ; пустой буфер остаётся пустым."""
        if self._chars:
            self._chars.pop()

    def reset(self) -> None:
        """Полностью очищает буфер (слово больше не отслеживается)."""
        self._chars.clear()

    @property
    def word(self) -> str:
        """Текущее содержимое буфера как строка."""
        return "".join(self._chars)

    def __len__(self) -> int:
        return len(self._chars)


@dataclass(frozen=True)
class KeyEvent:
    """Платформенно-независимое описание события клавиши для KeyHandler.

    char — символ, который клавиша дала бы приложению (или None для
    спецклавиш: стрелки, F-клавиши, клавиши-модификаторы).
    """

    char: str | None
    is_backspace: bool = False
    modifier_held: bool = False  # зажат Ctrl/Alt/Win — текст не вводится


class KeyHandler:
    """Машина состояний: символы → буфер → решение на границе слова.

    Платформенно-независима: слой Windows только преобразует сырые события
    в KeyEvent и вызывает feed(). Возвращает True, когда событие нужно
    подавить (во время замены слова граница «проглатывается», чтобы потом
    вставить её заново вместе с правильным словом).
    """

    def __init__(
        self,
        valid: frozenset[str],
        on_correction: Callable[[Correction], None],
        dry_run: bool = False,
    ) -> None:
        self._valid = valid
        self._on_correction = on_correction
        self._dry_run = dry_run
        self._buffer = WordBuffer()

    @property
    def buffer(self) -> WordBuffer:
        """Доступ к буферу (для отладки и тестов)."""
        return self._buffer

    def set_valid(self, valid: frozenset[str]) -> None:
        """Живая замена словаря (смена пути в настройках); буфер сбрасывается."""
        self._valid = valid
        self._buffer.reset()

    def feed(self, event: KeyEvent) -> bool:
        """Обрабатывает событие клавиши; True — событие подавить."""
        if event.modifier_held:
            # Ctrl/Alt/Win: это команда, а не ввод текста — буфер недостоверен.
            self._buffer.reset()
            return False
        if event.is_backspace:
            self._buffer.backspace()
            return False
        if event.char is None:
            # Спецклавиша (стрелки, Delete и т.п.): курсор мог переместиться.
            self._buffer.reset()
            return False
        if event.char in STRONG_BOUNDARIES:
            return self._on_strong_boundary(event.char)
        # Остальные символы, включая «символы-близнецы» ',' и '.', копятся в
        # токен: их роль (буква «б»/«ю» или пунктуация) ясна только по полному
        # токену, поэтому разбор отложен до сильной границы.
        self._buffer.push(event.char)
        return False

    def _on_strong_boundary(self, boundary: str) -> bool:
        """Проверяет накопленный токен на сильной границе; True — подавить."""
        token = self._buffer.word
        self._buffer.reset()
        if not token:
            return False
        correction = resolve_token(token, self._valid, boundary)
        if correction is None:
            return False
        self._on_correction(correction)
        # В dry-режиме ничего не подавляем: текст должен остаться как есть.
        return not self._dry_run
