"""Тесты буфера слов и машины состояний KeyHandler."""

from __future__ import annotations

from layoutfix.engine import (
    STRONG_BOUNDARIES,
    Correction,
    KeyEvent,
    KeyHandler,
    WordBuffer,
    decide,
)

VALID = frozenset({"привет", "hello", "ок"})

# Словарь для тестов символов-близнецов: слова с «б»/«ю» и амбивалентная
# пара (стол / столб) для проверки приоритета пунктуации над буквой.
SOFT_VALID = frozenset({"привет", "дуб", "изба", "юность", "стол", "столб"})


def test_buffer_push_and_word() -> None:
    buffer = WordBuffer()
    buffer.push("п")
    buffer.push("р")
    assert buffer.word == "пр"
    assert len(buffer) == 2


def test_buffer_backspace() -> None:
    buffer = WordBuffer()
    buffer.push("а")
    buffer.push("б")
    buffer.backspace()
    assert buffer.word == "а"
    # Пустой буфер: backspace не ломает состояние.
    buffer.backspace()
    buffer.backspace()
    assert buffer.word == ""


def test_buffer_reset() -> None:
    buffer = WordBuffer()
    buffer.push("в")
    buffer.reset()
    assert buffer.word == ""


def test_decide_too_short() -> None:
    assert decide("ж", VALID, " ") is None


def test_decide_too_long() -> None:
    assert decide("а" * 46, VALID, " ") is None


def test_decide_valid_word_untouched() -> None:
    assert decide("привет", VALID, " ") is None


def test_decide_correction() -> None:
    correction = decide("ghbdtn", VALID, " ")
    assert correction is not None
    assert correction.typed == "ghbdtn"
    assert correction.replacement == "привет"
    assert correction.target_lang == "ru"
    assert correction.boundary == " "


def test_decide_preserves_case() -> None:
    correction = decide("Ghbdtn", VALID, ",")
    assert correction is not None
    assert correction.replacement == "Привет"


def _make_handler(
    corrections: list[Correction],
    dry_run: bool = False,
    valid: frozenset[str] = VALID,
) -> KeyHandler:
    return KeyHandler(valid, corrections.append, dry_run=dry_run)


def test_handler_converts_on_space() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "ghbdtn":
        assert handler.feed(KeyEvent(char=char)) is False
    # Пробел — граница: слово неверное, событие подавляется.
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "привет"
    # Буфер очищен после границы.
    assert handler.buffer.word == ""


def test_handler_valid_word_passes() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "привет":
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is False
    assert corrections == []


def test_handler_unknown_word_passes() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "qzxc":
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is False
    assert corrections == []


def test_handler_dry_run_does_not_suppress() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections, dry_run=True)
    for char in "ghbdtn":
        handler.feed(KeyEvent(char=char))
    # В dry-режиме событие не подавляется, но решение фиксируется.
    assert handler.feed(KeyEvent(char=" ")) is False
    assert len(corrections) == 1


def test_handler_backspace_shortens_buffer() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "ghbdtn":
        handler.feed(KeyEvent(char=char))
    handler.feed(KeyEvent(char=None, is_backspace=True))
    # Осталось "ghbdt" — не конвертируется.
    assert handler.feed(KeyEvent(char=" ")) is False
    assert corrections == []
    assert handler.buffer.word == ""


def test_handler_modifier_resets_buffer() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    handler.feed(KeyEvent(char="g"))
    handler.feed(KeyEvent(char=None, modifier_held=True))  # например Ctrl+C
    handler.feed(KeyEvent(char="h"))
    handler.feed(KeyEvent(char="b"))
    # Буфер "hb" вместо "ghb" — на границе ничего не найдено.
    assert handler.feed(KeyEvent(char=" ")) is False
    assert corrections == []


def test_handler_special_key_resets_buffer() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    handler.feed(KeyEvent(char="g"))
    handler.feed(KeyEvent(char=None))  # стрелка/Delete
    assert handler.buffer.word == ""


def test_handler_empty_boundary_passes() -> None:
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    assert handler.feed(KeyEvent(char=" ")) is False
    assert corrections == []


def test_all_boundaries_work() -> None:
    for boundary in STRONG_BOUNDARIES:
        corrections: list[Correction] = []
        handler = _make_handler(corrections)
        for char in "ghbdtn":
            handler.feed(KeyEvent(char=char))
        assert handler.feed(KeyEvent(char=boundary)) is not None
        assert len(corrections) == 1, f"граница {boundary!r} не сработала"


def test_handler_punctuation_boundaries() -> None:
    """Границы «!», «?», «:», «&»: слово заменяется, граница сохраняется."""
    for boundary in ("!", "?", ":", "&"):
        corrections: list[Correction] = []
        handler = _make_handler(corrections)
        for char in "ghbdtn":
            handler.feed(KeyEvent(char=char))
        assert handler.feed(KeyEvent(char=boundary)) is True
        assert len(corrections) == 1
        assert corrections[0].boundary == boundary
        assert corrections[0].replacement == "привет"


def test_soft_char_defers_to_strong_boundary() -> None:
    """«,» и «.» не триггерят замену сами — токен разбирается на сильной границе."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "ghbdtn":
        handler.feed(KeyEvent(char=char))
    # Запятая — символ-близнец: копится в токен, замены ещё нет.
    assert handler.feed(KeyEvent(char=",")) is False
    assert corrections == []
    assert handler.buffer.word == "ghbdtn,"
    # На пробеле токен разбирается: «привет,» с сохранённой запятой.
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].typed == "ghbdtn,"
    assert corrections[0].replacement == "привет,"


def test_word_ending_in_b_converts() -> None:
    """Хвостовая «б» (клавиша ',') — буква слова, когда остаток не слово."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections, valid=SOFT_VALID)
    for char in "le,":  # «дуб»
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "дуб"


def test_word_with_b_inside_converts() -> None:
    """«б» внутри слова (клавиша ',') конвертируется вместе со словом."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections, valid=SOFT_VALID)
    for char in "bp,f":  # «изба»
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "изба"


def test_word_with_yu_inside_converts() -> None:
    """«ю» (клавиша '.') внутри слова конвертируется вместе со словом."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections, valid=SOFT_VALID)
    for char in ".yjcnm":  # «юность» (ь — клавиша m)
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "юность"


def test_trailing_comma_prefers_punctuation() -> None:
    """Амбивалентный хвост ',' — пунктуация в приоритете: «стол,» не «столб»."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections, valid=SOFT_VALID)
    for char in "cnjk,":  # «стол» + запятая; «столб» — тоже слово
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "стол,"


def test_colon_inside_number_does_not_correct() -> None:
    """: внутри числа/времени не даёт ложной замены — цифры не конвертируются."""
    corrections: list[Correction] = []
    handler = _make_handler(corrections)
    for char in "12:30":
        handler.feed(KeyEvent(char=char))
    assert corrections == []


def test_set_valid_swaps_dictionary() -> None:
    """set_valid подменяет словарь на лету: буфер сбрасывается, правки идут."""
    corrections: list[Correction] = []
    handler = KeyHandler(frozenset(), corrections.append)
    for char in "ghbdtn":
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is False  # пустой словарь — нечего править
    assert corrections == []
    handler.set_valid(frozenset({"привет"}))
    for char in "ghbdtn":
        handler.feed(KeyEvent(char=char))
    assert handler.feed(KeyEvent(char=" ")) is True
    assert len(corrections) == 1
    assert corrections[0].replacement == "привет"
