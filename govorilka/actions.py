"""Пункты-действия из итогов: кто что обещал и к какому сроку.

Итоги пишутся в Markdown, и разделы с задачами («Задачи», «Договорённости», «Следующие шаги», «Планы»)
содержат строки вида «Кто — что сделать — срок». Этот модуль превращает их в чек-лист: что, кто, к когда
и сделано ли. Отметки «сделано» хранятся прямо в Markdown («- [x] …»), поэтому переживают перезапуск
и выгружаются вместе с итогами.
"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

# разделы итогов, в которых живут задачи (все шаблоны summary.py)
TASK_HEADINGS = ("задачи", "договорённости", "следующие шаги", "планы")

_HEADING = re.compile(r"^#{2,4}\s+(.+?)\s*$")
_BULLET = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s*)?(.*\S)\s*$")
_MARKUP = re.compile(r"\*\*|__|`")  # звёздочки и подчёркивания выделения Markdown


def _plain_markdown(text: str) -> str:
    """Снять выделение Markdown: «**Иван** — отчёт — **до пятницы**» → «Иван — отчёт — до пятницы».

    Иначе в чек-листе видны звёздочки, а исполнитель и срок не распознаются: модель выделяет их почти всегда.
    """
    return _MARKUP.sub("", text).strip()


_DONE_BOX = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s*\[[xX]\]\s*")
_ANY_BOX = re.compile(r"^(\s*(?:[-*+]|\d+[.)])\s*)\[[ xX]\]\s*")  # любой маркер и любой чекбокс

# часть строки похожа на срок: «до пятницы», «к 3 марта», «на следующей неделе», «к 20.05»
_NUM = r"\d+(?:[.,:]\d+)*(?:\s*[а-яё]+)?(?:\s+\d{4}(?:\s+года)?)?"  # «3 марта 2027 года», «20.05», «17:30»
_WORD = r"[а-яё]+(?:\s+[а-яё]+){0,2}(?:\s+\d{4}(?:\s+года)?)?"  # «следующей неделе», «конце мая 2026 года»
_DUE = re.compile(
    # срок — в конце строки (можно перед точкой или запятой): иначе «до пятницы подготовить стенды»
    # съедало бы весь хвост вместе с текстом задачи, и «что» осталось бы пустым
    rf"(?:^|\s)(?:до|к|к\s+концу)\s+(?:{_NUM}|{_WORD})(?=\s*[,.—–]?\s*$|\s+[—–-]\s+)",
    re.IGNORECASE,
)
# «на» ведёт срок с датой, временем или временными словами («на следующей неделе», «на понедельник»,
# «на 20.05», «на 15:00»): иначе «возьму на себя презентацию» или «список на русском языке» принимались бы за срок
_DUE_ON = re.compile(
    r"(?:^|\s)на\s+(?:(?:этой|следующей|будущей|прошлой)\s+)?(?:днях|неделе|выходных"
    r"|понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье"
    rf"|(?:{_NUM}))"
    r"(?=\s*[,.—–]?\s*$|\s+[—–-]\s+)",
    re.IGNORECASE,
)
# срок без предлога в третьей части формата «Кто — что — срок»: «завтра», «в пятницу», «25 декабря», «в конце мая»
_MONTHS = "января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря"
_DAYS = "понедельник|вторник|сред[уа]|четверг|пятниц[уа]|суббот[уа]|воскресенье"
_WHEN = re.compile(
    rf"^(?:завтра|сегодня|послезавтра|скоро|на\s+днях"
    rf"|(?:в|во)\s+(?:(?:ближайш\w+|следующ\w+)\s+)?(?:{_DAYS}|конце|начале|середине)(?:\s+(?:{_MONTHS}|\d{{4}}))?"
    rf"|(?:в|во)\s+(?:ближайшие\s+(?:дни|недели|месяц)|течение\s+(?:недели|двух\s+недель|месяца)|(?:этом|следующем|будущем)\s+месяце)"
    rf"|на\s+(?:этой|следующей|будущей)\s+неделе"
    rf"|\d{{1,2}}\s+(?:{_MONTHS})(?:\s+\d{{4}}(?:\s+года)?)?"
    rf"|\d{{1,2}}[./-]\d{{1,2}}(?:[./-]\d{{2,4}})?)$",
    re.IGNORECASE,
)

# тот же срок в хвосте строки без начального якоря: «созвониться в пятницу», «отчёт завтра»
_WHEN_TAIL = re.compile(rf"(?:^|\s)({_WHEN.pattern[1:-1]})(?=\s*[,.]?\s*$)", re.IGNORECASE)


def _trailing_when(text: str) -> "re.Match[str] | None":
    return _WHEN_TAIL.search(text)


# часть строки похожа на имя исполнителя: «Я», «Иван», «Мария Петрова», «кто-то». Не больше двух слов:
# три слова с заглавных — скорее всего начало фразы («Сдать Отчёт Ивану»), а не имя
_OWNER = re.compile(
    r"^(?:[А-ЯЁA-Z][а-яёa-z]*(?:\s+[А-ЯЁA-Z][а-яёa-z]*)?|(?i:я|мы|он|она|они|кто-то|собеседник\s+\d+))$"
)  # «Собеседник 1» — исполнитель ровно так, как его подписала Говорилка

# разделители «кто — что — срок»
_SEP = re.compile(r"\s+[—–-]\s+")


@dataclass(frozen=True)
class ActionItem:
    """Одно обещание или поручение из итогов."""

    text: str  # что сделать
    owner: str  # кто взялся («Я», имя; пусто — не назвали)
    due: str  # срок (пусто — не назвали)
    done: bool  # отмечено как сделанное
    line: int  # строка в Markdown с этим пунктом


def _is_task_heading(title: str) -> bool:
    name = title.strip().lower().rstrip(":")
    return any(name.startswith(heading) for heading in TASK_HEADINGS)


def _due_at(text: str) -> "re.Match[str] | None":
    matches = [m for m in (_DUE.search(text), _DUE_ON.search(text)) if m]
    return min(matches, key=lambda m: m.start()) if matches else None


def _parse_line(text: str) -> tuple[str, str, str]:
    """«Кто — что — срок» → (кто, что, срок). Не разобралось — всё уходит в «что»."""
    head, colon, tail = text.partition(":")
    if colon and tail.strip() and _OWNER.match(head.strip()):
        # «Маша: прислать смету до 20.05» — исполнитель перед двоеточием, как пишут модели
        owner, body, due = _parse_line(tail.strip())
        return head.strip(), body, due
    parts = [p.strip(" .,:") for p in _SEP.split(text) if p.strip(" .,:")]
    if len(parts) >= 3 and _OWNER.match(parts[0]):
        # третья часть формата и есть срок: с предлогом («до пятницы») или сама по себе («завтра»)
        due = parts[-1] if _due_at(f" {parts[-1]}") or _WHEN.match(parts[-1]) else ""
        body = " — ".join(parts[1:-1] if due else parts[1:])
        return parts[0], body, due
    if len(parts) == 2 and _OWNER.match(parts[0]):
        match = _due_at(parts[1])
        if match and not _due_at(parts[0]):
            head = parts[1][: match.start()].strip(" ,—–-")
            if head:
                return parts[0], head, parts[1][match.start() :].strip(" ,.")  # «Иван — подготовить стенды до пятницы»
            return "", parts[0], parts[1]  # «Позвонить — до пятницы»: это текст задачи со сроком, а не исполнитель — терять пункт нельзя
        when = _trailing_when(parts[1])
        if when and when.start() > 0:
            head = parts[1][: when.start()].strip(" ,—–-")
            if head:
                return parts[0], head, when.group(1).strip(" ,.")  # «Мария — созвониться в пятницу»
        return parts[0], parts[1], ""
    due = ""
    body = text.strip()
    parts = [p.strip(" .,:") for p in _SEP.split(body) if p.strip(" .,:")]
    if len(parts) >= 2 and (_due_at(parts[-1]) or _WHEN.match(parts[-1])):
        return "", " — ".join(parts[:-1]), parts[-1]  # «Что — завтра», «код — тесты — завтра»: срок отделён тире
    match = _due_at(body)
    if match and match.start() > 0:
        head, tail = body[: match.start()].rstrip(" ,—–-"), body[match.start():].strip(" ,.")
        if head:
            return "", head, tail
    when = _trailing_when(body)
    if when and when.start() > 0:
        head = body[: when.start()].strip(" ,—–-")
        if head:
            return "", head, when.group(1).strip(" ,.")  # «Подготовить отчёт завтра»
    return "", body, ""


def _fence_marker(line: str) -> str | None:
    """Маркер ограды блока кода (серия тиков или тильд в начале строки) с её длиной.

    Длина важна: ограда из четырёх тиков закрывается только четырьмя и больше, вложенные
    три тика внутри неё — просто строка примера (правило CommonMark), а не конец блока.
    """
    stripped = line.strip()
    if not stripped or stripped[0] not in ("`", "~"):
        return None
    marker = stripped[0] * (len(stripped) - len(stripped.lstrip(stripped[0])))
    return marker if len(marker) >= 3 else None


def extract(summary: str) -> list[ActionItem]:
    """Пункты-действия из Markdown итогов: строки разделов с задачами."""
    if not isinstance(summary, str):
        return []  # итоги мусором: задач нет, а не AttributeError на splitlines
    items: list[ActionItem] = []
    in_tasks = False
    fence: str | None = None
    for number, line in enumerate(summary.splitlines()):
        marker = _fence_marker(line)
        if fence:
            if marker and marker[0] == fence[0] and len(marker) >= len(fence):
                fence = None  # закрыла ограда той же длины или длиннее; вложенная короче — строка примера
            continue  # внутри ```-блока «- [ ]» — пример кода, а не задача рабочего созвона
        if marker:
            fence = marker
            continue
        heading = _HEADING.match(line)
        if heading:
            in_tasks = _is_task_heading(heading.group(1))
            continue
        if not in_tasks:
            continue
        bullet = _BULLET.match(line)
        if not bullet:
            continue
        done = bool(_DONE_BOX.match(line))
        owner, body, due = _parse_line(_plain_markdown(bullet.group(1)))
        cleaned = body.strip("—–- \t")
        if cleaned and cleaned not in ("[ ]", "[x]", "[X]"):  # «— —» и пустой чекбокс «- [ ]» — не задачи
            items.append(ActionItem(body, owner, due, done, number))
    return items


_MONTHS_BY_NAME = {
    "января": 1, "январь": 1, "февраля": 2, "февраль": 2, "марта": 3, "март": 3,
    "апреля": 4, "апрель": 4, "мая": 5, "май": 5, "июня": 6, "июнь": 6,
    "июля": 7, "июль": 7, "августа": 8, "август": 8, "сентября": 9, "сентябрь": 9,
    "октября": 10, "октябрь": 10, "ноября": 11, "ноябрь": 11, "декабря": 12, "декабрь": 12,
}
_WEEKDAY_STEMS = (
    ("понедельн", 0), ("вторник", 1), ("сред", 2), ("четверг", 3),
    ("пятниц", 4), ("суббот", 5), ("воскресень", 6),
)
_DATE_NUM = re.compile(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{2,4}))?\b")
_DATE_WORD = re.compile(r"\b(\d{1,2})\s+([а-яё]+)(?:\s+(\d{4}))?")
_CLOCK = re.compile(r"\b(\d{1,2}):(\d{2})\b")


def _roll_year(day: date, today: date, explicit_year: bool) -> date:
    """Год не назван, а дата уже прошла — срок на следующий год, а не в прошлое."""
    if explicit_year or day >= today:
        return day
    try:
        return day.replace(year=day.year + 1)
    except ValueError:  # 29 февраля в невисокосном году
        return day.replace(year=day.year + 1, day=28)


def due_moment(due: str, today: date) -> datetime | None:
    """Текстовый срок задачи («до пятницы», «к 3 марта», «20.05») — в конкретный момент.

    Время без явного часа — 10:00 (встреча-напоминание в день срока); упомянутый час берётся как есть.
    Неразборчивый срок — None: вызывающий честно говорит человеку, а не ставит событие «куда-нибудь».
    """
    if not isinstance(due, str) or not isinstance(today, date):
        return None
    text = due.strip().lower().replace("ё", "е")
    if not text:
        return None
    hour, minute = 10, 0
    clock = _CLOCK.search(text)
    if clock and int(clock.group(1)) < 24 and int(clock.group(2)) < 60:
        hour, minute = int(clock.group(1)), int(clock.group(2))
    day: date | None = None
    if "послезавтра" in text:
        day = today + timedelta(days=2)
    elif "завтра" in text:
        day = today + timedelta(days=1)
    elif "сегодня" in text:
        day = today
    else:
        numeric = _DATE_NUM.search(text)
        wordy = _DATE_WORD.search(text) if numeric is None else None
        if numeric:
            dnum, mnum, yraw = int(numeric.group(1)), int(numeric.group(2)), numeric.group(3)
            year = int(yraw) if yraw else today.year
            if yraw and len(yraw) == 2:
                year += 2000
            try:
                day = _roll_year(date(year, mnum, dnum), today, yraw is not None)
            except ValueError:
                return None
        elif wordy and wordy.group(2) in _MONTHS_BY_NAME:
            yraw = wordy.group(3)
            year = int(yraw) if yraw else today.year
            try:
                base = date(year, _MONTHS_BY_NAME[wordy.group(2)], int(wordy.group(1)))
            except ValueError:
                return None
            if "конц" in text:  # «в конце мая» — последний день месяца, а не названное число
                base = date(year, base.month, monthrange(year, base.month)[1])
            day = _roll_year(base, today, yraw is not None)
        elif "конц" in text or "начал" in text:
            month_name = next((name for name in _MONTHS_BY_NAME if name in text), None)
            if month_name:
                month = _MONTHS_BY_NAME[month_name]
                base = date(today.year, month, monthrange(today.year, month)[1] if "конц" in text else 1)
                day = _roll_year(base, today, False)
        if day is None:
            for stem, weekday in _WEEKDAY_STEMS:
                if any(token.startswith(stem) for token in re.findall(r"[а-яё]+", text)):
                    delta = (weekday - today.weekday()) % 7
                    if delta == 0 and "следующ" in text:
                        delta = 7
                    day = today + timedelta(days=delta)
                    break
        if day is None and "недел" in text:
            to_monday = (7 - today.weekday()) % 7 or 7  # понедельник следующей недели
            day = today + timedelta(days=to_monday if "следующ" in text else to_monday - 7)
            if day < today:
                day = today
    if day is None:
        return None
    return datetime.combine(day, datetime.min.time()).replace(hour=hour, minute=minute).astimezone()


def toggle(summary: str, index: int) -> str:
    """Переключает отметку «сделано» пункта index и возвращает новый Markdown."""
    if not isinstance(summary, str) or isinstance(index, bool) or not isinstance(index, int):
        return summary  # текст/индекс мусором: без изменений, а не TypeError на сравнении с границами
    items = extract(summary)
    if not 0 <= index < len(items):
        return summary
    target = items[index]
    lines = summary.splitlines(keepends=True)  # переводы строк сохраняем как есть: файл пишется без правок
    line = lines[target.line]
    if _DONE_BOX.match(line):
        lines[target.line] = re.sub(r"^(\s*(?:[-*+]|\d+[.)])\s*)\[[xX]\]\s*", r"\1", line)
    else:
        boxed = _ANY_BOX.match(line)  # «[ ]» уже стоит — только меняем крестик, не добавляя второй чекбокс
        if boxed:
            lines[target.line] = re.sub(r"^(\s*(?:[-*+]|\d+[.)])\s*)\[[ xX]\]\s*", r"\1[x] ", line)
        else:
            lines[target.line] = re.sub(r"^(\s*(?:[-*+]|\d+[.)])\s*)", r"\1[x] ", line)
    return "".join(lines)


def toggle_inplace(summary: str, items: list[ActionItem], index: int) -> list[ActionItem]:
    """Новый список пунктов после переключения отметки (список — т.к. done в самих пунктах устаревает)."""
    if not isinstance(items, list):
        return []  # пунктов нет: новый список пуст, а не TypeError на len
    updated = toggle(summary, index)
    fresh = extract(updated)
    # сохраняем порядок и число: если парсер что-то не разобрал после правки, возвращаем прежний список
    return fresh if len(fresh) == len(items) else [replace(item, done=not item.done) if i == index else item
                                                   for i, item in enumerate(items)]


def to_markdown(items: list[ActionItem], title: str = "Задачи") -> str:
    """Чек-лист для выгрузки: одна строка на пункт."""
    if not isinstance(title, str):
        title = "Задачи"
    lines = [f"### {title}"]
    for item in items if isinstance(items, (list, tuple)) else []:
        if not isinstance(item, ActionItem):
            continue  # пункт мусором в чек-лист не попадёт
        box = "x" if item.done else " "
        who = f"{item.owner} — " if item.owner else ""
        when = f" — {item.due}" if item.due else ""
        lines.append(f"- [{box}] {who}{item.text}{when}")
    return "\n".join(lines) + "\n"
