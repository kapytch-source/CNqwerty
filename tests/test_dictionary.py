"""Тесты загрузки словаря формата Mahou (AS_dict.txt)."""

from __future__ import annotations

from pathlib import Path

from layoutfix.dictionary import load_word_set


def test_load_parses_entries(tmp_path: Path) -> None:
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text(
        "# Credit goes to: somewhere\r\n"
        "->ффквмфкл\r\n"
        "====>aardvark<====\r\n"
        "->bgrl\r\n"
        "====>привет<====\r\n",
        encoding="utf-8-sig",
    )
    assert load_word_set(dict_file) == frozenset({"aardvark", "привет"})


def test_load_lowercases_and_dedups(tmp_path: Path) -> None:
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text(
        "====>Word<====\r\n====>word<====\r\n",
        encoding="utf-8",
    )
    assert load_word_set(dict_file) == frozenset({"word"})


def test_load_ignores_garbage(tmp_path: Path) -> None:
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text(
        "====>нет закрывающей метки\nпросто строка\n====>\n====>ок<====\n",
        encoding="utf-8",
    )
    assert load_word_set(dict_file) == frozenset({"ок"})
