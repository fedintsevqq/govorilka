"""Чужие календари по ссылке: читаем .ics — так отдают Яндекс, Google, Outlook и корпоративные серверы."""

from __future__ import annotations

import itertools
import json
import logging
import math
import re
import urllib.error
import urllib.request
import uuid
from calendar import monthrange
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from govorilka import net
from govorilka.eventcal import CalEvent
from govorilka.transcript import write_atomic

log = logging.getLogger(__name__)

TIMEOUT_S = 15.0
MAX_BYTES = 5_000_000  # календарь на год-два — это мегабайты; больше не читаем


def fetch(url: str, timeout: float = TIMEOUT_S, opener: Callable | None = None) -> str:
    """Скачать .ics по ссылке. Ошибки — с человеческим текстом: их показывают человеку."""
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise ValueError("Ссылка должна начинаться с http:// или https://")
    request = urllib.request.Request(url, headers={"User-Agent": "Govorilka calendar"})
    open_url = opener if callable(opener) else (lambda req, **kw: urllib.request.urlopen(req, context=net.ssl_context(), **kw))  # noqa: S310 — открыватель мусором: обычный urlopen
    try:
        timeout = float(timeout)  # срок мусором: обычный, а не TypeError из urlopen
    except (TypeError, ValueError, OverflowError):
        timeout = TIMEOUT_S
    try:
        with open_url(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES)
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise ValueError(f"Не получилось загрузить календарь: {net.unreachable_text(reason)}") from None
    except OSError as exc:
        raise ValueError(f"Не получилось загрузить календарь: {net.unreachable_text(exc)}") from None
    for encoding in ("utf-8", "cp1251"):  # ICS обычно utf-8, старые серверы отдают cp1251
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def load_feeds(path: Path) -> list[str]:
    """Список подключённых ссылок. Битый файл — пусто, а не падение."""
    try:
        # путь строкой — нормальный; числом — пустой список, а не AttributeError на read_text
        raw = json.loads(Path(path).read_text(encoding="utf-8-sig"))  # utf-8-sig: Блокнот добавляет BOM — список ссылок не должен теряться
    except (OSError, TypeError, ValueError):
        return []
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item.startswith(("http://", "https://"))]


def save_feeds(path: Path, urls: list[str]) -> None:
    """Через временный файл и с созданием папки: обычная запись могла оставить половину при сбое."""
    clean = [url for url in urls if isinstance(url, str)] if isinstance(urls, (list, tuple)) else []
    write_atomic(path, json.dumps(clean, ensure_ascii=False, indent=1))


def _unfold(text: str) -> list[str]:
    """Длинные строки в ICS свёрнуты: начало следующей строки — пробел. Возвращаем строки целиком."""
    lines: list[str] = []
    for raw in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        if raw[:1] in (" ", "\t") and lines:
            lines[-1] += raw[1:]
        else:
            lines.append(raw)
    return lines


def _unescape(value: str) -> str:
    # Один проход слева направо: цепочка replace сначала превращала "\\n" (буквальный
    # обратный слеш и n) в настоящий перевод строки, порядок заменок тут важен.
    escapes = {"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}
    return re.sub(r"\\([nN,;\\])", lambda match: escapes[match.group(1)], value)


# Outlook отдаёт пояса не именами IANA, а названиями Windows («Eastern Standard Time»).
# Без этой карты такой пояс не находился и время встречи молча считалось местным.
_WINDOWS_TZID = {
    "Eastern Standard Time": "America/New_York",
    "Central Standard Time": "America/Chicago",
    "Mountain Standard Time": "America/Denver",
    "Pacific Standard Time": "America/Los_Angeles",
    "Alaskan Standard Time": "America/Anchorage",
    "Hawaiian Standard Time": "Pacific/Honolulu",
    "GMT Standard Time": "Europe/London",
    "W. Europe Standard Time": "Europe/Berlin",
    "Central Europe Standard Time": "Europe/Budapest",
    "Romance Standard Time": "Europe/Paris",
    "Russian Standard Time": "Europe/Moscow",
    "India Standard Time": "Asia/Kolkata",
    "China Standard Time": "Asia/Shanghai",
    "Tokyo Standard Time": "Asia/Tokyo",
    "Korea Standard Time": "Asia/Seoul",
    "AUS Eastern Standard Time": "Australia/Sydney",
    "New Zealand Standard Time": "Pacific/Auckland",
    "South Africa Standard Time": "Africa/Johannesburg",
}


def _parse_dt(params: dict[str, str], value: str) -> datetime | None:
    """Дата из VEVENT: 20261221T150000, 20261221T150000Z (UTC), с TZID или 20261221 (весь день)."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and "T" not in value):
        try:
            parsed = datetime.strptime(value, "%Y%m%d")
        except ValueError:
            return None
        try:
            return parsed.astimezone()  # весь день — от полуночи местного
        except (OverflowError, OSError, ValueError):  # 31.12.9999 не влезает в местный пояс; на 3.12 это ValueError, на Windows — OSError
            return parsed.replace(tzinfo=timezone.utc)
    if len(value) > 8 and value[8] == " ":  # фиды с пробелом вместо «T» («20261220 100000») — та же дата
        value = value[:8] + "T" + value[9:]
    zulu = value.endswith(("Z", "z"))  # UTC метят и маленькой «z» — событие от этого не должно теряться
    stamp = value[:-1] if zulu else value
    for fmt in ("%Y%m%dT%H%M%S.%f", "%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            moment = datetime.strptime(stamp, fmt)
        except ValueError:
            continue
        tzid = params.get("TZID", "")
        if tzid:
            try:
                return moment.replace(tzinfo=ZoneInfo(_WINDOWS_TZID.get(tzid, tzid)))  # пояс встречи, а не компьютера
            except Exception:  # noqa: BLE001 — неизвестный пояс: берём местное, чем терять встречу
                log.info("Часовой пояс %s не найден, беру местное время", tzid)
        if zulu:
            try:
                return moment.replace(tzinfo=timezone.utc).astimezone()
            except (OverflowError, OSError, ValueError):  # край года 9999: в местный пояс не влезает — оставляем UTC
                return moment.replace(tzinfo=timezone.utc)
        try:
            return moment.astimezone()
        except (OverflowError, OSError, ValueError):  # край года: 3.12 бросает ValueError, Windows — OSError
            return moment.replace(tzinfo=timezone.utc)
    return None


_DURATION_RE = re.compile(
    r"^([+-])?P(?:(\d+)W|(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?)?)$"
)


def _parse_duration(value: str) -> timedelta | None:
    """Длительность RFC 5545: «P1DT8H», «PT30M», «P2W». Минус и мусор — None."""
    match = _DURATION_RE.match(value.strip())
    if not match or match.group(1) == "-":
        return None
    weeks, days, hours, minutes, seconds = (int(group) if group else 0 for group in match.groups()[1:])
    return timedelta(weeks=weeks, days=days, hours=hours, minutes=minutes, seconds=seconds)


def _to_event(parts: dict[str, tuple[dict[str, str], str]], calendar: str) -> CalEvent | None:
    if "DTSTART" not in parts:
        return None
    params, value = parts["DTSTART"]
    start = _parse_dt(params, value)
    if start is None:
        return None
    all_day = params.get("VALUE") == "DATE" or (len(value.strip()) == 8 and "T" not in value)
    end = None
    if "DTEND" in parts:
        end = _parse_dt(*parts["DTEND"])
    if (end is None or end <= start) and "DURATION" in parts:
        span = _parse_duration(parts["DURATION"][1])
        if span is not None:
            try:
                end = start + span
            except OverflowError:
                end = start
    if end is None or end < start:
        try:
            end = start + (timedelta(days=1) if all_day else timedelta(hours=1))  # конец не назван — час или весь день; названный DTEND=DTSTART — событие в точку, не час
        except OverflowError:  # 31.12.9999: дольше некуда — событие в одну точку лучше, чем потерянное
            end = start
    title = _unescape(parts.get("SUMMARY", ("", "Встреча"))[1]).strip() or "Встреча"
    uid = _unescape(parts.get("UID", ("", ""))[1]).strip()
    return CalEvent(
        uid=uid or uuid.uuid4().hex,
        title=title[:200],
        start=start.isoformat(),
        end=end.isoformat(),
        notes=_unescape(parts.get("DESCRIPTION", ("", ""))[1]).strip()[:2000],
        location=_unescape(parts.get("LOCATION", ("", ""))[1]).strip()[:200],
        source=f"ics:{calendar}",
        calendar=calendar,
    )


# Повторяющиеся встречи (RRULE) разворачиваем в экземпляры в окне вокруг сегодняшнего дня:
# иначе еженедельная планёрка видна один раз, а дневная с 2020 года раздула бы календарь тысячами копий.
_RECURRENCE_PAST_DAYS = 31
_RECURRENCE_FUTURE_DAYS = 366
_RECURRENCE_MAX_EVENTS = 1000
_WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


def _status_cancelled(parts: dict[str, tuple[dict[str, str], str]]) -> bool:
    return parts.get("STATUS", ({}, ""))[1].strip().upper() == "CANCELLED"


def _raw_uid(parts: dict[str, tuple[dict[str, str], str]]) -> str:
    return _unescape(parts.get("UID", ({}, ""))[1]).strip()


def _parse_rrule(value: str) -> dict[str, str]:
    rule: dict[str, str] = {}
    for chunk in value.split(";"):
        key, _, chunk_value = chunk.partition("=")
        if key.strip():
            rule[key.strip().upper()] = chunk_value.strip()
    return rule


def _rule_positive_int(rule: dict[str, str], key: str) -> int:
    """Целое из правила; мусор или неположительное — 1, гигантское обрезаем: timedelta не переваривает
    миллиарды лет (OverflowError ронял весь календарь), а встреча от этого не теряется."""
    try:
        value = int(rule.get(key, ""))
    except ValueError:
        return 1
    return min(value, 100_000) if value > 0 else 1


def _int_list(raw: str) -> list[int]:
    out: list[int] = []
    for token in raw.split(","):
        try:
            out.append(int(token.strip()))
        except ValueError:
            continue
    return out


def _weekday_codes(raw: str) -> list[tuple[int | None, int]]:
    """«2MO,-1FR,TU» → [(2, 0), (-1, 4), (None, 1)]: порядковый номер (None — каждый такой день) и день недели."""
    out: list[tuple[int | None, int]] = []
    for raw_token in raw.split(","):
        token = raw_token.strip().upper()
        code = token[-2:]
        if code not in _WEEKDAYS:
            continue
        prefix = token[:-2].strip()
        if not prefix:
            out.append((None, _WEEKDAYS[code]))
            continue
        try:
            out.append((int(prefix), _WEEKDAYS[code]))
        except ValueError:
            continue
    return out


def _month_candidate_days(year: int, month: int, bymonthday: list[int],
                          byday: list[tuple[int | None, int]], default_day: int) -> list[date]:
    """Дни месяца по BYMONTHDAY/BYDAY правила; без обоих — день старта встречи."""
    last_day = monthrange(year, month)[1]
    days: set[int] = set()
    for token in bymonthday:
        day = token if token > 0 else last_day + 1 + token
        if 1 <= day <= last_day:
            days.add(day)
    for ordinal, weekday in byday:
        matches = [day for day in range(1, last_day + 1) if date(year, month, day).weekday() == weekday]
        if ordinal is None:
            days.update(matches)
        elif ordinal > 0 and ordinal <= len(matches):
            days.add(matches[ordinal - 1])
        elif ordinal < 0 and -ordinal <= len(matches):
            days.add(matches[ordinal])
    if not bymonthday and not byday and 1 <= default_day <= last_day:
        days.add(default_day)
    return [date(year, month, day) for day in sorted(days)]


def _bysetpos(rule: dict[str, str]) -> list[int] | None:
    """Позиции BYSETPOS: «-1» — последний в периоде, «2» — второй. Мусор и нули — мимо.

    None — правила нет вовсе; пустой список — правило было, но валидных позиций
    в нём не нашлось (например, BYSETPOS=0): набор периода тогда пуст, а не «весь период»."""
    if "BYSETPOS" not in rule:
        return None
    return [n for n in _int_list(rule.get("BYSETPOS", "")) if n != 0 and -366 <= n <= 366]


def _pick_positions(items: list, positions: list[int]) -> list:
    """Выбрать из упорядоченного набора элементы по позициям BYSETPOS (1-based, отрицательные — с конца)."""
    picked = []
    for position in positions:
        index = position - 1 if position > 0 else len(items) + position
        if 0 <= index < len(items) and items[index] not in picked:
            picked.append(items[index])
    return sorted(picked)


def _add_months(year: int, month: int, offset: int) -> tuple[int, int]:
    total = year * 12 + (month - 1) + offset
    return total // 12, total % 12 + 1


def _occurrence_candidates(freq: str, interval: int, start: datetime,
                           rule: dict[str, str], earliest: datetime | None = None) -> Iterator[datetime]:
    """Моменты по правилу от DTSTART и дальше; UNTIL, COUNT и окно отсекает вызывающий.

    earliest нужен ежечасным и ежеминутным сериям: старая серия без пропуска
    перебирала бы миллионы моментов задолго до сегодняшнего окна."""
    time_of_day = start.timetz()
    if freq in ("HOURLY", "MINUTELY", "SECONDLY"):
        step = (timedelta(hours=interval) if freq == "HOURLY"
                else timedelta(minutes=interval) if freq == "MINUTELY" else timedelta(seconds=interval))
        moment = start
        if earliest is not None and moment < earliest:
            try:
                moment = start + math.ceil((earliest - start) / step) * step
            except OverflowError:
                return
        while True:
            yield moment
            try:
                moment += step
            except OverflowError:
                return
    elif freq == "DAILY":
        day = start.date()
        while True:
            yield datetime.combine(day, time_of_day)
            day += timedelta(days=interval)
    elif freq == "WEEKLY":
        weekdays = sorted({weekday for _, weekday in _weekday_codes(rule.get("BYDAY", ""))} or {start.weekday()})
        positions = _bysetpos(rule)
        monday = start.date() - timedelta(days=start.weekday())
        week = 0
        while True:
            days = [monday + timedelta(weeks=week, days=weekday) for weekday in weekdays]
            picked = _pick_positions(days, positions) if positions is not None else days
            for day in picked:
                yield datetime.combine(day, time_of_day)
            if not picked:
                break  # набор недели не меняется: пустая неделя — пустые все, дальше нечего ждать
            week += interval
    elif freq == "MONTHLY":
        bymonthday = _int_list(rule.get("BYMONTHDAY", ""))
        byday = _weekday_codes(rule.get("BYDAY", ""))
        positions = _bysetpos(rule)
        step = 0
        # Битое правило (BYMONTHDAY=0, 32…) не даёт ни одного дня: без предела генератор крутил бы месяцы вечно
        while step <= 12 * 250:
            year, month = _add_months(start.year, start.month, step * interval)
            if year > 9999:
                break
            days = _month_candidate_days(year, month, bymonthday, byday, start.day)
            for day in _pick_positions(days, positions) if positions is not None else days:
                yield datetime.combine(day, time_of_day)
            step += 1
    else:  # YEARLY
        bymonth = sorted({month for month in _int_list(rule.get("BYMONTH", "")) if 1 <= month <= 12} or {start.month})
        bymonthday = _int_list(rule.get("BYMONTHDAY", ""))
        byday = _weekday_codes(rule.get("BYDAY", ""))
        positions = _bysetpos(rule)
        year = start.year
        for _ in range(250):  # та же защита от битого правила, что и у MONTHLY выше
            if year > 9999:
                break
            days = [day for month in bymonth
                    for day in _month_candidate_days(year, month, bymonthday, byday, start.day)]
            # BYSETPOS у YEARLY выбирает из всего набора года, а не по месяцам
            for day in _pick_positions(days, positions) if positions is not None else days:
                yield datetime.combine(day, time_of_day)
            year += interval


def _safe_stream(stream: Iterator[datetime]) -> Iterator[datetime]:
    """Поток моментов правила: OverflowError уводит ряд за пределы календаря — там и обрываем, а не падаем."""
    try:
        yield from stream
    except OverflowError:
        return


def _expand_recurring(parts: dict[str, tuple[dict[str, str], str]], master: CalEvent,
                      replaced: set[datetime]) -> list[CalEvent]:
    """Мастер с RRULE — в экземпляры окна вокруг сегодняшнего дня. DTSTART — всегда первый экземпляр набора."""
    rule = _parse_rrule(parts["RRULE"][1])
    freq = rule.get("FREQ", "").upper()
    start = datetime.fromisoformat(master.start)
    if freq not in ("SECONDLY", "MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return [master]  # правило не поняли — показываем встречу как есть, а не теряем её
    duration = datetime.fromisoformat(master.end) - start
    interval = _rule_positive_int(rule, "INTERVAL")
    try:
        count_limit = int(rule["COUNT"]) if rule.get("COUNT") else None
    except ValueError:
        count_limit = None
    until_raw = rule.get("UNTIL", "").strip()
    until_date: date | None = None
    until_moment: datetime | None = None
    if until_raw:
        if len(until_raw) == 8 and "T" not in until_raw:
            try:
                until_date = datetime.strptime(until_raw, "%Y%m%d").date()
            except ValueError:
                until_date = None
        else:
            until_moment = _parse_dt({}, until_raw)
    if until_raw and until_date is None and until_moment is None:
        return [master]  # UNTIL назван, но не разобран («когда-нибудь»): правило битое — показываем встречу как есть, а не год фантомов до горизонта
    excluded: set[datetime] = set()
    excluded_dates: set[date] = set()
    if "EXDATE" in parts:
        ex_params, ex_value = parts["EXDATE"]
        for token in ex_value.split(","):
            moment = _parse_dt(ex_params, token)
            if moment is not None:
                excluded.add(moment)
                if ex_params.get("VALUE") == "DATE" or (len(token.strip()) == 8 and "T" not in token):
                    excluded_dates.add(moment.date())
    now = datetime.now(start.tzinfo)
    window_open = now - timedelta(days=_RECURRENCE_PAST_DAYS)
    horizon = now + timedelta(days=_RECURRENCE_FUTURE_DAYS)
    events: list[CalEvent] = []
    seen = 0
    candidate_from: datetime | None = None
    if freq in ("HOURLY", "MINUTELY", "SECONDLY") and start < window_open:
        # Старая ежечасная/ежеминутная/ежесекундная серия: до окна не перебираем все моменты,
        # но COUNT считаем от начала серии. seen на единицу меньше пропущенных:
        # первый элемент потока — DTSTART, и цикл посчитает его сам.
        step = (timedelta(hours=interval) if freq == "HOURLY"
                else timedelta(minutes=interval) if freq == "MINUTELY" else timedelta(seconds=interval))
        skipped = math.ceil((window_open - start) / step)
        seen = skipped - 1
        candidate_from = start + skipped * step
    seen_at: set[datetime] = set()
    stream = _safe_stream(itertools.chain([start], _occurrence_candidates(freq, interval, start, rule, candidate_from)))
    for occurrence in stream:
        if occurrence in seen_at:
            continue  # DTSTART совпал с кандидатом правила (правило могло дать дни раньше старта) — не дублируем
        seen_at.add(occurrence)
        if occurrence < start:
            continue
        if until_date is not None and occurrence.date() > until_date:
            break
        if until_moment is not None and occurrence > until_moment:
            break
        if occurrence > horizon:
            break
        seen += 1
        if count_limit is not None and seen > count_limit:
            break
        if occurrence < window_open or occurrence in replaced or occurrence in excluded \
                or occurrence.date() in excluded_dates:
            continue
        events.append(CalEvent(
            uid=f"{master.uid}#{occurrence.isoformat()}",
            title=master.title,
            start=occurrence.isoformat(),
            end=(occurrence + duration).isoformat(),
            notes=master.notes,
            location=master.location,
            source=master.source,
            calendar=master.calendar,
        ))
        if len(events) >= _RECURRENCE_MAX_EVENTS:
            break
    if "RDATE" in parts and len(events) < _RECURRENCE_MAX_EVENTS:
        # Дополнительные даты из RDATE: те же проверки окна и исключений, что у экземпляров правила
        rd_params, rd_value = parts["RDATE"]
        taken = {event.start for event in events}
        extras: list[CalEvent] = []
        for token in rd_value.split(","):
            moment = _parse_dt(rd_params, token)
            if moment is None or moment < start or moment.isoformat() in taken:
                continue
            if until_date is not None and moment.date() > until_date:
                continue
            if until_moment is not None and moment > until_moment:
                continue
            if moment < window_open or moment > horizon or moment in replaced or moment in excluded \
                    or moment.date() in excluded_dates:
                continue
            taken.add(moment.isoformat())
            extras.append(CalEvent(
                uid=f"{master.uid}#{moment.isoformat()}",
                title=master.title,
                start=moment.isoformat(),
                end=(moment + duration).isoformat(),
                notes=master.notes,
                location=master.location,
                source=master.source,
                calendar=master.calendar,
            ))
        if extras:
            events = sorted([*events, *extras], key=lambda event: event.start)[:_RECURRENCE_MAX_EVENTS]
    return events


def parse_ics(text: str, calendar: str) -> list[CalEvent]:
    """VCALENDAR — во встречи этого календаря. Мусор и незнакомые поля пропускаем, а не падаем.

    Повторяющиеся встречи (RRULE) разворачиваем в экземпляры; отдельно пришедшие изменения
    одного дня (RECURRENCE-ID) заменяют экземпляр мастера, отменённые дни (EXDATE) пропускаем.
    """
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode("utf-8", errors="replace")  # байты от прямого вызывающего — декодируем, а не падаем
    elif not isinstance(text, str):
        return []  # текст мусором: встреч нет, а не AttributeError на replace внутри _unfold
    raw_events: list[dict[str, tuple[dict[str, str], str]]] = []
    parts: dict[str, tuple[dict[str, str], str]] | None = None
    for line in _unfold(text):
        if line.startswith("BEGIN:VEVENT"):
            parts = {}
            continue
        if line.startswith("END:VEVENT"):
            if parts is not None:
                raw_events.append(parts)
            parts = None
            continue
        if parts is None:
            continue
        head, sep, value = line.partition(":")
        if not sep:
            continue
        field, _, raw_params = head.partition(";")
        params: dict[str, str] = {}
        for chunk in raw_params.split(";"):
            key, _, val = chunk.partition("=")
            if key:
                params[key.strip().upper()] = val.strip().strip('"')
        key = field.strip().upper()
        if key in ("EXDATE", "RDATE") and key in parts:
            # исключений и дополнительных дат может быть несколько строк подряд (Outlook так и отдаёт):
            # вторая строка раньше затирала первую, и отменённый день воскресал в календаре (аудит C-02)
            kept_params, kept_value = parts[key]
            parts[key] = (kept_params, f"{kept_value},{value}")
        else:
            parts[key] = (params, value)
    overrides: dict[tuple[str, datetime], dict[str, tuple[dict[str, str], str]]] = {}
    replaced: dict[str, set[datetime]] = {}
    masters: list[dict[str, tuple[dict[str, str], str]]] = []
    for item in raw_events:
        recurrence = item.get("RECURRENCE-ID")
        moment = _parse_dt(*recurrence) if recurrence else None
        uid = _raw_uid(item)
        if recurrence is not None and moment is not None and uid:
            overrides[(uid, moment)] = item
            replaced.setdefault(uid, set()).add(moment)
        else:
            masters.append(item)
    events: list[CalEvent] = []
    for item in masters:
        if _status_cancelled(item):
            continue  # отменена вся серия — или одиночная встреча: показывать нечего
        master = _to_event(item, calendar)
        if master is None:
            continue
        if "RRULE" in item:
            events.extend(_expand_recurring(item, master, replaced.get(_raw_uid(item), set())))
        else:
            events.append(master)
    for item in overrides.values():
        if _status_cancelled(item):
            continue  # отменённый экземпляр мастер уже пропустил через replaced
        event = _to_event(item, calendar)
        if event is not None:
            events.append(event)
    return events
