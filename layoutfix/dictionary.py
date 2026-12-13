"""Загрузка словаря правильных слов из файла формата Mahou (AS_dict.txt)."""

from __future__ import annotations

import re
from pathlib import Path

# Строка словаря с правильным словом: ====>слово<====
_ENTRY = re.compile(r"^====>(.+?)<====\s*$")


def load_word_set(dict_path: Path) -> frozenset[str]:
    """Читает словарь и возвращает множество правильных слов (lowercase)."""
    words: set[str] = set()
    with dict_path.open(encoding="utf-8-sig") as file:
        for line in file:
            match = _ENTRY.match(line)
            if match:
                word = match.group(1).strip().lower()
                if word:
                    words.add(word)
    return frozenset(words)


def append_main_word(dict_path: Path, word: str) -> None:
    """Дописывает слово в конец основного словаря (формат Mahou).

    Запись вида ``====>слово<====``; если файл не заканчивается переводом
    строки, сначала вставляется разделитель, чтобы новая запись не склеилась
    с последней. Проверку дубликатов выполняет вызывающий — он держит набор
    слов в памяти и не должен перечитывать весь словарь ради этого.
    """
    low = word.lower()
    separator = ""
    if dict_path.is_file() and dict_path.stat().st_size > 0:
        with dict_path.open("rb") as tail:
            tail.seek(-1, 2)  # последний байт: нужен ли разделитель строк
            separator = "" if tail.read(1) in (b"\n", b"\r") else "\n"
    with dict_path.open("a", encoding="utf-8") as file:
        file.write(f"{separator}====>{low}<====\n")
