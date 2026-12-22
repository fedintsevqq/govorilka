"""Участники созвона из окна приложения: разбор строк окна (Zoom, Телемост) и выбор платформы чтения."""

import pytest

from govorilka import windownames


def test_non_string_lines_are_skipped_not_fatal():
    # мусорная строка окна (None, число, байты) не должна ронять чтение участников
    assert windownames.parse_names([None, 42, b"Anna", "Анна Орлова"]) == ["Анна Орлова"]  # type: ignore[list-item]


def test_interface_labels_and_counters_are_not_names():
    lines = [
        "Участники (3)", "Пригласить", "Все", "Молчать", "Поднять руку", "0:42", "Чат",
        "Аня Орлова", "Борис Ким", "Иван Иванов (Организатор)", "Аня Орлова", "Начать",
    ]
    assert windownames.parse_names(lines) == ["Аня Орлова", "Борис Ким", "Иван Иванов"]


def test_single_names_are_taken_when_the_window_has_no_full_ones():
    assert windownames.parse_names(["Начать", "Аня", "Борис"]) == ["Аня", "Борис"]


def test_full_names_win_over_single_words():
    # полные имена надёжнее: одиночное слово среди них — почти наверняка кнопка
    assert windownames.parse_names(["Аня Орлова", "Маша"]) == ["Аня Орлова"]


def test_junk_lines_are_dropped():
    lines = ["12:34", "Встреча планёрка 2026", "@user", "A_B", "Запись идет", "Иван Иванов", "x", ""]
    assert windownames.parse_names(lines) == ["Иван Иванов"]


def test_order_of_appearance_is_kept():
    assert windownames.parse_names(["Борис Ким", "Аня Орлова", "Борис Ким"]) == ["Борис Ким", "Аня Орлова"]


def test_read_is_silent_where_it_is_not_supported(monkeypatch):
    monkeypatch.setattr(windownames.sys, "platform", "linux")
    assert windownames.read() == ("", [])


def test_mac_read_takes_names_from_the_meeting_app(monkeypatch):
    from govorilka import mac_ax

    monkeypatch.setattr(mac_ax, "running_apps", lambda: [(1, "zoom.us"), (2, "Safari")])
    monkeypatch.setattr(
        mac_ax, "window_lines",
        lambda pid, budget_s=4.0: ["Участники", "Аня Орлова", "Борис Ким"] if pid == 1 else ["Что-то"],
    )
    assert windownames._mac_read(4.0) == ("zoom.us", ["Аня Орлова", "Борис Ким"])


def test_mac_read_without_accessibility_permission_gives_up_quietly(monkeypatch):
    from govorilka import mac_ax

    monkeypatch.setattr(mac_ax, "running_apps", lambda: [(1, "zoom.us")])

    def deny(pid, budget_s=4.0):
        raise mac_ax.NotTrustedError("нет «Универсального доступа»")

    monkeypatch.setattr(mac_ax, "window_lines", deny)
    assert windownames._mac_read(4.0) == ("", [])


def test_windows_read_silently_gives_up_without_ui_automation(monkeypatch):
    monkeypatch.setattr(windownames.sys, "platform", "win32")
    assert windownames.read() == ("", [])  # без comtypes или без Windows — просто пусто, без ошибок


def test_parse_names_survives_none_input():
    # None вместо списка окон — пустой список, а не TypeError
    assert windownames.parse_names(None) == []
