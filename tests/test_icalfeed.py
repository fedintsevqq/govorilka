"""Чужой календарь по ссылке: .ics разбирается, мусор не роняет, ссылки хранятся."""

import io
import json
import urllib.error
from datetime import datetime, timedelta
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


def test_fetch_survives_garbage_opener_and_timeout(monkeypatch):
    # открыватель мусором — обычный urlopen; таймаут мусором — обычный срок, а не TypeError
    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    seen = {}

    def fake_urlopen(request, context=None, timeout=None):
        seen["timeout"] = timeout
        return Response(SAMPLE.encode())

    monkeypatch.setattr(icalfeed.urllib.request, "urlopen", fake_urlopen)
    text = icalfeed.fetch("https://example.com/cal.ics", timeout="x", opener=123)
    assert "VEVENT" in text
    assert isinstance(seen["timeout"], float)
    assert "VEVENT" in text

    def broken(req, timeout=0):
        raise urllib.error.URLError("нет сети")

    with pytest.raises(ValueError, match="нет соединения с сервером"):
        icalfeed.fetch("https://example.com/cal.ics", opener=broken)


def test_feeds_file_with_bom_keeps_the_links(tmp_path):
    # BOM в файле ссылок (Блокнот): раньше список подключённых календарей молча оказывался пустым
    import json

    path = tmp_path / "feeds.json"
    path.write_bytes(b"\xef\xbb\xbf" + json.dumps(["https://cal.example/feed.ics"]).encode())
    assert icalfeed.load_feeds(path) == ["https://cal.example/feed.ics"]


def test_feed_list_rejects_non_list_json_top_level(tmp_path: Path):
    path = tmp_path / "feeds.json"
    for body in ("42", "null", '{"url":"https://example.com/cal.ics"}', '"https://example.com/cal.ics"'):
        path.write_text(body, encoding="utf-8")
        assert icalfeed.load_feeds(path) == []


def test_feed_list_round_trip(tmp_path: Path):
    path = tmp_path / "feeds.json"
    assert icalfeed.load_feeds(path) == []  # файла ещё нет
    path.write_text("{бито", encoding="utf-8")
    assert icalfeed.load_feeds(path) == []
    urls = ["https://cal.example/a.ics", "http://внутр.example/b.ics"]
    icalfeed.save_feeds(path, urls)
    assert icalfeed.load_feeds(path) == urls


def _stamp(moment: datetime) -> str:
    return moment.strftime("%Y%m%dT%H%M%S")


def _feed(*vevents: str) -> str:
    return "BEGIN:VCALENDAR\nVERSION:2.0\n" + "".join(vevents) + "END:VCALENDAR\n"


def _starts(events) -> list[datetime]:
    return [datetime.fromisoformat(event.start) for event in events]


def test_daily_recurrence_expands_to_count_with_stable_uids():
    from datetime import timedelta

    start = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
    ics = _feed(
        "BEGIN:VEVENT\nUID:standup-1\nSUMMARY:Стендап\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(hours=1))}\n"
        "RRULE:FREQ=DAILY;COUNT=5\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    assert len(events) == 5  # раньше повторяющаяся встреча показывалась один раз — в день первой
    assert _starts(events) == [start.astimezone() + timedelta(days=day) for day in range(5)]
    assert len({event.uid for event in events}) == 5  # у каждого дня свой устойчивый адрес
    assert all(event.title == "Стендап" for event in events)
    assert all(datetime.fromisoformat(event.end) - datetime.fromisoformat(event.start) == timedelta(hours=1)
               for event in events)


def test_weekly_recurrence_honours_byday():
    from datetime import timedelta

    today = datetime.now().date()
    monday = datetime.combine(today + timedelta(days=(7 - today.weekday()) % 7 or 7), datetime.min.time(), tzinfo=None)
    monday = monday.replace(hour=12)
    friday = monday + timedelta(days=4)
    ics = _feed(
        "BEGIN:VEVENT\nUID:review-1\nSUMMARY:Ревью\n"
        f"DTSTART:{_stamp(monday)}\nDTEND:{_stamp(monday.replace(hour=13))}\n"
        "RRULE:FREQ=WEEKLY;BYDAY=MO,FR;COUNT=4\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    assert _starts(events) == [moment.astimezone()
                               for moment in (monday, friday, monday + timedelta(weeks=1), friday + timedelta(weeks=1))]


def test_monthly_recurrence_and_until():
    from datetime import timedelta

    today = datetime.now().date()
    fifteenth = (datetime.combine(today, datetime.min.time()) + timedelta(days=32)).replace(day=15, hour=9)
    ics = _feed(
        "BEGIN:VEVENT\nUID:bill-1\nSUMMARY:Отчёт\n"
        f"DTSTART:{_stamp(fifteenth)}\nDTEND:{_stamp(fifteenth.replace(hour=10))}\n"
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=15;COUNT=3\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:run-1\nSUMMARY:Пробежка\n"
        f"DTSTART:{_stamp(fifteenth)}\nDTEND:{_stamp(fifteenth.replace(hour=10))}\n"
        f"RRULE:FREQ=DAILY;UNTIL={_stamp(fifteenth + timedelta(days=3))}\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    monthly = [event for event in events if event.uid.startswith("bill-1")]
    assert [start.day for start in _starts(monthly)] == [15, 15, 15]
    daily = [event for event in events if event.uid.startswith("run-1")]
    assert len(daily) == 4  # UNTIL включительно: день старта и ещё три


def test_recurrence_skips_exdate_and_applies_override():
    from datetime import timedelta

    today = datetime.now().date()
    monday = datetime.combine(today + timedelta(days=(7 - today.weekday()) % 7 or 7), datetime.min.time()).replace(hour=12)
    second = monday + timedelta(weeks=1)
    third = monday + timedelta(weeks=2)
    ics = _feed(
        "BEGIN:VEVENT\nUID:plan-1\nSUMMARY:Планёрка\n"
        f"DTSTART:{_stamp(monday)}\nDTEND:{_stamp(monday.replace(hour=13))}\n"
        "RRULE:FREQ=WEEKLY;COUNT=3\n"
        f"EXDATE:{_stamp(third)}\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:plan-1\nSUMMARY:Планёрка перенесена\n"
        f"RECURRENCE-ID:{_stamp(second)}\nDTSTART:{_stamp(second.replace(hour=15))}\n"
        f"DTEND:{_stamp(second.replace(hour=16))}\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    by_title = {event.title: event for event in events}
    assert set(by_title) == {"Планёрка", "Планёрка перенесена"}  # третьей встречи нет — её отменили исключением
    assert _starts([by_title["Планёрка"]]) == [monday.astimezone()]  # второй понедельник заменён переносом, не дублируется
    moved = datetime.fromisoformat(by_title["Планёрка перенесена"].start)
    assert (moved.date(), moved.hour) == (second.date(), 15)


def test_broken_monthly_recurrence_does_not_spin_forever():
    ics = _feed(
        "BEGIN:VEVENT\nUID:broken-month-0\nSUMMARY:Сломанное правило\n"
        "DTSTART:20200101T120000\nDTEND:20200101T130000\n"
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=0\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:broken-month-32\nSUMMARY:Сломанное правило\n"
        "DTSTART:20200101T120000\nDTEND:20200101T130000\n"
        "RRULE:FREQ=MONTHLY;BYMONTHDAY=32\nEND:VEVENT\n"
    )
    assert icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics") == []


def test_events_at_year_9999_boundary_are_parsed():
    ics = _feed(
        "BEGIN:VEVENT\nUID:far-future\nSUMMARY:Самая далёкая\n"
        "DTSTART:99991231T235959Z\nDTEND:99991231T235959Z\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:far-day\nSUMMARY:Далёкая целый день\n"
        "DTSTART:99991231\nDTEND:99991231\nEND:VEVENT\n"
    )
    titles = {event.title for event in icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")}
    assert titles == {"Самая далёкая", "Далёкая целый день"}


def test_duration_is_used_when_dtend_is_absent():
    ics = _feed(
        "BEGIN:VEVENT\nUID:dur-1\nSUMMARY:Долгая\n"
        "DTSTART:20261221T120000\nDURATION:P1DT8H\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:dur-2\nSUMMARY:Короткая\n"
        "DTSTART:20261221T120000\nDURATION:PT30M\nEND:VEVENT\n"
        "BEGIN:VEVENT\nUID:dur-3\nSUMMARY:Битый срок\n"
        "DTSTART:20261221T120000\nDURATION:мусор\nEND:VEVENT\n"
    )
    events = {event.uid: event for event in icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")}
    assert events["dur-1"].end.startswith("2026-12-22T20:00")  # сутки и восемь часов, а не час по умолчанию
    assert events["dur-2"].end.startswith("2026-12-21T12:30")
    assert events["dur-3"].end.startswith("2026-12-21T13:00")  # мусорный срок — прежний запасной час


def _last_weekday(year, month):
    import calendar

    day = datetime(year, month, calendar.monthrange(year, month)[1], 12)
    while day.weekday() >= 5:  # суббота/воскресенье → назад к пятнице
        day -= timedelta(days=1)
    return day


def test_bysetpos_picks_last_weekday_of_the_month():
    # «последнее рабочее утро месяца»: BYDAY по всем будням + BYSETPOS=-1 — только один день в месяц.
    # Даты — от сегодня: окно показа повторов движется с календарём, захардкоженное умирает по сроку
    today = datetime.now().date()
    expected = []
    year, month = today.year, today.month
    for _ in range(3):
        expected.append(_last_weekday(year, month))
        month += 1
        if month > 12:
            month, year = 1, year + 1
    first = expected[0]
    ics = _feed(
        "BEGIN:VEVENT\nUID:sp-1\nSUMMARY:Последний будний\n"
        f"DTSTART:{_stamp(first)}\nDTEND:{_stamp(first.replace(hour=13))}\n"
        "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-1;COUNT=3\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    assert [event.start[:10] for event in events] == [day.date().isoformat() for day in expected]


def test_bysetpos_yearly_applies_to_the_whole_year_set():
    # второй понедельник года: BYSETPOS работает по набору всего года, а не по месяцам
    # (по месяцам вышло бы по второму понедельнику каждого месяца — двенадцать встреч).
    # Якорь — январь следующего года: окно повторов (now+366д) всегда отпускает ровно одну встречу
    year = datetime.now().year + 1
    first_monday = datetime(year, 1, 1, 12) + timedelta(days=(7 - datetime(year, 1, 1).weekday()) % 7)
    second_monday = first_monday + timedelta(weeks=1)
    ics = _feed(
        "BEGIN:VEVENT\nUID:sp-2\nSUMMARY:Второй понедельник года\n"
        f"DTSTART:{_stamp(second_monday)}\nDTEND:{_stamp(second_monday.replace(hour=13))}\n"
        "RRULE:FREQ=YEARLY;BYDAY=MO;BYSETPOS=2;COUNT=12\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    assert [event.start[:10] for event in events] == [second_monday.date().isoformat()]  # следующий — уже за окном показа


def test_dtstart_is_not_duplicated_when_rule_starts_earlier_in_the_month():
    # правило даёт дни раньше DTSTART в том же месяце: первый экземпляр раньше дублировался.
    # Старт — последний будний день текущего месяца; считаем три будня от него, минуя выходные
    today = datetime.now().date()
    start = _last_weekday(today.year, today.month)
    expected = [start]
    cursor = start
    while len(expected) < 3:
        cursor += timedelta(days=1)
        if cursor.weekday() < 5:
            expected.append(cursor)
    ics = _feed(
        "BEGIN:VEVENT\nUID:dup-start\nSUMMARY:Все будни\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start.replace(hour=13))}\n"
        "RRULE:FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;COUNT=3\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    assert [event.start[:10] for event in events] == [day.date().isoformat() for day in expected]
    assert len({event.uid for event in events}) == 3


def test_rdate_adds_extra_occurrences():
    # Даты от сегодня: окно показа (now−31д … now+366д) движется, захардкоженное «далёкое» RDATE
    # со временем попадает в окно — тест падал, едва до него докатывался календарь
    tomorrow = datetime.now().date() + timedelta(days=1)
    start = datetime(tomorrow.year, tomorrow.month, min(tomorrow.day, 28), 12)
    monthly_second = start.replace(year=start.year + (start.month == 12), month=start.month % 12 + 1)
    near = start + timedelta(days=10)   # RDATE внутри окна — между экземплярами правила
    far = start + timedelta(days=400)   # RDATE за горизонтом окна — мимо
    ics = _feed(
        "BEGIN:VEVENT\nUID:rd-1\nSUMMARY:С запасом\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start.replace(hour=13))}\n"
        f"RRULE:FREQ=MONTHLY;COUNT=2\nRDATE:{_stamp(near)},{_stamp(far)}\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    expected = [start.date().isoformat(), near.date().isoformat(), monthly_second.date().isoformat()]
    assert [event.start[:10] for event in events] == expected


def test_cancelled_recurring_event_shows_nothing():
    from datetime import timedelta

    start = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
    ics = _feed(
        "BEGIN:VEVENT\nUID:dead-1\nSUMMARY:Отменённая\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(hours=1))}\n"
        "STATUS:CANCELLED\nRRULE:FREQ=DAILY;COUNT=5\nEND:VEVENT\n"
    )
    assert icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics") == []


def test_cancelled_single_event_shows_nothing():
    # отменённая одиночная встреча раньше показывалась как обычная
    start = datetime.now().replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=1)
    ics = _feed(
        "BEGIN:VEVENT\nUID:dead-2\nSUMMARY:Отменённая\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(hours=1))}\n"
        "STATUS:CANCELLED\nEND:VEVENT\n"
    )
    assert icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics") == []


def test_hourly_and_minutely_recurrence_expand_to_count():
    # раньше HOURLY/MINUTELY молча показывали только встречу из DTSTART
    start = datetime.now().replace(second=0, microsecond=0) + timedelta(hours=2)
    hourly = _feed(
        "BEGIN:VEVENT\nUID:hourly\nSUMMARY:Каждый час\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(minutes=15))}\n"
        "RRULE:FREQ=HOURLY;COUNT=3\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(hourly, calendar="cal")
    assert len(events) == 3
    assert _starts(events)[1] - _starts(events)[0] == timedelta(hours=1)
    minutely = _feed(
        "BEGIN:VEVENT\nUID:minutely\nSUMMARY:Каждую минуту\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(minutes=15))}\n"
        "RRULE:FREQ=MINUTELY;COUNT=5\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(minutely, calendar="cal")
    assert len(events) == 5
    assert _starts(events)[4] - _starts(events)[0] == timedelta(minutes=4)


def test_old_minutely_series_with_exhausted_count_shows_nothing():
    # серия началась давно и её COUNT давно вышел: не перебираем все минуты до окна
    start = datetime.now().replace(second=0, microsecond=0) - timedelta(days=40)
    ics = _feed(
        "BEGIN:VEVENT\nUID:old-min\nSUMMARY:Старая\n"
        f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(minutes=1))}\n"
        "RRULE:FREQ=MINUTELY;COUNT=10\nEND:VEVENT\n"
    )
    assert icalfeed.parse_ics(ics, calendar="cal") == []


def test_bysetpos_zero_means_an_empty_set_not_the_whole_period():
    # BYSETPOS=0 раньше отбрасывался, и серия разворачивалась всеми буднями
    start = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0) + timedelta(days=1)
    for freq in ("WEEKLY", "MONTHLY"):
        ics = _feed(
            "BEGIN:VEVENT\nUID:sp-zero\nSUMMARY:Пустой набор\n"
            f"DTSTART:{_stamp(start)}\nDTEND:{_stamp(start + timedelta(hours=1))}\n"
            f"RRULE:FREQ={freq};BYDAY=MO,TU,WE,TH,FR;BYSETPOS=0;COUNT=5\nEND:VEVENT\n"
        )
        events = icalfeed.parse_ics(ics, calendar="cal")
        assert [event.start[:10] for event in events] == [start.date().isoformat()]  # только DTSTART


def test_literal_backslash_before_n_is_not_turned_into_a_newline():
    ics = _feed(
        "BEGIN:VEVENT\nUID:bs-1\nSUMMARY:C:\\\\new folder\n"
        "DTSTART:20261221T120000\nDTEND:20261221T130000\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="cal")
    assert events[0].title == "C:\\new folder"


def test_windows_timezone_names_are_understood():
    # Outlook: TZID=Eastern Standard Time — раньше пояс молча считался местным
    ics = _feed(
        "BEGIN:VEVENT\nUID:win-tz\nSUMMARY:Из Outlook\n"
        "DTSTART;TZID=Eastern Standard Time:20261221T150000\n"
        "DTEND;TZID=Eastern Standard Time:20261221T160000\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="cal")
    assert events[0].start.endswith("-05:00")  # декабрь в Нью-Йорке — EST


def test_huge_interval_does_not_crash_the_feed():
    # INTERVAL в миллиард лет раньше ронял разбор всего календаря OverflowError из timedelta
    for rrule in ("FREQ=DAILY;INTERVAL=999999999999999999;COUNT=3", "FREQ=WEEKLY;INTERVAL=999999999999999999;COUNT=3"):
        ics = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:20261220T100000\n"
               f"RRULE:{rrule}\nSUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
        events = icalfeed.parse_ics(ics, datetime(2026, 12, 19))
        assert [event.title for event in events] == ["x"]


def test_secondly_recurrence_expands_like_other_frequencies():
    ics = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:20261220T100000\n"
           "RRULE:FREQ=SECONDLY;COUNT=3\nSUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
    events = icalfeed.parse_ics(ics, datetime(2026, 12, 19))
    assert [event.start for event in events] == [
        "2026-12-20T10:00:00+00:00", "2026-12-20T10:00:01+00:00", "2026-12-20T10:00:02+00:00",
    ]


def test_fractional_seconds_are_accepted():
    # фиды с дробными секундами («…T100000.5») раньше теряли событие целиком
    for stamp, tail in (("20261220T100000.5", "10:00:00.5"), ("20261220T100000.123Z", "10:00:00.123")):
        ics = (f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:{stamp}\n"
               "SUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
        events = icalfeed.parse_ics(ics, datetime(2026, 12, 19))
        assert len(events) == 1 and tail in events[0].start


def test_lowercase_z_and_space_separator_dates_are_accepted():
    # фиды с маленькой «z» и с пробелом вместо «T» раньше теряли событие целиком
    for stamp in ("20261220T100000z", "20261220 100000"):
        ics = (f"BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:{stamp}\n"
               "SUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
        events = icalfeed.parse_ics(ics, "Календарь")
        assert len(events) == 1 and "2026-12-20T10:00:00" in events[0].start


def test_named_zero_duration_is_not_inflated_to_an_hour():
    # названный DTEND=DTSTART — событие-мгновение, а не час «по умолчанию»
    ics = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:20261220T100000\nDTEND:20261220T100000\n"
           "SUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
    events = icalfeed.parse_ics(ics, "Календарь")
    assert len(events) == 1 and events[0].end == events[0].start


def test_garbage_until_shows_master_only():
    # битый UNTIL раньше разворачивался в год фантомных встреч до горизонта окна
    ics = ("BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:x\nDTSTART:20261220T100000\n"
           "RRULE:FREQ=DAILY;UNTIL=когда-нибудь\nSUMMARY:x\nEND:VEVENT\nEND:VCALENDAR\n")
    events = icalfeed.parse_ics(ics, "Календарь")
    assert len(events) == 1 and events[0].start.startswith("2026-12-20")


def test_fetch_non_string_url_is_russian_value_error():
    # None/число вместо ссылки — та же подсказка про http, а не AttributeError на lower
    for url in (None, 123):
        with pytest.raises(ValueError, match="http"):
            icalfeed.fetch(url)


def test_date_at_year_boundary_survives_value_error_from_astimezone(monkeypatch):
    # Python 3.12 на границе года бросает из astimezone() ValueError (а не OverflowError):
    # событие-дата на 31.12.9999 не должно теряться из-за пояса окружения
    import datetime as dtmod

    class Boom(dtmod.datetime):
        def astimezone(self, tz=None):  # noqa: ARG002 — поведение 3.12 у края года
            raise ValueError("year 10000 is out of range")

    monkeypatch.setattr(icalfeed, "datetime", Boom)
    out = icalfeed._parse_dt({}, "99991231")
    assert out is not None and out.year == 9999


def test_load_and_save_feeds_survive_garbage(tmp_path):
    # путь/список мусором: пустой список и валидный JSON, а не AttributeError на read_text
    assert icalfeed.load_feeds(123) == []
    assert icalfeed.load_feeds(None) == []
    assert icalfeed.load_feeds("нет-такого.json") == []
    target = tmp_path / "feeds.json"
    icalfeed.save_feeds(target, "строка")
    assert json.loads(target.read_text(encoding="utf-8")) == []
    icalfeed.save_feeds(target, [123, "https://example.com/x.ics"])
    assert icalfeed.load_feeds(target) == ["https://example.com/x.ics"]


def test_parse_ics_survives_garbage_text():
    # текст мусором/байтами: пустой список (байты декодируются), а не AttributeError/TypeError
    assert icalfeed.parse_ics(None, "cal") == []
    assert icalfeed.parse_ics(123, "cal") == []
    assert icalfeed.parse_ics(b"BEGIN:VCALENDAR\r\nEND:VCALENDAR", "cal") == []


def test_recurrence_skips_several_exdate_lines():
    # аудит C-02: несколько строк EXDATE в одном событии — исключаются все названные даты, а не только последняя
    from datetime import timedelta

    today = datetime.now().date()
    monday = datetime.combine(today + timedelta(days=(7 - today.weekday()) % 7 or 7), datetime.min.time()).replace(hour=12)
    second, third = monday + timedelta(weeks=1), monday + timedelta(weeks=2)
    ics = _feed(
        "BEGIN:VEVENT\nUID:plan-multi\nSUMMARY:Планёрка\n"
        f"DTSTART:{_stamp(monday)}\nDTEND:{_stamp(monday.replace(hour=13))}\n"
        "RRULE:FREQ=WEEKLY;COUNT=4\n"
        f"EXDATE:{_stamp(second)}\nEXDATE:{_stamp(third)}\nEND:VEVENT\n"
    )
    events = icalfeed.parse_ics(ics, calendar="https://cal.example/f.ics")
    starts = _starts(events)
    assert second.astimezone() not in starts
    assert third.astimezone() not in starts
    assert len(starts) == 2
