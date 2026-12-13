"""Конвертация слов между русской и американской раскладками клавиатуры.

Слово считается набранным в неверной раскладке, если его нет в словаре
правильных слов, но его посимвольная конвертация даёт слово из словаря.
Таблицы соответствий построены по физическим клавишам: одна и та же
клавиша в разных раскладках Windows даёт разные символы.
"""

from __future__ import annotations

# Позиционные пары символов стандартных раскладок Windows (ЙЦУКЕН <-> US).
# Включают заглавные и знаки препинания: '.', ',' и т.д. стоят на своих
# клавишах, поэтому '.' из ЙЦУКЕН переходит в '/', а не в '.'.
_RU = "ёйцукенгшщзхъфывапролджэячсмитьбю.ЁЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,"
_EN = "`qwertyuiop[]asdfghjkl;'zxcvbnm,./~QWERTYUIOP{}ASDFGHJKL:\"ZXCVBNM<>?"

# Таблицы только для «своих» символов каждого направления: при конвертации
# из RU символы, отсутствующие в таблице, остаются без изменений.
_RU_TO_EN: dict[str, str] = dict(zip(_RU, _EN, strict=True))
_EN_TO_RU: dict[str, str] = dict(zip(_EN, _RU, strict=True))


def to_en(word: str) -> str:
    """Конвертирует символы русской раскладки в эквиваленты US."""
    return "".join(_RU_TO_EN.get(ch, ch) for ch in word)


def to_ru(word: str) -> str:
    """Конвертирует символы US-раскладки в эквиваленты ЙЦУКЕН."""
    return "".join(_EN_TO_RU.get(ch, ch) for ch in word)


def apply_case(source: str, target: str) -> str:
    """Применяет регистр исходного слова к сконвертированному."""
    if not target:
        return target
    if len(source) > 1 and source.isupper():
        return target.upper()
    if source[0].isupper():
        return target[:1].upper() + target[1:]
    return target


def find_conversion(word: str, valid: frozenset[str]) -> str | None:
    """Возвращает слово в другой раскладке, если оно есть в словаре.

    Слово, которое уже есть в словаре, не конвертируется — оно и так
    правильное. Результат возвращается в нижнем регистре или None.
    """
    low = word.lower()
    if low in valid:
        return None
    for variant in (to_en(low), to_ru(low)):
        if variant != low and variant in valid:
            return variant
    return None
