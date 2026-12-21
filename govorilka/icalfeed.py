"""Чужие календари по ссылке: читаем .ics — так отдают Яндекс, Google, Outlook и корпоративные серверы."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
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
    if not url.lower().startswith(("http://", "https://")):
        raise ValueError("Ссылка должна начинаться с http:// или https://")
    request = urllib.request.Request(url, headers={"User-Agent": "Govorilka calendar"})
    open_url = opener or (lambda req, **kw: urllib.request.urlopen(req, context=net.ssl_context(), **kw))  # noqa: S310
    try:
        with open_url(request, timeout=timeout) as response:
            raw = response.read(MAX_BYTES)
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        raise ValueError(f"Не получилось загрузить календарь: {reason}") from None
    except OSError as exc:
        raise ValueError(f"Не получилось загрузить календарь: {exc}") from None
    for encoding in ("utf-8", "cp1251"):  # ICS обычно utf-8, старые серверы отдают cp1251
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def load_feeds(path: Path) -> list[str]:
    """Список подключённых ссылок. Битый файл — пусто, а не падение."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [str(item) for item in raw if isinstance(item, str) and item.startswith(("http://", "https://"))]


def save_feeds(path: Path, urls: list[str]) -> None:
    """Через временный файл и с созданием папки: обычная запись могла оставить половину при сбое."""
    write_atomic(path, json.dumps(urls, ensure_ascii=False, indent=1))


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
    return (
        value.replace("\\N", "\n")
        .replace("\\n", "\n")
        .replace("\\,", ",")
        .replace("\\;", ";")
        .replace("\\\\", "\\")
    )


def _parse_dt(params: dict[str, str], value: str) -> datetime | None:
    """Дата из VEVENT: 20261221T150000, 20261221T150000Z (UTC), с TZID или 20261221 (весь день)."""
    value = value.strip()
    if params.get("VALUE") == "DATE" or (len(value) == 8 and "T" not in value):
        try:
            return datetime.strptime(value, "%Y%m%d").astimezone()  # весь день — от полуночи местного
        except ValueError:
            return None
    stamp = value.rstrip("Z")
    for fmt in ("%Y%m%dT%H%M%S", "%Y%m%dT%H%M"):
        try:
            moment = datetime.strptime(stamp, fmt)
        except ValueError:
            continue
        tzid = params.get("TZID", "")
        if tzid:
            try:
                return moment.replace(tzinfo=ZoneInfo(tzid))  # часовой пояс встречи, а не компьютера
            except Exception:  # noqa: BLE001 — неизвестный пояс: берём местное, чем терять встречу
                log.info("Часовой пояс %s не найден, беру местное время", tzid)
        if value.endswith("Z"):
            return moment.replace(tzinfo=timezone.utc).astimezone()
        return moment.astimezone()
    return None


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
    if end is None or end <= start:
        end = start + (timedelta(days=1) if all_day else timedelta(hours=1))  # конец не назван — час или весь день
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


def parse_ics(text: str, calendar: str) -> list[CalEvent]:
    """VCALENDAR — во встречи этого календаря. Мусор и незнакомые поля пропускаем, а не падаем."""
    events: list[CalEvent] = []
    parts: dict[str, tuple[dict[str, str], str]] | None = None
    for line in _unfold(text):
        if line.startswith("BEGIN:VEVENT"):
            parts = {}
            continue
        if line.startswith("END:VEVENT"):
            if parts is not None:
                event = _to_event(parts, calendar)
                if event is not None:
                    events.append(event)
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
        parts[field.strip().upper()] = (params, value)
    return events
