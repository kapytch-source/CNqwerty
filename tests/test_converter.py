"""Тесты посимвольной конвертации раскладок."""

from __future__ import annotations

from layoutfix.converter import apply_case, find_conversion, to_en, to_ru


def test_to_en_known_word() -> None:
    assert to_en("привет") == "ghbdtn"


def test_to_ru_known_word() -> None:
    assert to_ru("ghbdtn") == "привет"


def test_roundtrip_all_letters() -> None:
    word = "йцукенгшщзхъфывапролджэячсмитьбюё"
    assert to_ru(to_en(word)) == word


def test_unknown_chars_untouched() -> None:
    # Символы вне таблиц (например, цифры) не меняются.
    assert to_ru("gh1dtn") == "пр1вет"
    assert to_en("пр1вет") == "gh1dtn"


def test_find_conversion_wrong_layout() -> None:
    valid = frozenset({"привет"})
    assert find_conversion("ghbdtn", valid) == "привет"


def test_find_conversion_valid_word_untouched() -> None:
    # Слово уже в словаре — конвертация не нужна, даже если омоним есть.
    valid = frozenset({"the", "еуе"})
    assert find_conversion("the", valid) is None


def test_find_conversion_unknown() -> None:
    assert find_conversion("ghbdtn", frozenset()) is None


def test_find_conversion_case_insensitive() -> None:
    valid = frozenset({"привет"})
    assert find_conversion("Ghbdtn", valid) == "привет"


def test_apply_case_title() -> None:
    assert apply_case("Ghbdtn", "привет") == "Привет"


def test_apply_case_upper() -> None:
    assert apply_case("GHBDTN", "привет") == "ПРИВЕТ"


def test_apply_case_lower() -> None:
    assert apply_case("ghbdtn", "привет") == "привет"
