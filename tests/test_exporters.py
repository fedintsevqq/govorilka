"""Этап 2: экспорт задач — .ics (RFC 5545) и текст для трекера (YouTrack/Jira)."""
from __future__ import annotations

from datetime import date, datetime, timezone

from govorilka import exporters
from govorilka.actions import ActionItem, due_moment


def item(text="Отправить отчёт", owner="Я", due="", done=False):
    return ActionItem(text=text, owner=owner, due=due, done=done, line=1)


def unfold(ics: str) -> str:
    """RFC 5545: разворот свёрнутых строк (CRLF + пробел)."""
    return ics.replace("\r\n ", "").replace("\r\n", "\n")


def test_ics_structure_and_fields():
    today = date(2026, 1, 12)  # понедельник
    ics = exporters.tasks_to_ics(
        [item(due="до пятницы")], title="Планёрка", uid_seed="call-1",
        today=today, now=datetime(2026, 1, 12, 9, 0, tzinfo=timezone.utc),
    )
    text = unfold(ics)
    assert text.startswith("BEGIN:VCALENDAR\n"), text[:200]
    assert "VERSION:2.0" in text and "PRODID:" in text
    assert "BEGIN:VTODO" in text and "END:VTODO" in text
    assert "UID:govorilka-task-" in text
    assert "DTSTAMP:20260112T090000Z" in text
    assert "STATUS:NEEDS-ACTION" in text
    assert "SUMMARY:Отправить отчёт" in text
    assert text.rstrip().endswith("END:VCALENDAR")
    # срок из текста задачи — тот же момент, что считает actions.due_moment
    expected = due_moment("до пятницы", today).astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    assert f"DUE:{expected}" in text


def test_ics_no_due_defaults_next_business_day_10am():
    friday = date(2026, 1, 16)
    ics = exporters.tasks_to_ics([item()], today=friday, now=datetime(2026, 1, 16, tzinfo=timezone.utc))
    text = unfold(ics)
    # пятница → следующий рабочий день — понедельник 19.01, 10:00 по местному, в UTC может сдвинуться
    assert "20260119T" in text
    assert exporters.next_business_day(friday).weekday() == 0  # понедельник


def test_ics_escaping_and_folding():
    nasty = item(text="Отчёт; правки, v2 \\ финал\nвторая строка", owner="Я, главбух", due="20.05")
    ics = exporters.tasks_to_ics([nasty], today=date(2026, 1, 12), now=datetime(2026, 1, 12, tzinfo=timezone.utc))
    # каждая физическая строка — не длиннее 75 октетов (RFC 5545 §3.1)
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75, line
    text = unfold(ics)
    assert "Отчёт\\; правки\\, v2 \\\\ финал\\nвторая строка" in text  # экранирование ; , \\ и перевода строки
    assert "\nвторая строка" not in text.replace("\\nвторая строка", "")  # голый перевод строки не прорвался


def test_ics_long_lines_fold_and_unfold_roundtrip():
    long_text = "Подготовить длинный отчёт по результатам длинного созвона " * 4
    ics = exporters.tasks_to_ics([item(text=long_text)], today=date(2026, 1, 12),
                                 now=datetime(2026, 1, 12, tzinfo=timezone.utc))
    for line in ics.split("\r\n"):
        assert len(line.encode("utf-8")) <= 75, line
    assert long_text.strip() in unfold(ics)


def test_ics_done_item_completed_and_uid_stable():
    items = [item(done=True), item(text="Другая задача ")]
    kwargs = dict(today=date(2026, 1, 12), now=datetime(2026, 1, 12, tzinfo=timezone.utc), uid_seed="s")
    first = exporters.tasks_to_ics(items, **kwargs)
    second = exporters.tasks_to_ics(items, **kwargs)
    assert first == second  # детерминированно: повторный экспорт не плодит дублей в календаре
    text = unfold(first)
    assert "STATUS:COMPLETED" in text and "STATUS:NEEDS-ACTION" in text
    uids = [line for line in text.splitlines() if line.startswith("UID:")]
    assert len(uids) == 2 and uids[0] != uids[1]


def test_ics_garbage_items_skipped():
    assert "BEGIN:VTODO" not in exporters.tasks_to_ics([None, "строка", object()], today=date(2026, 1, 12))
    assert "BEGIN:VTODO" not in exporters.tasks_to_ics([], today=date(2026, 1, 12))
    assert "BEGIN:VTODO" not in exporters.tasks_to_ics(None, today=date(2026, 1, 12))


def test_tracker_markdown_open_only_with_context():
    items = [item(text="Отправить отчёт", owner="Анна", due="до пятницы"),
             item(text="Уже сделано", owner="Я", done=True)]
    text = exporters.tracker_text(items, heading="Планёрка 12.01.2026",
                                  protocol="2026-01-12_10-00.md")
    assert "Планёрка 12.01.2026" in text
    assert "2026-01-12_10-00.md" in text  # ссылка на протокол рядом с задачами
    assert "- [ ] Анна — Отправить отчёт — до пятницы" in text
    assert "Уже сделано" not in text  # выполненные в трекер не едут


def test_tracker_wiki_style_and_empty():
    items = [item(text="Позвонить клиенту", owner="")]
    wiki = exporters.tracker_text(items, style="wiki")
    assert "* Позвонить клиенту" in wiki
    assert exporters.tracker_text([]) == ""  # пустой список — пустой текст, а не заголовок ни о чём
    assert exporters.tracker_text(None) == ""
