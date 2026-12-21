"""Чужой календарь по ссылке: .ics разбирается, мусор не роняет, ссылки хранятся."""

import io
import urllib.error
from datetime import datetime
from pathlib import Path

import pytest

from govorilka import icalfeed

SAMPLE = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Yandex//Calendar//EN
BEGIN:VEVENT
UID:yandex-1
SUMMARY:Планёрка\\, отдел
DTSTART;TZID=Europe/Moscow:20261221T150000
DTEND;TZID=Europe/Moscow:20261221T160000
LOCATION:Переговорная
DESCRIPTION:Разобрать планы на неделю — длинная строка скле
 иваю
 ся автоматически
END:VEVENT
BEGIN:VEVENT
UID:yandex-2
SUMMARY:День рождения Ани
DTSTART;VALUE=DATE:20261224
DTEND;VALUE=DATE:20261225
END:VEVENT
END:VCALENDAR
"""


def test_events_are_parsed_with_times_zones_and_escapes():
    events = icalfeed.parse_ics(SAMPLE, calendar="https://cal.example/feed.ics")
    assert len(events) == 2
    first = events[0]
    assert first.title == "Планёрка, отдел"  # экранирование запятой
    assert first.location == "Переговорная"
    assert "автоматически" in first.notes  # свёрнутая строка склеена
    start = datetime.fromisoformat(first.start)
    assert (start.hour, start.minute) == (15, 0)
    assert start.tzinfo is not None  # пояс встречи сохранён
    assert first.calendar == "https://cal.example/feed.ics"
    assert first.source == "ics:https://cal.example/feed.ics"
    all_day = events[1]
    assert all_day.title == "День рождения Ани"
    assert datetime.fromisoformat(all_day.start).hour == 0  # весь день — от полуночи


def test_utc_and_missing_end_are_handled():
    text = (
        "BEGIN:VCALENDAR\r\nBEGIN:VEVENT\r\nUID:1\r\nSUMMARY:Созвон\r\n"
        "DTSTART:20261221T130000Z\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    events = icalfeed.parse_ics(text, calendar="cal")
    assert len(events) == 1
    start = datetime.fromisoformat(events[0].start)
    assert start.tzinfo is not None
    end = datetime.fromisoformat(events[0].end)
    assert (end - start).total_seconds() == 3600  # конец не назван — час


def test_garbage_and_events_without_date_are_skipped():
    assert icalfeed.parse_ics("просто текст, не календарь", calendar="cal") == []
    text = "BEGIN:VCALENDAR\nBEGIN:VEVENT\nSUMMARY:Без даты\nEND:VEVENT\nEND:VCALENDAR"
    assert icalfeed.parse_ics(text, calendar="cal") == []


def test_fetch_checks_the_scheme_and_reports_network_trouble():
    with pytest.raises(ValueError, match="http"):
        icalfeed.fetch("ftp://example.com/cal.ics")

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    text = icalfeed.fetch("https://example.com/cal.ics", opener=lambda req, timeout=0: Response(SAMPLE.encode()))
    assert "VEVENT" in text

    def broken(req, timeout=0):
        raise urllib.error.URLError("нет сети")

    with pytest.raises(ValueError, match="нет сети"):
        icalfeed.fetch("https://example.com/cal.ics", opener=broken)


def test_feed_list_round_trip(tmp_path: Path):
    path = tmp_path / "feeds.json"
    assert icalfeed.load_feeds(path) == []  # файла ещё нет
    path.write_text("{бито", encoding="utf-8")
    assert icalfeed.load_feeds(path) == []
    urls = ["https://cal.example/a.ics", "http://внутр.example/b.ics"]
    icalfeed.save_feeds(path, urls)
    assert icalfeed.load_feeds(path) == urls
