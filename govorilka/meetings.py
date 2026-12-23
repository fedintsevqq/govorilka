"""Разговор о встрече: в репликах нашли дату и время — предлагаем создать встречу в календаре."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable

from govorilka import textclean

_MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}
# «24 декабря»: день и месяц словом — как их произносят в разговоре; «5-го января» — порядковое с суффиксом
_WORD_DATE_RE = re.compile(r"\b(\d{1,2})(?:-(?:го|е|я|м))?\s+(" + "|".join(_MONTHS) + r")\b", re.IGNORECASE)
# «24.12.2026» и «24.12»: цифрами; «в 15.30» датой не считаем — перед ними предлог «в» (в начале фразы — «В»)
_NUM_DATE_RE = re.compile(r"(?<![\d.])(?<![вВ] )(\d{1,2})\.(\d{1,2})(?:\.(20\d{2}))?(?![\d.])")
_TIME_RE = re.compile(r"\b(\d{1,2}):(\d{1,2})\b")  # «7:5» — тоже время (07:05)
_TIME_DAYPART_RE = re.compile(r"\b(\d{1,2}):(\d{1,2})\s+(утра|дня|вечера|ночи)\b", re.IGNORECASE)
_DOT_TIME_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})\.(\d{2})(?!\d)", re.IGNORECASE)
# «в 10-00» — время через дефис; префикс «в» и запрет дефиса после минут отличают его от ISO-даты «2026-12-20»
_DASH_TIME_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})-(\d{2})(?![\d-])", re.IGNORECASE)
_HOURS_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})\s+час(?:ов|а)?(?:\s+(утра|дня|вечера|ночи))?\b", re.IGNORECASE)
_HOURS_MINUTES_RE = re.compile(
    r"(?:^|[\s,])в\s+(\d{1,2})\s+час(?:ов|а)?\s+(\d{1,2})\s+(?:минут(?:ы|у)?|минуту|минута)(?:\s+(утра|дня|вечера|ночи))?\b",
    re.IGNORECASE,
)
_RELATIVE_DAY_RE = re.compile(r"\b(сегодня|завтра|послезавтра)\b", re.IGNORECASE)
_RELATIVE_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_WEEKDAYS = {
    "понедельник": 0, "понедельника": 0,
    "вторник": 1, "вторника": 1,
    "среда": 2, "среду": 2, "среды": 2,
    "четверг": 3, "четверга": 3,
    "пятница": 4, "пятницу": 4, "пятницы": 4,
    "суббота": 5, "субботу": 5, "субботы": 5,
    "воскресенье": 6, "воскресенья": 6,
}
_WEEKDAY_RE = re.compile(
    r"\b(" + "|".join(sorted(_WEEKDAYS, key=len, reverse=True)) + r")\b", re.IGNORECASE
)
_YEAR_RE = re.compile(r"\b(20\d{2})\b")


@dataclass
class MeetingHint:
    date: str  # «24.12.2026»
    time: str  # «15:00»
    text: str  # фраза, в которой названы дата и время — из неё делаем заголовок встречи


def _year_for(month: int, day: int, today: date, explicit: int | None) -> int:
    if explicit is not None:
        return explicit
    # дата ещё впереди — этот год, уже прошла — следующий («5 января» в декабре)
    return today.year + ((month, day) < (today.month, today.day))


def _blank(text: str, spans: list[tuple[int, int]]) -> str:
    """Совпавшие куски убираем из текста пробелами: одна и та же «24.12» не должна быть и датой, и временем."""
    chars = list(text)
    for start, end in spans:
        chars[start:end] = " " * (end - start)
    return "".join(chars)


def _find_date(prepared: str, today: date) -> tuple[str, list[tuple[int, int]]] | None:
    """Дата в строке: сначала «24 декабря», потом «24.12.2026» и «24.12». Возвращает «дд.мм.гггг» и занятые места.

    Прошедшую дату пропускаем: встречу в прошлом создавать нечего («была 5 мая 2025»), а если
    дальше в той же фразе названа будущая — берём её."""
    years = [(m.start(), int(m.group(1))) for m in _YEAR_RE.finditer(prepared)]
    for match in _WORD_DATE_RE.finditer(prepared):
        day, month = int(match.group(1)), _MONTHS[match.group(2).lower()]
        # год относится к дате, только если назван рядом с ней («5 мая 2025»), а не в другом месте фразы
        explicit_year = next((y for start, y in years if 0 <= start - match.end() <= 12), None)
        year = _year_for(month, day, today, explicit_year)
        try:
            resolved = date(year, month, day)  # «31 февраля» — не бывает, такую строку пропускаем
        except ValueError:
            continue
        if resolved < today:
            continue
        return f"{day:02d}.{month:02d}.{year}", [match.span()]
    for match in _NUM_DATE_RE.finditer(prepared):
        day, month = int(match.group(1)), int(match.group(2))
        if not (1 <= month <= 12 and 1 <= day <= 31):
            continue  # «15.30» — это время, а не день с месяцем
        year = _year_for(month, day, today, int(match.group(3)) if match.group(3) else None)
        try:
            resolved = date(year, month, day)
        except ValueError:
            continue
        if resolved < today:
            continue
        return f"{day:02d}.{month:02d}.{year}", [match.span()]
    relative = _RELATIVE_DAY_RE.search(prepared)
    if relative is not None:
        resolved = today + timedelta(days=_RELATIVE_DAYS[relative.group(1).lower()])
        return resolved.strftime("%d.%m.%Y"), [relative.span()]
    for match in _WEEKDAY_RE.finditer(prepared):
        # «в пятницу в 15:00» — ближайшая пятница (сегодня, если сегодня пятница).
        # «каждую пятницу» — привычка, а не одна встреча; «в прошлую» — уже было.
        before = prepared[max(0, match.start() - 16):match.start()].lower()
        if "кажд" in before:
            continue
        offset = (_WEEKDAYS[match.group(1).lower()] - today.weekday()) % 7
        if "прошл" in before:
            offset -= 7
        elif "следующ" in before and offset == 0:
            offset = 7
        resolved = today + timedelta(days=offset)
        if resolved < today:
            continue
        return resolved.strftime("%d.%m.%Y"), [match.span()]
    return None


_DAYPART_HOURS_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})\s+(утра|дня|вечера|ночи)\b", re.IGNORECASE)
# «в 9 вечера 30 минут» — часть дня относится к часу, минуты идут после неё (21:30, а не 21:00)
_DAYPART_MINUTES_RE = re.compile(
    r"(?:^|[\s,])(?:в|к|ко)\s+(\d{1,2})\s+(утра|дня|вечера|ночи)\s+(\d{1,2})\s+минут[уы]?\b", re.IGNORECASE
)
# голый час: «в десять» / «к десяти» / «к семи вечера» — час назван, минут и слова «час» нет
_BARE_DAYPART_RE = re.compile(r"(?:^|[\s,])(?:в|к|ко)\s+(\d{1,2})\s+(утра|дня|вечера|ночи)\b", re.IGNORECASE)
_BARE_HOUR_RE = re.compile(r"(?:^|[\s,])(?:в|к|ко)\s+(\d{1,2})(?:\s+час(?:ам|а|ов)?)?(?=\s*$|\s*[,.]\s*$)", re.IGNORECASE)
# «без пятнадцати час» — пятнадцать минут до часа: цифрами или словом в родительном падеже
_BEFORE_WORD_MINUTES = {
    "пяти": 5, "десяти": 10, "пятнадцати": 15, "четверти": 15, "двадцати": 20, "двадцати пяти": 25,
    "тридцати": 30, "тридцати пяти": 35, "сорока": 40, "сорока пяти": 45,
    "пятидесяти": 50, "пятидесяти пяти": 55,
}
# «пол-одиннадцатого» (10:30), «в половине десятого» (9:30): половина пути к названному часу
_HALF_HOUR_ORDINALS = {
    "первого": 1, "второго": 2, "третьего": 3, "четвертого": 4, "пятого": 5, "шестого": 6,
    "седьмого": 7, "восьмого": 8, "девятого": 9, "десятого": 10, "одиннадцатого": 11, "двенадцатого": 12,
}
_HALF_HOUR_RE = re.compile(
    r"\b(?:пол-|пол\s+|половина\s+|половине\s+|пол)("
    r"первого|второго|третьего|четвёртого|четвертого|пятого|шестого|седьмого|восьмого|девятого|десятого|одиннадцатого|двенадцатого"
    r")\b",
    re.IGNORECASE,
)
# «в четверти одиннадцатого» (10:15): четверть пути к названному часу — как «пол-» выше, только 15 минут
_QUARTER_HOUR_RE = re.compile(
    r"\bчетверт(?:ь|и|ью)?\s+("
    r"первого|второго|третьего|четвёртого|четвертого|пятого|шестого|седьмого|восьмого|девятого|десятого|одиннадцатого|двенадцатого"
    r")\b",
    re.IGNORECASE,
)
_DAYPART_AFTER_RE = re.compile(r"\s+(утра|дня|вечера|ночи)\b", re.IGNORECASE)
# разговорные часы без «часов»: «в три пятнадцать» (после textclean.numbers — «в 3 15»)
_SPOKEN_CLOCK_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})\s+(\d{1,2})(?!\d)", re.IGNORECASE)
# «семь ноль пять» после numbers() — «7 0 5»: минуты с ведущим нулём — это :05, а не :00
_ZERO_MINUTES_RE = re.compile(r"(?:^|[\s,])в\s+(\d{1,2})\s+0\s+(\d{1,2})(?!\d)", re.IGNORECASE)


def _shifted_hour(hour: int, part: str) -> int:
    """Час половины/четверти с частью дня: «половина первого дня» — 12:30, то есть 0+12 (у _with_daypart час 0 неизменен)."""
    if part in ("дня", "вечера", "ночи") and 1 <= hour < 12:
        return hour + 12
    if part in ("дня", "вечера") and hour == 0:
        return 12
    return hour


def _half_hour(text: str) -> str | None:
    match = _HALF_HOUR_RE.search(text)
    if not match:
        return None
    hour = _HALF_HOUR_ORDINALS[match.group(1).lower().replace("ё", "е")] - 1
    part_match = _DAYPART_AFTER_RE.match(text, match.end())
    if part_match:
        hour = _shifted_hour(hour, part_match.group(1).lower())
    return f"{hour:02d}:30"


def _quarter_hour(text: str) -> str | None:
    match = _QUARTER_HOUR_RE.search(text)
    if not match:
        return None
    hour = _HALF_HOUR_ORDINALS[match.group(1).lower().replace("ё", "е")] - 1
    part_match = _DAYPART_AFTER_RE.match(text, match.end())
    if part_match:
        hour = _shifted_hour(hour, part_match.group(1).lower())
    return f"{hour:02d}:15"


_BEFORE_HOUR_RE = re.compile(
    r"\bбез\s+(\d{1,2}|" + "|".join(sorted(_BEFORE_WORD_MINUTES, key=len, reverse=True)) + r")\s+час(?:а|ов)?\b",
    re.IGNORECASE,
)


# «без пятнадцати десять» — та же идиома без слова «час» (9:45); после numbers() оба числа цифрами
_BEFORE_BARE_RE = re.compile(r"\bбез\s+(\d{1,2})(?:\s+минут[уы]?)?\s+(\d{1,2})(?!\d)")
# «без четверти десять»: минуты остаются словом (numbers() их не трогает), час уже цифрой
_BEFORE_WORD_BARE_RE = re.compile(
    r"\bбез\s+(" + "|".join(sorted(_BEFORE_WORD_MINUTES, key=len, reverse=True)) + r")\s+(\d{1,2})(?!\d)",
    re.IGNORECASE,
)


def _with_daypart(hour: int, part: str) -> int:
    if part in ("вечера", "дня") and 1 <= hour < 12:
        return hour + 12  # «5 часов вечера» — это 17:00, а «3 часа дня» — 15:00
    if part == "ночи" and hour == 12:
        return 0  # «12 часов ночи» — полночь
    return hour


def _numeric_time(text: str) -> str | None:
    """Время цифрами в строке: «15:00», «в 15.30», «в 15 часов», «в семь вечера» (уже цифрами)."""
    for match in _TIME_DAYPART_RE.finditer(text):
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour <= 23 and minute <= 59:
            return f"{_with_daypart(hour, match.group(3).lower()):02d}:{minute:02d}"  # «3:15 дня» — 15:15
    for match in _TIME_RE.finditer(text):
        if int(match.group(1)) <= 23 and int(match.group(2)) <= 59:
            return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    for match in _DOT_TIME_RE.finditer(text):
        if int(match.group(1)) <= 23 and int(match.group(2)) <= 59:
            return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"
    for match in _DASH_TIME_RE.finditer(text):
        if int(match.group(1)) <= 23 and int(match.group(2)) <= 59:
            return f"{int(match.group(1)):02d}:{int(match.group(2)):02d}"  # «в 10-00»
    for match in _HOURS_MINUTES_RE.finditer(text):
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            continue
        return f"{_with_daypart(hour, (match.group(3) or '').lower()):02d}:{minute:02d}"  # «в 3 часа 15 минут дня»
    for match in _HOURS_RE.finditer(text):
        hour = int(match.group(1))
        if hour > 23:
            continue
        return f"{_with_daypart(hour, (match.group(2) or '').lower()):02d}:00"
    for match in _DAYPART_MINUTES_RE.finditer(text):
        hour, minute = int(match.group(1)), int(match.group(3))
        if hour <= 23 and minute <= 59:
            return f"{_with_daypart(hour, match.group(2).lower()):02d}:{minute:02d}"  # «в 9 вечера 30 минут» — 21:30
    for match in _DAYPART_HOURS_RE.finditer(text):
        hour = int(match.group(1))
        if hour > 23:
            continue
        return f"{_with_daypart(hour, match.group(2).lower()):02d}:00"
    for match in _BARE_DAYPART_RE.finditer(text):
        hour = int(match.group(1))
        if hour <= 23:
            return f"{_with_daypart(hour, match.group(2).lower()):02d}:00"  # «к семи вечера» — к 19:00
    for match in _BARE_HOUR_RE.finditer(text):
        hour = int(match.group(1))
        if hour <= 23:
            return f"{hour:02d}:00"  # «в десять» / «к десяти» в конце фразы — голый час
    for match in _ZERO_MINUTES_RE.finditer(text):
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour <= 23 and minute <= 59:
            return f"{hour:02d}:{minute:02d}"  # «в 7 0 5» — 07:05, а не 07:00 из пары (7, 0)
    for match in _SPOKEN_CLOCK_RE.finditer(text):
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour <= 23 and minute <= 59:
            return f"{hour:02d}:{minute:02d}"  # «в 3 15» после перевода слов в цифры
    return None


def _find_time(prepared: str) -> str | None:
    """Время в строке: «15:00», «в 15.30», «в 15 часов» или словами — «в пять часов вечера», «в полдень».

    Неверное время («25:00») не перегораживает дорогу верному дальше по фразе: ищем первое возможное."""
    found = _numeric_time(prepared) or _numeric_time(textclean.numbers(prepared))
    if found:
        return found
    half = _half_hour(prepared)
    if half is not None:
        return half
    quarter = _quarter_hour(prepared)
    if quarter is not None:
        return quarter
    low = prepared.lower()
    if re.search(r"полдень", low):
        return "12:00"
    if re.search(r"полночь", low):
        return "00:00"
    if re.search(r"\bчас\s+дня\b", low):
        return "13:00"  # «в час дня» — не «час» как единица, а 13:00
    if re.search(r"\bчас\s+ночи\b", low):
        return "01:00"
    converted = textclean.numbers(prepared)
    before = _BEFORE_HOUR_RE.search(converted)
    if before:
        token = before.group(1).lower()
        minutes = int(token) if token.isdigit() else _BEFORE_WORD_MINUTES.get(token, 0)
        if 1 <= minutes <= 59:
            return f"12:{60 - minutes:02d}"  # «без пятнадцати час» — 12:45 следующего часа
    bare = _BEFORE_BARE_RE.search(converted)
    if bare:
        minutes, hour = int(bare.group(1)), int(bare.group(2))
        if minutes in _BEFORE_WORD_MINUTES.values() and hour <= 23:
            return f"{(hour - 1) % 24:02d}:{60 - minutes:02d}"  # «без пятнадцати десять» — 9:45
    word_bare = _BEFORE_WORD_BARE_RE.search(converted)
    if word_bare:
        minutes = _BEFORE_WORD_MINUTES[word_bare.group(1).lower()]
        hour = int(word_bare.group(2))
        if hour <= 23:
            return f"{(hour - 1) % 24:02d}:{60 - minutes:02d}"  # «без четверти десять» — 9:45: минуты словом, час цифрой после numbers()
    return None


def hint_from_line(line: str, today: date | None = None) -> MeetingHint | None:
    """Одна реплика: есть и дата, и время — значит, речь о встрече. Иначе None."""
    if not isinstance(line, str):
        return None  # реплика мусором: подсказки нет, а не AttributeError на strip
    if not isinstance(today, date):
        today = date.today()  # «сегодня» мусором: сегодняшняя дата, а не TypeError на timedelta
    prepared = textclean.dates(line.strip())  # «двадцать четвёртое декабря» → «24 декабря”
    found = _find_date(prepared, today)
    if found is None:
        return None
    day_text, date_spans = found
    blanked = _blank(prepared, date_spans)
    # время обычно называют сразу после даты («24 декабря в 12:00»): сначала ищем там,
    # иначе время чужой (уже прошедшей) даты из той же фразы уедет в предложение
    time_text = _find_time(blanked[date_spans[0][1]:]) or _find_time(blanked)
    if time_text is None:
        return None
    title = " ".join(line.split())[:100]
    return MeetingHint(date=day_text, time=time_text, text=title)


def find_meeting(lines: Iterable[str], today: date | None = None) -> MeetingHint | None:
    """Последняя фраза с датой и временем: о встрече, решённой в конце разговора, и говорили."""
    if not isinstance(today, date):
        today = date.today()  # «сегодня» мусором: сегодняшняя дата, а не TypeError на timedelta
    if isinstance(lines, str):
        lines = [lines]  # одна реплика строкой — как список из одной
    try:
        items = list(lines)
    except TypeError:
        return None  # разговор мусором: подсказки нет, а не TypeError на итерации
    for line in reversed(items):
        hint = hint_from_line(line, today)
        if hint is not None:
            return hint
    return None
