"""Сетевые мелочи, общие для загрузок, проверки обновлений, нейросетей по API и своего llama-server."""

from __future__ import annotations

import ipaddress
import logging
import socket
import ssl
import urllib.error
import urllib.request
from urllib.parse import urlparse

log = logging.getLogger(__name__)


def ssl_context() -> ssl.SSLContext | None:
    """Сертификаты берём у самой системы через truststore. У собранного приложения на Mac у Python нет своего набора
    корневых сертификатов: без этого любой запрос падал бы с CERTIFICATE_VERIFY_FAILED. Запасной путь — certifi,
    дальше настройки Python по умолчанию."""
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except Exception:  # noqa: BLE001, S110 — нет truststore, идём на certifi
        pass
    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except Exception:  # noqa: BLE001
        return None


def use_system_certificates() -> None:
    """Системные сертификаты для всех библиотек, а не только для наших запросов: модели распознавания качает
    huggingface_hub, и за корпоративным прокси с проверкой TLS он без этого падал бы с CERTIFICATE_VERIFY_FAILED.
    Вызывать при запуске, до первого запроса."""
    try:
        import truststore

        truststore.inject_into_ssl()
    except Exception:  # noqa: BLE001 — без truststore работают сертификаты certifi
        log.info("Системные сертификаты не подключены, работают встроенные")


def unreachable_text(exc: BaseException) -> str:
    """Человеческая причина, почему сервер недоступен: английский текст ОС и библиотеки — только в журнал,
    а человеку — коротко и по-русски, что именно не так."""
    if isinstance(exc, ssl.SSLCertVerificationError):
        return "сертификат сервера не проверяется, возможно, это поддельный адрес"
    if isinstance(exc, socket.gaierror):
        return "не находится адрес сервера"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "сервер не отвечает вовремя"
    if isinstance(exc, ConnectionRefusedError):
        return "сервер отказал в соединении"
    return "нет соединения с сервером"


def is_loopback(url: str) -> bool:
    """Адрес на этом же компьютере: 127.0.0.1, ::1 или localhost. Сравниваем разобранное имя хоста, а не начало
    строки: «http://127.0.0.1.example.com» — чужой сервер."""
    if not isinstance(url, str):  # не строка — не локальный адрес; urlparse на числе падал AttributeError-ом
        return False
    host = (urlparse(url).hostname or "").lower()
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Переадресацию не выполняем: urllib переносит на новый адрес все заголовки, включая ключ API."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913
        fp.close()  # тело переадресации не нужно: соединение закрываем сразу, а не когда его оборвёт сервер
        raise urllib.error.HTTPError(req.full_url, code, f"сервер перенаправляет на {urlparse(newurl).hostname}", headers, None)


def api_opener(context: ssl.SSLContext | None) -> urllib.request.OpenerDirector:
    """Для запросов с ключом API: без переадресаций (ключ не уйдёт на другой адрес)."""
    # контекст мусором: системный по умолчанию, а не чужой объект внутри обработчика до первого запроса
    safe_context = context if isinstance(context, ssl.SSLContext) else None
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=safe_context), _NoRedirect())


def local_opener() -> urllib.request.OpenerDirector:
    """Для своего llama-server на 127.0.0.1: мимо системного прокси (иначе запрос уходил бы на прокси и не доходил)
    и без переадресаций."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _is_local_host(host: str | None) -> bool:
    """Хост из локальной сети или этого компьютера: localhost, loopback, частные и link-local адреса
    (169.254.169.254 облачных метаданных сюда входит). Имя хоста не разрешаем: DNS-подмену это не лечит,
    зато буквальный адрес в редиректе отсекается всегда."""
    if not isinstance(host, str) or not host:
        return False
    lowered = host.lower()
    if lowered == "localhost":
        return True
    try:
        return not ipaddress.ip_address(lowered).is_global
    except ValueError:
        return False


class _CalendarRedirect(urllib.request.HTTPRedirectHandler):
    """Переадресации календаря: пароль (Authorization) не едет на другой хост, а в локальную сеть
    редирект не выполняется вовсе (аудит C-03: urllib иначе переносит все заголовки как есть)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001, ANN201, PLR0913
        moved = super().redirect_request(req, fp, code, msg, headers, newurl)
        if moved is None:
            return None
        target_host = urlparse(newurl).hostname
        if _is_local_host(target_host):
            return None  # обработчик сам поднимет HTTPError — вызывающий покажет обычную ошибку сервера
        source_host = (urlparse(req.full_url).hostname or "").lower()
        if (target_host or "").lower() != source_host:
            moved.remove_header("Authorization")
        return moved


def calendar_opener(context: ssl.SSLContext | None) -> urllib.request.OpenerDirector:
    """Для CalDAV с логином и паролем: переадресации только по _CalendarRedirect выше."""
    safe_context = context if isinstance(context, ssl.SSLContext) else None
    return urllib.request.build_opener(urllib.request.HTTPSHandler(context=safe_context), _CalendarRedirect())
