"""CalDAV: чужие календари с логином и паролем — Яндекс, iCloud, Nextcloud и рабочие серверы.

Читаем события (REPORT) и отправляем правки обратно (PUT/DELETE): календарь обе стороны.
Пароль сюда не передаётся как текст на постоянное хранение — его держит системное хранилище паролей.
"""

from __future__ import annotations

import base64
import http.client
import logging
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from govorilka import net
from govorilka.eventcal import CalEvent
from govorilka.icalfeed import parse_ics

log = logging.getLogger(__name__)

TIMEOUT_S = 20.0
MAX_BYTES = 30_000_000  # календарь целиком с описаниями; больше — не читаем
_NS_D = "DAV:"
_NS_C = "urn:ietf:params:xml:ns:caldav"


@dataclass
class CalCollection:
    url: str  # адрес коллекции — по нему и читаем, и пишем
    name: str  # как календарь назван у себя на сервере


def _headers(user: str, password: str, extra: dict[str, str] | None = None) -> dict[str, str]:
    token = base64.b64encode(f"{user}:{password}".encode("utf-8")).decode("ascii")
    headers = {"Authorization": f"Basic {token}", "User-Agent": "Govorilka calendar"}
    if isinstance(extra, dict):  # лишнее мусором не подмешивается, а не английская ошибка dict.update
        headers.update(extra)
    return headers


def _call(
    url: str,
    method: str,
    user: str,
    password: str,
    body: bytes | None = None,
    headers: dict[str, str] | None = None,
    open_url: Callable | None = None,
) -> bytes:
    """Один запрос к серверу. Ошибки — по-человечески: их показывают человеку в окне."""
    try:
        request = urllib.request.Request(url, data=body, method=method, headers=_headers(user, password, headers))
    except ValueError:
        raise ValueError("Неверный адрес календаря: нужна ссылка, начинающаяся с https://") from None
    # обычный urlopen унёс бы Basic-пароль за редиректом на чужой хост (аудит C-03) — поэтому calendar_opener
    do_open = open_url or (lambda req, **kw: net.calendar_opener(net.ssl_context()).open(req, **kw))  # noqa: S310
    try:
        with do_open(request, timeout=TIMEOUT_S) as response:
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Календарь прислал слишком большой ответ")
            return raw
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise ValueError("Неверный логин или пароль календаря") from None
        if exc.code == 404:
            raise ValueError("Адрес календаря не найден: проверьте ссылку") from None
        raise ValueError(f"Сервер календаря ответил с ошибкой ({exc.code})") from None
    except urllib.error.URLError as exc:
        raise ValueError(f"Календарь не отвечает: {net.unreachable_text(getattr(exc, 'reason', exc))}") from None
    except (http.client.HTTPException, ValueError):
        raise ValueError("Неверный адрес календаря: нужна ссылка, начинающаяся с https://") from None
    except OSError as exc:
        raise ValueError(f"Календарь не отвечает: {net.unreachable_text(exc)}") from None
    except (AttributeError, TypeError):
        raise ValueError("Календарь прислал непонятный ответ") from None  # транспорт мусором: не вызывается/не открывает


def _text(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # {DAV:}response → response: пространства имён не мешают


def _propfind(url: str, user: str, password: str, depth: str, open_url: Callable | None = None) -> list[ET.Element]:
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<d:propfind xmlns:d="{_NS_D}" xmlns:c="{_NS_C}">'
        '<d:prop><d:displayname/><d:resourcetype/><c:supported-calendar-component-set/></d:prop>'
        "</d:propfind>"
    ).encode("utf-8")
    raw = _call(url, "PROPFIND", user, password, body, {"Depth": depth, "Content-Type": "application/xml"}, open_url)
    # XML с сервера самого пользователя, ответ ограничен по размеру; внешние ссылки ET не открывает
    return ET.fromstring(raw).iter()  # noqa: S314


def discover(url: str, user: str, password: str, open_url: Callable | None = None) -> list[CalCollection]:
    """Найти под календарным адресом настоящие коллекции: что сервер считает календарём, то и подключаем."""
    if not isinstance(url, str):
        raise ValueError("Неверный адрес календаря: нужна ссылка, начинающаяся с https://")
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        parts = None  # битый адрес (незакрытая скобка и т.п.): ниже один русский отказ вместо английского от urllib
    if parts is None or parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("Неверный адрес календаря: нужна ссылка, начинающаяся с https://")
    base = url.strip().rstrip("/") + "/"
    hrefs = [base]
    try:
        for elem in _propfind(base, user, password, "1", open_url):
            if _text(elem.tag) == "href" and elem.text:
                hrefs.append(elem.text.strip())
    except ET.ParseError:
        pass  # сервер не захотел отвечать на общий запрос — попробуем сам адрес как коллекцию
    collections: list[CalCollection] = []
    seen: set[str] = set()
    for href in hrefs:
        absolute = urllib.request.urljoin(base, href)
        if absolute in seen:
            continue
        seen.add(absolute)
        try:
            elems = list(_propfind(absolute, user, password, "0", open_url))
        except (ValueError, ET.ParseError):
            continue  # отдельный адрес не открыл (или ответил не XML) — пропускаем, общая картина важнее
        resource_type = ""
        name = ""
        for elem in elems:
            if _text(elem.tag) == "resourcetype":
                resource_type = ",".join(_text(child.tag) for child in elem)
            elif _text(elem.tag) == "displayname" and elem.text:
                name = elem.text.strip()
        if "calendar" in resource_type:
            collections.append(CalCollection(url=absolute, name=name or "Календарь"))
    if not collections:
        # многие серверы отдают календари прямо по введённому адресу
        collections.append(CalCollection(url=base, name="Календарь"))
    return collections


def fetch_events(collection: CalCollection, user: str, password: str, open_url: Callable | None = None) -> list[CalEvent]:
    """Все события календаря. href каждого события запоминаем — по нему потом правки уходят обратно."""
    if not isinstance(collection, CalCollection):
        raise ValueError("Нет календаря: сначала подключите его в настройках")
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<c:calendar-query xmlns:d="{_NS_D}" xmlns:c="{_NS_C}">'
        '<d:prop><d:getetag/><c:calendar-data/></d:prop>'
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"/></c:comp-filter></c:filter>'
        "</c:calendar-query>"
    ).encode("utf-8")
    raw = _call(collection.url, "REPORT", user, password, body,
                {"Depth": "1", "Content-Type": "application/xml"}, open_url)
    try:
        responses = ET.fromstring(raw).iter()  # noqa: S314 — как в PROPFIND: свой сервер, размер ограничен
    except ET.ParseError:
        raise ValueError("Календарь прислал непонятный ответ") from None
    events: list[CalEvent] = []
    for response in responses:
        if _text(response.tag) != "response":
            continue
        href, data = "", ""
        for elem in response.iter():
            name = _text(elem.tag)
            if name == "href" and elem.text and not href:
                href = elem.text.strip()
            elif name == "calendar-data" and elem.text:
                data = elem.text
        if not data:
            continue
        for event in parse_ics(data, calendar=f"caldav:{collection.url}"):
            event.href = urllib.request.urljoin(collection.url, href) if href else ""
            event.source = "caldav"
            events.append(event)
    return events


def _fold_line(line: str) -> list[str]:
    """Свернуть длинную строку ICS (RFC 5545): кусок не длиннее 75 октетов, продолжение — с пробела.

    Считаем октеты UTF-8: кириллица весит вдвое. Границы — по символам, поэтому многобайтовый
    символ не режется; экранированные пары сворачивание не портит (развёртка соединяет обратно).
    """
    if len(line.encode("utf-8")) <= 75:
        return [line]
    parts: list[str] = []
    current: list[str] = []
    size = 0
    budget = 75  # у продолжения первый октет — пробел, его бюджет на 1 меньше
    for char in line:
        width = len(char.encode("utf-8"))
        if size + width > budget:
            parts.append("".join(current))
            current, size, budget = [], 0, 74
        current.append(char)
        size += width
    parts.append("".join(current))
    return [parts[0]] + [f" {part}" for part in parts[1:]]


def event_to_ics(event: CalEvent) -> str:
    """Встреча — в файл .ics для сервера. Время уходит в UTC, так CalDAV и ждёт."""
    if not isinstance(event, CalEvent):
        raise ValueError("Нет данных встречи для отправки на сервер")
    def stamp(value: str, label: str) -> str:
        try:
            moment = datetime.fromisoformat(value)
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"Не разобрал {label} встречи: «{value}»") from None
        try:
            return moment.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        except OverflowError:
            raise ValueError(f"Не разобрал {label} встречи: «{value}»") from None

    def escape(text: str) -> str:
        # Одиночный \r без экранирования рвал бы строку ICS и мог подменить следующие поля
        return (
            text.replace("\\", "\\\\")
            .replace(";", "\\;")
            .replace(",", "\\,")
            .replace("\r\n", "\\n")
            .replace("\r", "\\n")
            .replace("\n", "\\n")
        )

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID: -//Govorilka//Calendar//RU",
        "BEGIN:VEVENT",
        f"UID:{escape(event.uid)}",
        f"DTSTART:{stamp(event.start, 'начало')}",
        f"DTEND:{stamp(event.end, 'конец')}",
        f"SUMMARY:{escape(event.title)}",
    ]
    if event.location:
        lines.append(f"LOCATION:{escape(event.location)}")
    if event.notes:
        lines.append(f"DESCRIPTION:{escape(event.notes)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    folded: list[str] = []
    for line in lines:
        folded += _fold_line(line)
    return "\r\n".join(folded) + "\r\n"


def put_event(event: CalEvent, user: str, password: str, open_url: Callable | None = None) -> None:
    """Отправить правку встречи на сервер: её собственный адрес, а если его нет — новым файлом в календарь."""
    if not isinstance(event, CalEvent):
        raise ValueError("Нет данных встречи для отправки на сервер")
    url = event.href or f"{event.calendar.removeprefix('caldav:').rstrip('/')}/{event.uid}.ics"
    _call(url, "PUT", user, password, event_to_ics(event).encode("utf-8"),
          {"Content-Type": "text/calendar; charset=utf-8"}, open_url)


def delete_event(event: CalEvent, user: str, password: str, open_url: Callable | None = None,
                 calendar_url: str | None = None) -> None:
    """Убрать встречу с сервера. Без адреса у события — как у put_event: файл по uid в календаре."""
    if not isinstance(event, CalEvent):
        raise ValueError("Нет данных встречи для отправки на сервер")
    base = calendar_url or event.calendar.removeprefix("caldav:")
    url = event.href or f"{base.rstrip('/')}/{event.uid}.ics"
    _call(url, "DELETE", user, password, None, None, open_url)
