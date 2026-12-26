"""Экспорт задач из итогов созвона наружу: календарь (.ics) и трекер (YouTrack/Jira) (этап 2).

Задачи берутся из чек-листа итогов (govorilka/actions.py) — парсер понимает разделы
всех шаблонов («Задачи», «Планы», «Договорённости», «Следующие шаги»), поэтому экспорт
работает из любого шаблона. Файл .ics — валидный RFC 5545: по одному VTODO на задачу,
экранирование и сворачивание строк — как у CalDAV-отправки (govorilka/caldav.py).
Мусор в пунктах молча пропускается: битая строка итогов не должна ронять экспорт.
"""

from __future__ import annotations

import hashlib
from datetime import date, datetime, time, timedelta, timezone

from govorilka import actions
from govorilka.caldav import _fold_line

__all__ = ["next_business_day", "tasks_to_ics", "tracker_text"]


def next_business_day(today: date) -> date:
    """Следующий рабочий день после today (пн–пт); битая дата — ближайший будний от сегодня."""
    if not isinstance(today, date):
        today = date.today()
    day = today + timedelta(days=1)
    while day.weekday() >= 5:  # 5 — суббота, 6 — воскресенье
        day += timedelta(days=1)
    return day


def _escape(text: object) -> str:
    """Экранирование текста ICS (RFC 5545 §3.3.11): \\ ; , и переводы строки."""
    if not isinstance(text, str):
        text = "" if text is None else str(text)
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\r", "\\n")
        .replace("\n", "\\n")
    )


def _stamp(moment: datetime) -> str:
    """Момент — в UTC-штамп RFC 5545; наивное время считаем местным, как и весь остальной код."""
    try:
        aware = moment if moment.tzinfo is not None else moment.astimezone()
        return aware.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    except (OverflowError, ValueError, OSError):
        return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _due_moment(item: actions.ActionItem, today: date) -> datetime:
    """Срок задачи: разобранный из текста или следующий рабочий день в 10:00 (правило этапа 2)."""
    moment = actions.due_moment(item.due, today) if isinstance(item.due, str) else None
    if moment is not None:
        return moment
    return datetime.combine(next_business_day(today), time(10, 0))


def _uid(item: actions.ActionItem, seed: str) -> str:
    """Детерминированный UID задачи: повторный экспорт того же пункта — тот же UID, без дублей."""
    digest = hashlib.sha256(
        f"{seed}|{item.owner}|{item.text}|{item.due}".encode("utf-8", "replace")
    ).hexdigest()[:16]
    return f"govorilka-task-{digest}"


def tasks_to_ics(items: object, *, title: str = "", context: str = "", uid_seed: str = "",
                 today: date | None = None, now: datetime | None = None) -> str:
    """Задачи — в календарный файл .ics: по одному VTODO на пункт чек-листа.

    Срок — разобранный из текста задачи (actions.due_moment); не разобрался или не назван —
    следующий рабочий день, 10:00. Выполненные уходят STATUS:COMPLETED, остальные —
    NEEDS-ACTION. UID детерминирован от uid_seed (созвон) и текста пункта.
    """
    if not isinstance(today, date):
        today = date.today()
    if not isinstance(now, datetime):
        now = datetime.now(timezone.utc)
    stamp = _stamp(now)
    seed = uid_seed if isinstance(uid_seed, str) else ""
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Govorilka//Tasks//RU",
    ]
    for item in items if isinstance(items, (list, tuple)) else []:
        if not isinstance(item, actions.ActionItem):
            continue  # пункт мусором в календарь не попадёт
        owner = item.owner.strip() if isinstance(item.owner, str) else ""
        text_value = item.text.strip() if isinstance(item.text, str) else ""
        if not text_value:
            continue
        summary = f"{owner}: {text_value}" if owner and owner.casefold() != "я" else text_value
        due_text = item.due.strip() if isinstance(item.due, str) else ""
        notes = context.strip() if isinstance(context, str) else ""
        if due_text:
            notes = f"{notes}\nСрок: {due_text}" if notes else f"Срок: {due_text}"
        lines += [
            "BEGIN:VTODO",
            f"UID:{_uid(item, seed)}",
            f"DTSTAMP:{stamp}",
            f"DUE:{_stamp(_due_moment(item, today))}",
            f"STATUS:{'COMPLETED' if item.done else 'NEEDS-ACTION'}",
            f"SUMMARY:{_escape(summary)}",
        ]
        if notes:
            lines.append(f"DESCRIPTION:{_escape(notes)}")
        if isinstance(title, str) and title.strip():
            lines.append(f"CATEGORIES:{_escape(title.strip()[:100])}")
        lines.append("END:VTODO")
    lines.append("END:VCALENDAR")
    folded: list[str] = []
    for line in lines:
        folded += _fold_line(line)
    return "\r\n".join(folded) + "\r\n"


def tracker_text(items: object, *, heading: str = "", protocol: str = "", style: str = "markdown") -> str:
    """Невыполненные задачи — списком для трекера (YouTrack/Jira): Markdown или Wiki.

    Заголовок и ссылка на протокол созвона идут первыми строками — задачам в трекере
    нужен контекст, а не голый список. Выполненные не включаются; пустой список — пустой текст.
    """
    open_items = [item for item in (items if isinstance(items, (list, tuple)) else [])
                  if isinstance(item, actions.ActionItem) and not item.done
                  and isinstance(item.text, str) and item.text.strip()]
    if not open_items:
        return ""
    wiki = style == "wiki"
    lines: list[str] = []
    head = heading.strip() if isinstance(heading, str) else ""
    if head:
        lines.append(f"Задачи по итогам: {head}")
        lines.append("")
    for item in open_items:
        owner = item.owner.strip() if isinstance(item.owner, str) else ""
        due = item.due.strip() if isinstance(item.due, str) else ""
        who = f"{owner} — " if owner else ""
        when = f" — {due}" if due else ""
        if wiki:
            lines.append(f"* {who}{item.text.strip()}{when}")
        else:
            lines.append(f"- [ ] {who}{item.text.strip()}{when}")
    ref = protocol.strip() if isinstance(protocol, str) else ""
    if ref:
        lines.append("")
        lines.append(f"Протокол: {ref}")
    return "\n".join(lines) + "\n"
