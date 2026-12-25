"""CalDAV: сервер разбирается, события приходят с адресами, ошибки — по-человечески."""

import urllib.error
from datetime import datetime

import pytest

from govorilka import caldav
from govorilka.eventcal import CalEvent

ROOT_XML = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:response><d:href>/</d:href></d:response>
  <d:response><d:href>/calendars/user/main/</d:href></d:response>
</d:multistatus>"""

COLLECTION_XML = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/calendars/user/main/</d:href>
    <d:propstat>
      <d:prop>
        <d:displayname>Основной</d:displayname>
        <d:resourcetype><d:collection/><c:calendar/></d:resourcetype>
      </d:prop>
    </d:propstat>
  </d:response>
</d:multistatus>"""

EVENTS_XML = """<?xml version="1.0"?>
<d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:response>
    <d:href>/calendars/user/main/abc.ics</d:href>
    <d:propstat>
      <d:prop>
        <d:getetag>"42"</d:getetag>
        <c:calendar-data>BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:abc
SUMMARY:Встреча с поставщиком
DTSTART:20261221T150000Z
DTEND:20261221T160000Z
END:VEVENT
END:VCALENDAR</c:calendar-data>
      </d:prop>
    </d:propstat>
  </d:response>
</d:multistatus>"""


class FakeResponse:
    def __init__(self, data: bytes):
        self._data = data

    def read(self, size: int = -1) -> bytes:
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeServer:
    """Отвечает по паре «метод, адрес» — так в тестах живёт настоящий CalDAV."""

    def __init__(self, routes: dict[tuple[str, str], bytes | Exception]):
        self.routes = routes
        self.seen: list[tuple[str, str]] = []

    def __call__(self, request, timeout: float = 0):
        key = (request.get_method(), request.full_url)
        self.seen.append(key)
        if key not in self.routes:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        result = self.routes[key]
        if isinstance(result, Exception):
            raise result
        return FakeResponse(result)


def test_discover_finds_calendar_collections():
    server = FakeServer({
        ("PROPFIND", "https://dav.example/"): ROOT_XML,
        ("PROPFIND", "https://dav.example/calendars/user/main/"): COLLECTION_XML,
    })
    collections = caldav.discover("https://dav.example", "user@example.com", "пароль", open_url=server)
    assert [c.url for c in collections] == ["https://dav.example/calendars/user/main/"]
    assert collections[0].name == "Основной"


def test_discover_rejects_a_bad_url_in_russian_before_any_request():
    # ссылка без схемы/хоста: русский отказ до всякой сети, а не английский «unknown url type» от urllib
    calls = []

    def spy(request, timeout=None):
        calls.append(request)
        raise AssertionError("сеть не должна вызываться для битого адреса")

    for url in ("", "не адрес", "ftp://example.com/cal", "http://", "://пусто"):
        with pytest.raises(ValueError, match="адрес календаря"):
            caldav.discover(url, "user", "pw", open_url=spy)
    assert calls == []


def test_discover_survives_garbage_transport():
    # транспорт мусором: русский отказ, а не английский TypeError «object is not callable» человеку
    with pytest.raises(ValueError, match="непонятный"):
        caldav.discover("https://dav.example", "user", "pw", open_url=object())
    with pytest.raises(ValueError, match="непонятный"):
        caldav.discover("https://dav.example", "user", "pw", open_url=lambda req, timeout=None: 123)


def test_discover_survives_a_server_answering_garbage():
    # сервер (или прокси перед ним) отвечает не XML: раньше ParseError пробивал discover насквозь
    server = FakeServer({("PROPFIND", "https://dav.example/"): "<not xml"})
    collections = caldav.discover("https://dav.example", "user", "pw", open_url=server)
    assert [c.url for c in collections] == ["https://dav.example/"]  # запасной вариант: сам адрес как календарь


def test_fetch_events_keeps_the_address_of_each_event():
    server = FakeServer({("REPORT", "https://dav.example/calendars/user/main/"): EVENTS_XML})
    collection = caldav.CalCollection(url="https://dav.example/calendars/user/main/", name="Основной")
    events = caldav.fetch_events(collection, "user", "pass", open_url=server)
    assert len(events) == 1
    event = events[0]
    assert event.title == "Встреча с поставщиком"
    assert event.href == "https://dav.example/calendars/user/main/abc.ics"
    assert event.calendar == "caldav:https://dav.example/calendars/user/main/"
    assert datetime.fromisoformat(event.start).hour in (15, 18)  # UTC → местное, часовой пояс честно переехал


def test_wrong_password_is_explained_in_russian():
    error = urllib.error.HTTPError("https://dav.example/", 401, "Unauthorized", {}, None)
    server = FakeServer({("PROPFIND", "https://dav.example/"): error})
    with pytest.raises(ValueError, match="логин или пароль"):
        caldav.discover("https://dav.example", "user", "wrong", open_url=server)


def test_unreachable_caldav_is_explained_without_english():
    # «Календарь не отвечает: [Errno 111] Connection refused» — английский в окне подключения
    error = urllib.error.URLError(ConnectionRefusedError("Connection refused"))
    server = FakeServer({("PROPFIND", "https://dav.example/"): error})
    with pytest.raises(ValueError) as caught:
        caldav.discover("https://dav.example", "user", "pass", open_url=server)
    assert "Connection refused" not in str(caught.value)
    assert "не отвечает" in str(caught.value)


def test_event_to_ics_round_trips_through_the_parser():
    event = CalEvent(
        uid="uid-1",
        title="Планёрка, отдел",
        start="2026-12-21T15:00:00+03:00",
        end="2026-12-21T16:00:00+03:00",
        notes="Обсудить планы",
        location="Переговорная",
    )
    text = caldav.event_to_ics(event)
    assert "DTSTART:20261221T120000Z" in text  # 15:00 по Москве — 12:00 UTC
    assert "Планёрка\\, отдел" in text  # запятая экранирована
    from govorilka.icalfeed import parse_ics

    parsed = parse_ics(text, calendar="caldav:https://dav.example/cal/")
    assert len(parsed) == 1
    assert parsed[0].title == "Планёрка, отдел"
    assert parsed[0].notes == "Обсудить планы"


def test_event_to_ics_folds_long_lines_and_round_trips():
    # аудит D-03: RFC 5545 требует от генератора сворачивать строки длиннее 75 октетов
    # (CRLF + пробел) — строгие CalDAV-серверы длинные строки могут отклонять;
    # развёртка парсера при этом обязана вернуть исходный текст как был
    event = CalEvent(
        uid="uid-fold",
        title=("Длинный заголовок встречи для обсуждения планов " * 4).strip(),  # <200 символов: парсер режет длиннее
        start="2026-12-21T15:00:00+03:00",
        end="2026-12-21T16:00:00+03:00",
        notes=("Подробное описание задачи с деталями и сроками. " * 30).strip(),
    )
    text = caldav.event_to_ics(event)
    assert all(len(line.encode("utf-8")) <= 75 for line in text.split("\r\n") if line)
    from govorilka.icalfeed import parse_ics

    parsed = parse_ics(text, calendar="caldav:https://dav.example/cal/")
    assert len(parsed) == 1
    assert parsed[0].title == event.title
    assert parsed[0].notes == event.notes


def test_event_to_ics_escapes_a_lone_carriage_return():
    # одиночный \r раньше оставался сырым CR посреди строки ICS
    event = CalEvent(
        uid="uid-cr",
        title="Первая\rВторая",
        start="2026-12-21T15:00:00+03:00",
        end="2026-12-21T16:00:00+03:00",
        notes="Строка\rс возвратом",
    )
    text = caldav.event_to_ics(event)
    assert text.replace("\r\n", "").find("\r") == -1  # голых CR не осталось
    assert "Первая\\nВторая" in text  # экранированы как перевод строки


def test_event_to_ics_bad_date_is_explained_in_russian():
    event = CalEvent(uid="uid-bad", title="Встреча", start="мусор", end="2026-12-21T16:00:00+03:00")
    with pytest.raises(ValueError) as caught:
        caldav.event_to_ics(event)
    assert "Не разобрал начало встречи" in str(caught.value)
    assert "Invalid isoformat" not in str(caught.value)


def test_delete_event_without_href_still_sends_delete():
    event = CalEvent(uid="abc", title="Встреча", start="2026-12-21T15:00:00+03:00",
                     end="2026-12-21T16:00:00+03:00",
                     calendar="caldav:https://dav.example/cal/")
    server = FakeServer({("DELETE", "https://dav.example/cal/abc.ics"): b""})
    caldav.delete_event(event, "user", "pass", calendar_url="https://dav.example/cal/", open_url=server)
    assert server.seen == [("DELETE", "https://dav.example/cal/abc.ics")]


def test_put_event_goes_to_its_own_address():
    event = CalEvent(uid="abc", title="Встреча", start="2026-12-21T15:00:00+03:00",
                     end="2026-12-21T16:00:00+03:00",
                     href="https://dav.example/calendars/user/main/abc.ics", calendar="caldav:https://dav.example/cal/")
    server = FakeServer({("PUT", "https://dav.example/calendars/user/main/abc.ics"): b""})
    caldav.put_event(event, "user", "pass", open_url=server)
    assert server.seen == [("PUT", "https://dav.example/calendars/user/main/abc.ics")]


def test_caldav_entry_points_survive_none_inputs():
    # None вместо адреса/события/коллекции — русские ValueError до сети, а не AttributeError
    with pytest.raises(ValueError, match="Неверный адрес"):
        caldav.discover(None, "u", "p")
    with pytest.raises(ValueError, match="Неверный адрес"):
        caldav.discover(123, "u", "p")
    with pytest.raises(ValueError, match="Нет данных встречи"):
        caldav.event_to_ics(None)
    with pytest.raises(ValueError, match="Нет данных встречи"):
        caldav.put_event(None, "u", "p")
    with pytest.raises(ValueError, match="Нет данных встречи"):
        caldav.delete_event(None, "u", "p")
    with pytest.raises(ValueError, match="Нет календаря"):
        caldav.fetch_events(None, "u", "p")


def test_headers_ignores_garbage_extra():
    # лишние заголовки мусором: базовые остаются, а не английская ValueError на dict.update
    plain = caldav._headers("u", "p")
    assert caldav._headers("u", "p", extra="x") == plain
    assert caldav._headers("u", "p", extra={"X-Test": "1"})["X-Test"] == "1"
