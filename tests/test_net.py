"""Сетевые мелочи: адрес на этом же компьютере, сертификаты и запросы с ключом API без переадресаций."""

import ssl
import urllib.error
import urllib.request

import pytest

from govorilka import net


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:8080/v1/chat",
    "http://localhost:1234",
    "http://[::1]:8000",
    "https://LOCALHOST/v1",
])
def test_loopback_addresses(url):
    assert net.is_loopback(url)


@pytest.mark.parametrize("url", [
    "http://127.0.0.1.example.com/v1",  # подделка: имя хоста не loopback
    "https://api.openai.com/v1",
    "http://192.168.1.10:8080",
    "http://10.0.0.1",
    "",
])
def test_foreign_addresses(url):
    assert not net.is_loopback(url)


def test_ssl_context_falls_back_to_certifi_or_defaults():
    # truststore может отсутствовать (его нет в requirements): тогда сертификаты берём у certifi
    context = net.ssl_context()
    assert context is None or isinstance(context, ssl.SSLContext)


def test_local_opener_ignores_system_proxy(monkeypatch):
    # llama-server на 127.0.0.1 не должен уходить на системный прокси: пустой ProxyHandler
    # заставляет urllib не ставить обработчик прокси вообще
    monkeypatch.setenv("http_proxy", "http://proxy.example:3128")
    monkeypatch.setenv("https_proxy", "http://proxy.example:3128")
    assert urllib.request.getproxies()  # системный прокси задан
    assert not any(type(h).__name__ == "ProxyHandler" for h in net.local_opener().handlers)


class _Body:
    """Тело ответа, которое обязано закрыться, хотя переадресацию мы не выполняем."""

    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


def test_redirect_is_not_followed_with_api_key():
    # ключ API не должен уехать на чужой адрес: переадресация превращается в понятную ошибку
    body = _Body()
    request = urllib.request.Request("https://api.example.com/v1", data=b"{}",
                                     headers={"Authorization": "Bearer sk-test"})
    with pytest.raises(urllib.error.HTTPError) as caught:
        net._NoRedirect().redirect_request(request, body, 302, "Found", {}, "https://evil.example/v1")
    assert "evil.example" in caught.value.reason or "evil" in caught.value.reason
    assert caught.value.code == 302
    assert body.closed  # соединение не держим открытым до таймаута


def test_unreachable_text_is_russian_and_specific():
    # человеку — коротко по-русски, что не так; английский errno остаётся в журнале
    import socket
    import ssl

    assert "отказал" in net.unreachable_text(ConnectionRefusedError())
    assert "не находится адрес" in net.unreachable_text(socket.gaierror("Name or service not known"))
    assert "не отвечает вовремя" in net.unreachable_text(TimeoutError())
    assert "сертификат" in net.unreachable_text(ssl.SSLCertVerificationError("certificate verify failed"))
    assert net.unreachable_text(OSError("Connection reset by peer")) == "нет соединения с сервером"


def test_is_loopback_survives_non_string():
    # число вместо адреса раньше роняло AttributeError внутри urlparse
    assert net.is_loopback(123) is False
    assert net.is_loopback(None) is False


def test_api_opener_ignores_garbage_context():
    # контекст мусором: не сохраняется в обработчик; настоящий контекст — сохраняется как есть.
    # (на Python 3.12+ HTTPSHandler без контекста сам создаёт стандартный — проверяем именно «мусор не ушёл внутрь»)
    import ssl

    opener = net.api_opener("мусор")
    handler = next(h for h in opener.handlers if type(h).__name__ == "HTTPSHandler")
    assert handler._context != "мусор"  # noqa: SLF001 — смотрим именно хранимый контекст
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    opener = net.api_opener(context)
    handler = next(h for h in opener.handlers if type(h).__name__ == "HTTPSHandler")
    assert handler._context is context  # noqa: SLF001


def _calendar_redirect(handler, url, newurl):
    request = urllib.request.Request(url, headers={"Authorization": "Basic SECRET"})
    return handler.redirect_request(request, None, 302, "Found", {}, newurl)


def test_calendar_redirect_to_other_host_strips_authorization():
    # аудит C-03: urllib переносит Authorization на новый адрес — пароль CalDAV уезжал бы чужому серверу
    handler = net._CalendarRedirect()
    moved = _calendar_redirect(handler, "https://cal.example.com/dav/", "https://other.example.net/dav/")
    assert moved is not None
    assert moved.get_header("Authorization") is None


def test_calendar_redirect_same_host_keeps_authorization():
    handler = net._CalendarRedirect()
    moved = _calendar_redirect(handler, "https://cal.example.com/dav/", "https://cal.example.com/dav/other")
    assert moved is not None
    assert moved.get_header("Authorization") == "Basic SECRET"


@pytest.mark.parametrize("newurl", [
    "http://127.0.0.1/admin",
    "http://169.254.169.254/latest/meta-data/",
    "http://10.0.0.5/x",
    "http://localhost:8080/x",
    "http://[::1]/x",
])
def test_calendar_redirect_to_local_network_refused(newurl):
    handler = net._CalendarRedirect()
    assert _calendar_redirect(handler, "https://cal.example.com/dav/", newurl) is None
