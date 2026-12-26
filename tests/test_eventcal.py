"""Свой календарь: файл встреч переживает перезапуск, правки и чужие календари."""

import json
from datetime import datetime
from pathlib import Path

import pytest

from govorilka.eventcal import CalendarStore, CalEvent, parse_fields


def test_fields_round_trip_through_a_store(tmp_path):
    store = CalendarStore(tmp_path / "calendar.json")
    event = parse_fields({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00"})
    store.upsert(event)

    fresh = CalendarStore(tmp_path / "calendar.json")
    loaded = fresh.events()
    assert len(loaded) == 1
    assert loaded[0].title == "Планёрка"
    assert loaded[0].start.startswith("2026-12-21T15:00")
    assert "+0" in loaded[0].start or loaded[0].start.endswith("Z")  # пояс компьютера сохранён


def test_upsert_updates_by_uid_and_delete_removes(tmp_path):
    store = CalendarStore(tmp_path / "calendar.json")
    event = parse_fields({"title": "Встреча", "date": "21.12.2026", "startTime": "10:00", "endTime": "11:00"})
    store.upsert(event)
    store.upsert(parse_fields({**{"title": "Встреча перенесена", "date": "22.12.2026",
                                 "startTime": "10:00", "endTime": "11:00"}, "uid": event.uid}))
    assert [e.title for e in store.events()] == ["Встреча перенесена"]
    assert store.delete(event.uid) is True
    assert store.events() == []
    assert store.delete("нет-такого") is False


def test_replace_calendar_leaves_other_calendars_alone(tmp_path):
    store = CalendarStore(tmp_path / "calendar.json")
    store.upsert(CalEvent(uid="mine", title="Своя", start="2026-12-21T10:00:00+03:00", end="2026-12-21T11:00:00+03:00"))
    store.replace_calendar("ics:Яндекс", [CalEvent(uid="y1", title="Из Яндекса", start="2026-12-22T10:00:00+03:00",
                                                   end="2026-12-22T11:00:00+03:00", source="ics:Яндекс",
                                                   calendar="ics:Яндекс")])
    store.replace_calendar("ics:Яндекс", [CalEvent(uid="y2", title="Из Яндекса снова",
                                                   start="2026-12-23T10:00:00+03:00", end="2026-12-23T11:00:00+03:00",
                                                   source="ics:Яндекс", calendar="ics:Яндекс")])
    titles = {event.uid for event in store.events()}
    assert titles == {"mine", "y2"}  # своя встреча цела, старая чужая заменена новой


def test_broken_file_does_not_break_the_store(tmp_path):
    path = tmp_path / "calendar.json"
    path.write_text("{ это не json", encoding="utf-8")
    assert CalendarStore(path).events() == []


def test_wrong_field_types_in_file_do_not_break_the_store(tmp_path):
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps([
        {"uid": 123, "title": "Битый uid", "start": "2026-12-21T15:00:00", "end": "2026-12-21T16:00:00"},
        {"uid": "none-start", "title": "Без начала", "start": None, "end": "2026-12-21T16:00:00"},
        {"uid": "int-start", "title": "Число вместо даты", "start": 5, "end": "2026-12-21T16:00:00"},
        {"uid": "ok", "title": "Нормальная", "start": "2026-12-21T15:00:00", "end": "2026-12-21T16:00:00",
         "notes": 42, "href": None},
    ]), encoding="utf-8")
    events = CalendarStore(path).events()
    assert [event.uid for event in events] == ["ok"]  # битые строки пропущены, сортировка не падает
    assert events[0].notes == "" and events[0].href == ""  # чужие типы в необязательных полях — пустые строки


def test_duplicate_uids_collapse_to_one_event(tmp_path):
    # фид с двумя VEVENT с одним UID: раньше в календаре жили две строки, а правилась всегда первая
    path = tmp_path / "calendar.json"
    path.write_text(json.dumps([
        {"uid": "dup", "title": "Первая", "start": "2026-12-21T10:00:00", "end": "2026-12-21T11:00:00"},
        {"uid": "dup", "title": "Вторая", "start": "2026-12-21T12:00:00", "end": "2026-12-21T13:00:00"},
    ]), encoding="utf-8")
    store = CalendarStore(path)
    assert [(e.uid, e.title) for e in store.events()] == [("dup", "Вторая")]  # последняя копия побеждает
    store.replace_calendar("caldav:X", [
        CalEvent(uid="d", title="Раз", start="2026-12-22T10:00:00", end="2026-12-22T11:00:00", calendar="caldav:X"),
        CalEvent(uid="d", title="Два", start="2026-12-22T12:00:00", end="2026-12-22T13:00:00", calendar="caldav:X"),
    ])
    assert [e.title for e in store.events() if e.uid == "d"] == ["Два"]


def test_parse_fields_explains_mistakes_in_russian():
    with pytest.raises(ValueError, match="Не разобрал дату"):
        parse_fields({"title": "x", "date": "завтра", "startTime": "10:00", "endTime": "11:00"})
    with pytest.raises(ValueError, match="Не разобрал время"):
        parse_fields({"title": "x", "date": "21.12.2026", "startTime": "пол второго", "endTime": "11:00"})
    with pytest.raises(ValueError, match="позже начала"):
        parse_fields({"title": "x", "date": "21.12.2026", "startTime": "11:00", "endTime": "10:00"})


def test_parse_fields_keeps_local_time_and_fills_defaults():
    event = parse_fields({"title": "", "date": "21.12.2026", "startTime": "9:5", "endTime": "10:00"})
    start = datetime.fromisoformat(event.start)
    assert (start.hour, start.minute) == (9, 5)
    assert start.tzinfo is not None
    assert event.title == "Встреча"
    assert event.uid and event.source == "local"


def test_written_file_is_valid_json(tmp_path):
    store = CalendarStore(tmp_path / "calendar.json")
    store.upsert(parse_fields({"title": "Дело", "date": "21.12.2026", "startTime": "10:00", "endTime": "11:00"}))
    raw = json.loads((tmp_path / "calendar.json").read_text(encoding="utf-8"))
    assert raw[0]["title"] == "Дело"


def test_events_sort_by_moment_across_timezones(tmp_path):
    # 12:00 в +03:00 — это 09:00Z: раньше встречи в 10:00Z, хотя по строке «12:00+03:00» позже «10:00Z»
    store = CalendarStore(tmp_path / "calendar.json")
    store.upsert(CalEvent(uid="z", title="10Z", start="2026-12-20T10:00:00+00:00", end="2026-12-20T11:00:00+00:00"))
    store.upsert(CalEvent(uid="p", title="12+03", start="2026-12-20T12:00:00+03:00", end="2026-12-20T13:00:00+03:00"))
    assert [event.uid for event in store.events()] == ["p", "z"]


def test_events_sort_puts_unreadable_start_last(tmp_path):
    # битая строка начала (файл правили руками) не должна ронять сортировку
    store = CalendarStore(tmp_path / "calendar.json")
    store.upsert(CalEvent(uid="ok", title="Норма", start="2026-12-20T10:00:00+00:00", end="2026-12-20T11:00:00+00:00"))
    store.upsert(CalEvent(uid="bad", title="Битая", start="0000-не дата", end="тоже"))  # по строке сортировалась первой
    assert [event.uid for event in store.events()] == ["ok", "bad"]


def test_calendar_file_with_bom_is_read(tmp_path):
    # Блокнот добавляет BOM: раньше календарь молча оказывался пустым
    path = tmp_path / "calendar.json"
    raw = json.dumps([{"uid": "1", "title": "Встреча", "start": "2026-12-20T10:00:00+00:00",
                       "end": "2026-12-20T11:00:00+00:00"}], ensure_ascii=False).encode("utf-8")
    path.write_bytes(b"\xef\xbb\xbf" + raw)
    store = CalendarStore(path)
    assert [event.title for event in store.events()] == ["Встреча"]


def test_parse_fields_non_dict_is_human_value_error():
    # не-словарь вместо данных редактора — обещанный ValueError с человеческим текстом, а не AttributeError на get
    for data in (None, "строка", [1, 2]):
        with pytest.raises(ValueError, match="Нет данных"):
            parse_fields(data)


def test_store_survives_garbage_upsert_and_delete(tmp_path):
    # мусорный upsert раньше отравлял всё хранилище None-ом и ломал последующие чтения;
    # delete(None) — просто «не было такой встречи»
    store = CalendarStore(tmp_path / "cal.json")
    store.upsert(None)
    assert store.delete(None) is False
    assert store.events() == []
    event = parse_fields({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00"})
    store.upsert(event)
    assert [e.uid for e in store.events()] == [event.uid]


def test_replace_calendar_survives_garbage_events(tmp_path):
    # события мусором: синхронизация не падает, битые записи отфильтрованы
    store = CalendarStore(tmp_path / "cal.json")
    event = parse_fields({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00", "calendar": "cal"})
    store.replace_calendar("cal", [None, 123, event])
    assert [e.uid for e in store.events()] == [event.uid]
    store.replace_calendar("cal", None)  # не список — календарь заменён пустым, без TypeError
    assert store.events() == []


def test_calendar_store_accepts_string_path_and_rejects_garbage(tmp_path):
    # путь строкой от вызывающего — нормальный случай; совсем мусор — русская ValueError при создании
    store = CalendarStore(str(tmp_path / "cal.json"))
    assert store.events() == []
    event = parse_fields({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00"})
    store.upsert(event)
    assert [e.uid for e in CalendarStore(str(tmp_path / "cal.json")).events()] == [event.uid]
    with pytest.raises(ValueError, match="Не указан файл календаря"):
        CalendarStore(None)
    with pytest.raises(ValueError, match="Не указан файл календаря"):
        CalendarStore(123)
