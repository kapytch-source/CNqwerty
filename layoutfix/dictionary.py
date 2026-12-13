"""Загрузка и расширение личного словаря правильных слов (голые слова)."""

from __future__ import annotations

from pathlib import Path


def load_word_set(dict_path: Path) -> frozenset[str]:
    """Читает словарь и возвращает множество правильных слов (нижний регистр).

    Формат: по одному «голому» слову в строке. Пустые строки и строки-комментарии
    (начинающиеся с «#») пропускаются; всё остальное считается словом.
    """
    words: set[str] = set()
    with dict_path.open(encoding="utf-8-sig") as file:
        for line in file:
            word = line.strip().lower()
            if word and not word.startswith("#"):
                words.add(word)
    return frozenset(words)


def append_main_word(dict_path: Path, word: str) -> None:
    """Дописывает слово в конец основного словаря (голым словом, с новой строки).

    Если файл не заканчивается переводом строки, сначала вставляется разделитель,
    чтобы новое слово не склеилось с последним. Проверку дубликатов выполняет
    вызывающий — он держит набор слов в памяти и не должен перечитывать весь
    словарь ради этого.
    """
    low = word.lower()
    separator = ""
    if dict_path.is_file() and dict_path.stat().st_size > 0:
        with dict_path.open("rb") as tail:
            tail.seek(-1, 2)  # последний байт: нужен ли разделитель строк
            separator = "" if tail.read(1) in (b"\n", b"\r") else "\n"
    with dict_path.open("a", encoding="utf-8") as file:
        file.write(f"{separator}{low}\n")
