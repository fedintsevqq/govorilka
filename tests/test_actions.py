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


def test_na_only_introduces_a_due_with_time_words():
    # «взять на себя» и «на русском языке» — не сроки, а «на следующей неделе» и «на понедельник» — сроки
    assert actions._parse_line("Я возьму на себя презентацию") == ("", "Я возьму на себя презентацию", "")
    assert actions._parse_line("подготовить список литературы на русском языке") == (
        "", "подготовить список литературы на русском языке", "")
    assert actions._parse_line("Иван — нарисовать схему на следующей неделе") == ("Иван", "нарисовать схему", "на следующей неделе")
    assert actions._parse_line("Встреча — назначить на понедельник") == ("Встреча", "назначить", "на понедельник")


def test_on_with_number_is_due_again():
    # «на» + дата/время — срок (как до уточнения «на себя»), а «на себя» — по-прежнему текст задачи
    assert actions.extract("### Задачи\n- Сделать презентацию на 20.05\n")[0].due == "на 20.05"
    assert actions.extract("### Задачи\n- Записать встречу в календарь на 15:00\n")[0].due == "на 15:00"
    assert actions.extract("### Задачи\n- Забрать со склада на 3 марта\n")[0].due == "на 3 марта"
    item = actions.extract("### Задачи\n- Возьму на себя презентацию\n")[0]
    assert item.due == "" and item.text == "Возьму на себя презентацию"
    item = actions.extract("### Задачи\n- Список на русском языке\n")[0]
    assert item.due == "" and item.text == "Список на русском языке"


def test_due_after_dash_without_owner():
    # «Что — завтра» и «Что — 25 декабря»: срок после тире отделяется и без исполнителя
    assert actions._parse_line("Подготовить стенды — завтра") == ("", "Подготовить стенды", "завтра")
    assert actions._parse_line("Сдать отчёт — 25 декабря") == ("", "Сдать отчёт", "25 декабря")
    assert actions._parse_line("Сдать отчёт — 20.05.2026") == ("", "Сдать отчёт", "20.05.2026")
    assert actions._parse_line("Сдать отчёт — в конце мая") == ("", "Сдать отчёт", "в конце мая")


def test_markdown_emphasis_does_not_hide_owner_and_due():
    # модели выделяют жирным почти всегда: звёздочки не должны попадать в чек-лист и мешать разбору
    items = actions.extract("### Задачи\n1. **Иван** — подготовить отчёт — до пятницы\n")
    assert [(i.owner, i.text, i.due) for i in items] == [("Иван", "подготовить отчёт", "до пятницы")]
    item = actions.extract("### Задачи\n- Иван — **подготовить** отчёт — **до пятницы**\n")[0]
    assert (item.owner, item.text, item.due) == ("Иван", "подготовить отчёт", "до пятницы")
    assert actions.extract("### Задачи\n- `код` — запустить тесты — завтра\n")[0].text == "код — запустить тесты"


def test_colon_after_owner_is_a_separator():
    # «Маша: прислать смету до 20.05» — так тоже пишут модели
    item = actions.extract("### Задачи\n- **Маша**: прислать смету до 20.05\n")[0]
    assert (item.owner, item.text, item.due) == ("Маша", "прислать смету", "до 20.05")
    item = actions.extract("### Задачи\n- Собеседник 1: позвонить клиенту — завтра\n")[0]
    assert (item.owner, item.text, item.due) == ("Собеседник 1", "позвонить клиенту", "завтра")
    # время с двоеточием — не исполнитель
    assert actions.extract("### Задачи\n- 10:30 созвон с командой\n")[0].owner == ""


def test_bare_due_is_found_without_a_dash_between_text_and_date():
    # срок в конце задачи без предлога и без тире: «созвониться в пятницу», «отчёт завтра»
    assert actions._parse_line("Мария — созвониться в пятницу") == ("Мария", "созвониться", "в пятницу")
    assert actions._parse_line("Иван — отправить отчёт к концу недели") == ("Иван", "отправить отчёт", "к концу недели")
    assert actions._parse_line("Подготовить отчёт завтра") == ("", "Подготовить отчёт", "завтра")
    assert actions._parse_line("Отправить смету 25 декабря") == ("", "Отправить смету", "25 декабря")
    assert actions._parse_line("Сдать отчёт в конце мая") == ("", "Сдать отчёт", "в конце мая")
    assert actions._parse_line("Позвонить клиенту послезавтра") == ("", "Позвонить клиенту", "послезавтра")


def test_tasks_inside_code_fences_are_examples_not_tasks():
    # «- [ ]» внутри ```-блока итогов — пример кода: как задача он попадал в чек-лист,
    # а переключение отметки правило код вместо задачи
    md = "## Задачи\n- [ ] настоящая задача\n```\n- [ ] это код\n```\n- [ ] вторая задача\n"
    items = actions.extract(md)
    assert [item.text for item in items] == ["настоящая задача", "вторая задача"]
    toggled = actions.toggle(md, 1)
    assert "- [ ] настоящая задача" in toggled
    assert "- [x] вторая задача" in toggled
    assert "- [ ] это код" in toggled  # код не тронут


def test_nested_fence_inside_a_longer_fence_does_not_close_it():
    # ограда из четырёх тиков: вложенные три тика — просто строка примера, блок ещё не закрыт
    md = (
        "## Задачи\n"
        "````\n"
        "- [ ] это тоже код\n"
        "```\n"
        "- [ ] код между оградами\n"
        "````\n"
        "- [ ] настоящая задача\n"
    )
    assert [item.text for item in actions.extract(md)] == ["настоящая задача"]


def test_due_with_a_year_is_recognised():
    items = actions.extract("## Задачи\n- [ ] Позвонить до 5 января 2027 года\n- [ ] Сдать отчёт 5 января 2027")
    assert [(item.text, item.due) for item in items] == [("Позвонить", "до 5 января 2027 года"), ("Сдать отчёт", "5 января 2027")]


def test_empty_checkboxes_are_not_tasks():
    items = actions.extract("## Задачи\n- [ ]\n- [x]\n- [ ] Настоящая задача")
    assert [item.text for item in items] == ["Настоящая задача"]


def test_ownerless_item_with_dash_due_is_not_lost():
    # «Позвонить — до пятницы» без исполнителя: раньше пункт исчезал целиком — срок без текста «не бывает»
    (item,) = actions.extract("### Задачи\n\n- [ ] Позвонить — до пятницы\n")
    assert item.text == "Позвонить" and item.due == "до пятницы" and item.done is False
    # и круговой путь через to_markdown (без владельца) не должен терять пункт
    (back,) = actions.extract(actions.to_markdown([item]))
    assert back.text == "Позвонить" and back.due == "до пятницы"


def test_toggle_survives_garbage_inputs():
    # индекс/текст мусором: текст без изменений, а не TypeError посреди итогов
    from govorilka import actions

    assert actions.toggle("текст [ ] задача", None) == "текст [ ] задача"
    assert actions.toggle("текст [ ] задача", "0") == "текст [ ] задача"
    assert actions.toggle(None, 0) is None
    assert actions.toggle_inplace("текст [ ] задача", None, 0) == []


def test_extract_and_to_markdown_survive_garbage():
    # итоги мусором: задач нет, а не AttributeError на splitlines
    assert actions.extract(None) == []
    assert actions.extract(123) == []
    assert actions.extract([]) == []
    # пункты мусором: заголовок по умолчанию, битые пункты пропущены, заголовок мусором — обычный
    assert actions.to_markdown(None) == "### Задачи\n"
    assert actions.to_markdown("строка") == "### Задачи\n"
    assert actions.to_markdown([object()], 123) == "### Задачи\n"
    assert actions.to_markdown([actions.ActionItem("дело", "", "", False, 0)], None) == "### Задачи\n- [ ] дело\n"


def test_due_moment_relative_days_and_weekdays():
    from datetime import date

    from govorilka.actions import due_moment

    saturday = date(2026, 12, 19)
    assert due_moment("завтра", saturday).date() == date(2026, 12, 20)
    assert due_moment("послезавтра", saturday).date() == date(2026, 12, 21)
    assert due_moment("сегодня", saturday).date() == saturday
    assert due_moment("до пятницы", saturday).date() == date(2026, 12, 25)
    assert due_moment("в субботу", saturday).date() == saturday  # день назван — сегодня и срок
    assert due_moment("к среде", saturday).date() == date(2026, 12, 23)
    assert due_moment("до пятницы", saturday).hour == 10  # час не назван — встреча-напоминание утром


def test_due_moment_explicit_dates_times_and_weeks():
    from datetime import date

    from govorilka.actions import due_moment

    saturday = date(2026, 12, 19)
    assert due_moment("25 декабря", saturday).date() == date(2026, 12, 25)
    assert due_moment("к 3 марта", saturday).date() == date(2027, 3, 3)  # прошло — следующий год
    assert due_moment("20.05.2027", saturday).date() == date(2027, 5, 20)
    assert due_moment("20.05", saturday).date() == date(2027, 5, 20)
    friday = due_moment("к пятнице 17:30", saturday)
    assert (friday.date(), friday.hour, friday.minute) == (date(2026, 12, 25), 17, 30)
    assert due_moment("на следующей неделе", saturday).date() == date(2026, 12, 21)
    assert due_moment("в конце мая", saturday).date() == date(2027, 5, 31)


def test_due_moment_unparseable_is_none():
    from datetime import date

    from govorilka.actions import due_moment

    saturday = date(2026, 12, 19)
    assert due_moment("скоро", saturday) is None
    assert due_moment("", saturday) is None
    assert due_moment("когда-нибудь", saturday) is None
    assert due_moment(None, saturday) is None
    assert due_moment("31.02", saturday) is None  # несуществующая дата — не событие, а отказ
