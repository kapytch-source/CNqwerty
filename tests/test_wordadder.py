"""Тесты добавления выделенного слова в основной словарь."""

from __future__ import annotations

from pathlib import Path

import pytest

from layoutfix import wordadder
from layoutfix.__main__ import AutoSwitcher
from layoutfix.dictionary import append_main_word, load_word_set
from layoutfix.win32 import VK_INSERT
from layoutfix.wordadder import WordAdder, extract_word

VALID = frozenset({"привет", "test"})


# --- extract_word --------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("привет", "привет"),
        ("  Привет, мир!", "привет"),  # первое слово, без пунктуации
        ("ghbdtn\n", "ghbdtn"),
        ("JS-код", "js-код"),  # дефис внутри слова сохраняется
        ("ёжик-ёжик", "ёжик-ёжик"),
        ("(test)", "test"),  # скобки отбрасываются
        ("я", None),  # односимвольные слова движок не трогает
        ("", None),
        ("   ", None),
        ("!!!, ...", None),
        ("a" * 46, None),  # длиннее 45 символов
        ("a" * 45, "a" * 45),
    ],
)
def test_extract_word(text: str, expected: str | None) -> None:
    assert extract_word(text) == expected


# --- get_selected_text (детект по sequence number) ------------------------------


def test_get_selected_text_same_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """В буфере уже лежал тот же текст: seq растёт — слово возвращается.

    Старая логика сравнивала содержимое и такую копию считала бы
    «ничего не выделено» — регрессия на это.
    """
    state = {"seq": 100}
    monkeypatch.setattr(wordadder, "_clipboard_seq", lambda: state["seq"])
    monkeypatch.setattr(wordadder, "_read_clipboard_text", lambda: "слово")
    monkeypatch.setattr(wordadder, "_write_clipboard_text", lambda text: None)

    def fake_press(vk: int, keyup: bool = False, unicode_char: int = 0) -> None:
        # Приложение «перезаписывает» буфер тем же текстом на нажатие C.
        if vk == ord("C") and not keyup:
            state["seq"] += 1

    monkeypatch.setattr(wordadder, "press_vk", fake_press)
    assert wordadder.get_selected_text(timeout=0.3, poll=0.02) == "слово"


def test_get_selected_text_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    """Буфер не отозвался на Ctrl+C — None, прежний текст восстановлен."""
    restored: list[str | None] = []
    monkeypatch.setattr(wordadder, "_clipboard_seq", lambda: 7)
    monkeypatch.setattr(wordadder, "_read_clipboard_text", lambda: "старый")
    monkeypatch.setattr(
        wordadder, "_write_clipboard_text", lambda text: restored.append(text)
    )
    monkeypatch.setattr(wordadder, "press_vk", lambda *a, **k: None)
    assert wordadder.get_selected_text(timeout=0.15, poll=0.02) is None
    assert restored == ["старый"]


def test_get_selected_text_insert_fallback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ctrl+C проигнорирован (терминал) — срабатывает запасной Ctrl+Insert."""
    state = {"seq": 100}
    monkeypatch.setattr(wordadder, "_clipboard_seq", lambda: state["seq"])
    monkeypatch.setattr(wordadder, "_read_clipboard_text", lambda: "слово")
    monkeypatch.setattr(wordadder, "_write_clipboard_text", lambda text: None)

    def fake_press(vk: int, keyup: bool = False, unicode_char: int = 0) -> None:
        # Буфер реагирует только на Insert — как терминал без QuickEdit.
        if vk == VK_INSERT and not keyup:
            state["seq"] += 1

    monkeypatch.setattr(wordadder, "press_vk", fake_press)
    assert wordadder.get_selected_text(timeout=0.15, poll=0.02) == "слово"


# --- основной словарь (append_main_word) ----------------------------------------


def test_append_main_word(tmp_path: Path) -> None:
    """Допись в словарь Mahou: формат записи, разделитель, lowercase."""
    path = tmp_path / "AS_dict.txt"
    path.write_text("====>привет<====", encoding="utf-8")  # без завершающего \n
    append_main_word(path, "Кю")
    append_main_word(path, "ghbdtn")
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines == ["====>привет<====", "====>кю<====", "====>ghbdtn<===="]
    assert load_word_set(path) == frozenset({"привет", "кю", "ghbdtn"})


# --- сценарий WordAdder ----------------------------------------------------------


class FakeTarget:
    """Заглушка AutoSwitcher: записывает вызовы add_word."""

    def __init__(self, status: str = "added") -> None:
        self.calls: list[str] = []
        self._status = status

    def add_word(self, word: str) -> str:
        self.calls.append(word)
        return self._status


def test_wordadder_flow_added(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Выделено слово + подтверждение → слово уходит в цель, результат в notify."""
    target = FakeTarget()
    adder = WordAdder(target, tmp_path / "AS_dict.txt")
    monkeypatch.setattr(wordadder, "get_selected_text", lambda: "ghbdtn")
    monkeypatch.setattr(wordadder, "confirm_add", lambda word, path: True)
    messages: list[str] = []
    adder.run(notify=messages.append)
    assert target.calls == ["ghbdtn"]
    assert messages == ["Слово «ghbdtn» добавлено в словарь."]


def test_wordadder_flow_nothing_selected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Ничего не выделено → к цели не обращаемся, только сообщение."""
    target = FakeTarget()
    adder = WordAdder(target, tmp_path / "u.txt")
    monkeypatch.setattr(wordadder, "get_selected_text", lambda: None)
    messages: list[str] = []
    adder.run(notify=messages.append)
    assert target.calls == []
    assert messages == ["Ничего не выделено — нечего добавлять."]


def test_wordadder_flow_declined(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Пользователь отказался → слово не добавляется."""
    target = FakeTarget()
    adder = WordAdder(target, tmp_path / "u.txt")
    monkeypatch.setattr(wordadder, "get_selected_text", lambda: "Привет")
    monkeypatch.setattr(wordadder, "confirm_add", lambda word, path: False)
    messages: list[str] = []
    adder.run(notify=messages.append)
    assert target.calls == []
    assert messages == ["Слово «привет» не добавлено."]


def test_wordadder_flow_error(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Ошибка записи → сообщение «не удалось сохранить»."""
    target = FakeTarget(status="error")
    adder = WordAdder(target, tmp_path / "u.txt")
    monkeypatch.setattr(wordadder, "get_selected_text", lambda: "ghbdtn")
    monkeypatch.setattr(wordadder, "confirm_add", lambda word, path: True)
    messages: list[str] = []
    adder.run(notify=messages.append)
    assert messages == ["Не удалось сохранить слово «ghbdtn» — подробности в логе."]


# --- AutoSwitcher.add_word ---------------------------------------------------------


def test_switcher_add_word(tmp_path: Path) -> None:
    """add_word дописывает в основной словарь и обновляет набор движка."""
    dict_path = tmp_path / "AS_dict.txt"
    dict_path.write_text("====>test<====\n", encoding="utf-8")
    switcher = AutoSwitcher(load_word_set(dict_path), dry_run=True, dict_path=dict_path)

    assert switcher.add_word("кю") == "added"
    assert "кю" in switcher._handler._valid  # движок видит слово сразу
    assert load_word_set(dict_path) == frozenset({"test", "кю"})

    assert switcher.add_word("КЮ") == "exists"  # регистр не важен
    assert switcher.add_word("test") == "exists"  # уже в словаре
    assert load_word_set(dict_path) == frozenset({"test", "кю"})  # дубль не дописан

    # Смена словаря подменяет набор слов и путь для будущих записей.
    new_dict = tmp_path / "new.txt"
    new_dict.write_text("====>новое<====\n", encoding="utf-8")
    assert switcher.reload_dict(new_dict) is None
    assert switcher._handler._valid == frozenset({"новое"})
    assert switcher.add_word("ещё") == "added"  # пишется уже в new_dict
    assert load_word_set(new_dict) == frozenset({"новое", "ещё"})


def test_switcher_add_word_without_dict() -> None:
    """Без пути к словарю добавление возвращает 'error'."""
    switcher = AutoSwitcher(VALID, dry_run=True)
    assert switcher.add_word("кю") == "error"
