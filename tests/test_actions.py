"""Пункты-действия из итогов: разбор разделов, отметки «сделано», выгрузка чек-листа."""

from __future__ import annotations

from govorilka import actions

GENERAL = """### Кратко
Говорили о релизе.

### Задачи
- Иван — подготовить стенды — до пятницы
- Я — выслать клиенту счёт
- Собрать обратную связь от поддержки

### Открытые вопросы
- Когда переезжать на новый сервер
"""

STANDUP = """### Сделано
- Починил сборку

### Планы
- Мария — дописать документацию — к 3 марта
- Закрыть баг с выгрузкой
"""


def test_extract_reads_owner_text_and_due():
    items = actions.extract(GENERAL)
    assert [(i.owner, i.text, i.due, i.done) for i in items] == [
        ("Иван", "подготовить стенды", "до пятницы", False),
        ("Я", "выслать клиенту счёт", "", False),
        ("", "Собрать обратную связь от поддержки", "", False),
    ]


def test_extract_finds_tasks_in_standup_and_client_sections():
    assert actions.extract(STANDUP) == [
        actions.ActionItem("дописать документацию", "Мария", "к 3 марта", False, 4),
        actions.ActionItem("Закрыть баг с выгрузкой", "", "", False, 5),
    ]
    client = "### Следующие шаги\n- Я — прислать демо — до вторника\n"
    items = actions.extract(client)
    assert len(items) == 1 and items[0].owner == "Я" and items[0].due == "до вторника"


def test_open_questions_are_not_tasks():
    assert len(actions.extract(GENERAL)) == 3  # вопрос из «Открытых вопросов» не попал


def test_toggle_marks_done_and_back():
    done = actions.toggle(GENERAL, 0)
    assert actions.extract(done)[0].done is True
    assert actions.extract(done)[1].done is False
    back = actions.toggle(done, 0)
    assert actions.extract(back)[0].done is False
    assert "- Иван — подготовить стенды" in back  # текст пункта сохранился


def test_toggle_bad_index_returns_summary_unchanged():
    assert actions.toggle(GENERAL, 99) == GENERAL


def test_toggle_inplace_keeps_count():
    items = actions.extract(GENERAL)
    updated = actions.toggle_inplace(GENERAL, items, 1)
    assert len(updated) == 3 and updated[1].done and not updated[0].done


def test_due_without_preposition_in_three_part_format():
    items = actions.extract("### Задачи\n- Аня — прислать смету — завтра\n- Борис — отчёт — 25 декабря\n- Витя — сдать отчёт — в конце мая\n")
    assert [(i.owner, i.text, i.due) for i in items] == [
        ("Аня", "прислать смету", "завтра"),
        ("Борис", "отчёт", "25 декабря"),
        ("Витя", "сдать отчёт", "в конце мая"),
    ]
    # продолжение задачи третьей частью — это не срок
    (item,) = actions.extract("### Задачи\n- Аня — презентация — и показать Ивану\n")
    assert item.due == "" and item.text == "презентация — и показать Ивану"


def test_to_markdown_exports_checklist():
    items = actions.extract(actions.toggle(GENERAL, 0))
    text = actions.to_markdown(items)
    assert text.startswith("### Задачи\n")
    assert "- [x] Иван — подготовить стенды — до пятницы" in text
    assert "- [ ] Я — выслать клиенту счёт" in text

def test_relative_due_dates_without_preposition():
    for text, due in [
        ("Аня — смета — в ближайшие дни", "в ближайшие дни"),
        ("Иван — отчёт — на днях", "на днях"),
        ("Аня — смета — в течение недели", "в течение недели"),
        ("Витя — отчёт — скоро", "скоро"),
        ("Аня — смета — на этой неделе", "на этой неделе"),
        ("Аня — смета — в следующем месяце", "в следующем месяце"),
    ]:
        owner, body, got = actions._parse_line(text)
        assert got == due, text
        assert owner and body, text


def test_toggle_keeps_every_other_byte_of_the_file():
    # перевод строки в конце файла и пустые строки — часть Markdown, переключатель их не трогает
    text = "### Задачи\n- Я — выслать счёт\n- Иван — стенды\n\nХвост файла.\n"
    out = actions.toggle(text, 0)
    assert out.endswith("Хвост файла.\n")
    assert out == "### Задачи\n- [x] Я — выслать счёт\n- Иван — стенды\n\nХвост файла.\n"
    assert actions.toggle(out, 0) == text


def test_numbered_speaker_is_a_valid_owner():
    # итоги подписывают голоса «Собеседник 1», «Собеседник 2» — они же исполнители в чек-листе
    items = actions.extract("### Задачи\n- Собеседник 1 — позвонить клиенту — завтра\n- Собеседник 2 — смета\n")
    assert [(i.owner, i.text, i.due) for i in items] == [
        ("Собеседник 1", "позвонить клиенту", "завтра"),
        ("Собеседник 2", "смета", ""),
    ]
