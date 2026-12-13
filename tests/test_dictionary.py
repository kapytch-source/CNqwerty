"""Тесты загрузки словаря «голых» слов (по одному слову в строке)."""

from __future__ import annotations

from pathlib import Path

from layoutfix.dictionary import load_word_set


def test_load_bare_words(tmp_path: Path) -> None:
    """Голые слова читаются; комментарий и пустая строка пропускаются."""
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text(
        "# Credit goes to: somewhere\naardvark\n\nпривет\n",
        encoding="utf-8-sig",
    )
    assert load_word_set(dict_file) == frozenset({"aardvark", "привет"})


def test_load_lowercases_and_dedups(tmp_path: Path) -> None:
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text("Word\nword\n", encoding="utf-8")
    assert load_word_set(dict_file) == frozenset({"word"})


def test_load_skips_comments_and_blanks(tmp_path: Path) -> None:
    """Пустые строки и комментарии не становятся словами."""
    dict_file = tmp_path / "dict.txt"
    dict_file.write_text("\n# комментарий\n   \n\t\nок\n", encoding="utf-8")
    assert load_word_set(dict_file) == frozenset({"ок"})


def test_load_handles_crlf(tmp_path: Path) -> None:
    """Слова с CRLF-переводами строк (как в Блокноте) читаются корректно."""
    dict_file = tmp_path / "dict.txt"
    dict_file.write_bytes("привет\r\nмир\r\n".encode())
    assert load_word_set(dict_file) == frozenset({"привет", "мир"})
