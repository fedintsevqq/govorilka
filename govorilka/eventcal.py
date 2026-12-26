"""Свой календарь Говорилки: встречи лежат на компьютере, в одном файле.

Источники встреч помечаются полем `source`: своя встреча — «local», из чужого календаря —
«ics:…», «caldav:…», «google:…», «eventkit:…». Поле `calendar` — идентификатор календаря:
у каждого подключённого источника свой, свои встречи и свои обновления.
"""

from __future__ import annotations

import json
import threading
import uuid
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from pathlib import Path

from govorilka.transcript import write_atomic


@dataclass
class CalEvent:
    uid: str
    title: str
    start: str  # ISO с поясом: «2026-12-21T15:00:00+03:00»
    end: str
    notes: str = ""
    location: str = ""
    source: str = "local"  # откуда встреча: local / ics:… / caldav:… / google:… / eventkit:…
    calendar: str = "local"  # календарь, которому она принадлежит
    href: str = ""  # адрес события на сервере CalDAV: по нему правки уходят обратно


def _start_moment(start: str) -> float:
    """Начало встречи одним числом для сортировки: «12:00+03:00» — это 09:00Z, а не позже «10:00Z».

    Сортировка по строке ISO ставила встречи из разных поясов не по порядку. Время без пояса считаем
    местным (свои встречи так и создаются), нечитаемое — в конец списка, а не падением.
    """
    try:
        moment = datetime.fromisoformat(start)
    except (TypeError, ValueError):
        return float("inf")
    try:
        if moment.tzinfo is None:
            moment = moment.astimezone()  # местное время компьютера → тот же момент с поясом
        return moment.astimezone(timezone.utc).timestamp()
    except (OverflowError, OSError, ValueError):  # год 9999: на 3.12 это ValueError, на Windows — OSError; считаем по UTC
        return moment.replace(tzinfo=timezone.utc).timestamp()


def _moment(date_text: str, time_text: str, what: str) -> datetime:
    """«21.12.2026» и «15:00» — в местное время компьютера. Ошибки — по-человечески: их читает человек."""
    try:
        day = datetime.strptime(date_text.strip(), "%d.%m.%Y")
    except ValueError:
        raise ValueError(f"Не разобрал дату встречи ({what}): «{date_text}». Нужно в виде 21.12.2026") from None
    try:
        clock = datetime.strptime(time_text.strip(), "%H:%M")
    except ValueError:
        raise ValueError(f"Не разобрал время ({what}): «{time_text}». Нужно в виде 15:00") from None
    naive = day.replace(hour=clock.hour, minute=clock.minute)
    return naive.astimezone()  # наивное время компьютера → местный пояс с отметкой


def parse_fields(data: dict[str, object]) -> CalEvent:
    """Словарь из окна редактора — во встречу. Возвращает ValueError с человеческим текстом при сбое."""
    if not isinstance(data, dict):
        raise ValueError("Нет данных встречи: закройте редактор и откройте ещё раз")
    title = str(data.get("title") or "").strip() or "Встреча"
    date_text = str(data.get("date") or "")
    start = _moment(date_text, str(data.get("startTime") or ""), "начало")
    end = _moment(date_text, str(data.get("endTime") or ""), "конец")
    if end <= start:
        raise ValueError("Конец встречи должен быть позже начала")
    uid = str(data.get("uid") or "").strip() or uuid.uuid4().hex
    return CalEvent(
        uid=uid,
        title=title,
        start=start.isoformat(),
        end=end.isoformat(),
        notes=str(data.get("notes") or "").strip(),
        location=str(data.get("location") or "").strip(),
        source=str(data.get("source") or "local") or "local",
        calendar=str(data.get("calendar") or "local") or "local",
    )


class CalendarStore:
    """Файл встреч: читается один раз, пишется целиком и атомарно — полфайла не бывает."""

    def __init__(self, path: Path) -> None:
        try:
            self._path = Path(path)  # путь строкой от вызывающего — нормализуем
        except (TypeError, ValueError) as exc:
            raise ValueError("Не указан файл календаря") from exc
        self._lock = threading.Lock()
        self._events: list[CalEvent] | None = None

    def _load(self) -> list[CalEvent]:
        if self._events is None:
            events: list[CalEvent] = []
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8-sig"))  # BOM после ручной правки не должен терять календарь
            except (OSError, ValueError):
                raw = []
            names = {f.name for f in fields(CalEvent)}
            for item in raw if isinstance(raw, list) else []:
                if not isinstance(item, dict) or not {"uid", "title", "start", "end"} <= item.keys():
                    continue
                if not all(isinstance(item[key], str) for key in ("uid", "title", "start", "end")):
                    continue  # битая строка (руками правили файл): сортировка по началу упала бы на типах
                clean = {key: item[key] if isinstance(item[key], str) else "" for key in names & item.keys()}
                events.append(CalEvent(**clean))
            # Один uid — одна встреча: дубли из битого файла или фида ломали правку и удаление
            # (get() находил первую, а в списке оставались две строки с одним адресом).
            by_uid = {event.uid: event for event in events}
            self._events = list(by_uid.values()) if len(by_uid) != len(events) else events
        return self._events

    def _save(self) -> None:
        write_atomic(self._path, json.dumps([asdict(event) for event in self._events or []], ensure_ascii=False, indent=1))

    def events(self) -> list[CalEvent]:
        """Все встречи по порядку — от самой ранней."""
        with self._lock:
            return sorted(self._load(), key=lambda event: _start_moment(event.start))

    def get(self, uid: str) -> CalEvent | None:
        with self._lock:
            return next((event for event in self._load() if event.uid == uid), None)

    def upsert(self, event: CalEvent) -> None:
        """Новая встреча — добавить, существующая — переписать (по uid)."""
        if not isinstance(event, CalEvent):
            return  # мусор вместо встречи не кладём: один None отравлял всё хранилище
        with self._lock:
            events = self._load()
            events[:] = [event if old.uid == event.uid else old for old in events]
            if not any(old.uid == event.uid for old in events):
                events.append(event)
            self._save()

    def delete(self, uid: str) -> bool:
        if not isinstance(uid, str):
            return False
        with self._lock:
            events = self._load()
            kept = [event for event in events if event.uid != uid]
            if len(kept) == len(events):
                return False
            self._events = kept
            self._save()
            return True

    def replace_calendar(self, calendar: str, events: list[CalEvent]) -> None:
        """Все встречи одного календаря заменить разом — так приходит синхронизация извне."""
        with self._lock:
            kept = [event for event in self._load() if event.calendar != calendar]
            # события мусором (не список или битые записи внутрь): синхронизация не падает, берём только валидные
            source = [e for e in events if isinstance(e, CalEvent)] if isinstance(events, (list, tuple)) else []
            fresh = {event.uid: event for event in source}  # сервер прислал дубль uid — оставляем последнюю копию
            self._events = kept + list(fresh.values())
            self._save()
