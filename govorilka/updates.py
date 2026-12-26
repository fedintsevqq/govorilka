"""Проверка обновлений: спрашиваем у GitHub последний релиз и сравниваем с версией приложения.

Запрос анонимный (без аккаунта, без данных о вас), как у любого браузера. Нет связи или GitHub недоступен —
это не ошибка работы: приложение просто не узнает про обновление. Автопроверку можно выключить в настройках.
"""

from __future__ import annotations

import json
import logging
import platform
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

from govorilka import net, version

log = logging.getLogger(__name__)

REPO = "fedintsevqq/govorilka"
API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
TIMEOUT_S = 8.0
NOTES_LIMIT = 700  # в плашке показываем начало описания, остальное — на странице релиза


class UpdateError(RuntimeError):
    """Не удалось узнать, есть ли обновление (нет связи, GitHub отвечает ошибкой, странный ответ)."""


@dataclass(frozen=True)
class UpdateInfo:
    version: str  # «0.3.3»
    page_url: str  # страница релиза: что нового
    notes: str  # начало описания релиза
    asset_name: str = ""  # файл для этой системы; пусто — для неё в релизе файла нет
    asset_url: str = ""
    size: int = 0
    sha256: str = ""  # контрольная сумма файла, как её публикует GitHub (для проверки скачанного)


def asset_suffix(system: str | None = None, machine: str | None = None) -> str:
    """Какой файл релиза подходит этой системе: имена задаёт сборка (.github/workflows/release.yml)."""
    if not isinstance(system, str) or not system:
        system = sys.platform  # система не строкой: берём настоящую, а не падаем на startswith
    if system == "win32":
        return "windows-x64.exe"
    if system.startswith("linux"):
        return ""  # для Linux файлов в релизе нет: обновлять нечего, и это не ошибка
    if not isinstance(machine, str) or not machine:
        machine = platform.machine()  # машина не строкой: настоящая, а не падаем на lower()
    machine = machine.lower()
    return "macos-apple-silicon.dmg" if machine in ("arm64", "aarch64") else "macos-intel.dmg"


def pick_asset(assets: object, suffix: str) -> dict | None:
    if not isinstance(suffix, str) or not suffix or not isinstance(assets, list):
        return None  # суффикс мусором/пустой: endswith() угоден всему или падает — файл не подбираем
    return next((a for a in assets if isinstance(a, dict) and str(a.get("name", "")).endswith(suffix)), None)


def _asset_size(asset: dict) -> int:
    if not isinstance(asset, dict):
        return 0
    size = asset.get("size")
    if isinstance(size, bool):
        return 0  # True — не размер файла
    try:
        return max(0, int(size or 0))
    except (TypeError, ValueError):
        return 0


def parse_release(data: dict, suffix: str | None = None) -> UpdateInfo | None:
    """Описание релиза из ответа GitHub. None — у релиза нет номера версии (не наш формат)."""
    if not isinstance(data, dict):
        return None  # зеркалo/прокси может отдать не объект: это не падение, а «не наш формат»
    tag = str(data.get("tag_name", ""))
    if version.parse(tag) is None or data.get("draft") or data.get("prerelease"):
        return None
    number = ".".join(str(n) for n in version.parse(tag) or ())
    asset = pick_asset(data.get("assets") or [], suffix or asset_suffix()) or {}
    digest = str(asset.get("digest", ""))
    notes = str(data.get("body") or "").strip()
    return UpdateInfo(
        version=number,
        page_url=str(data.get("html_url") or f"https://github.com/{REPO}/releases/latest"),
        notes=notes[:NOTES_LIMIT] + ("…" if len(notes) > NOTES_LIMIT else ""),
        asset_name=str(asset.get("name", "")),
        asset_url=str(asset.get("browser_download_url", "")),
        size=_asset_size(asset),
        sha256=digest[7:].lower() if digest[:7].lower() == "sha256:" else "",
    )


def fetch_latest(url: str = API_URL, timeout: float = TIMEOUT_S) -> dict:
    if not isinstance(url, str) or not url:
        raise UpdateError("Не указан адрес проверки обновлений")  # иначе ValueError из Request ещё до try
    try:
        coerced = float(timeout)
    except (TypeError, ValueError):
        coerced = TIMEOUT_S
    timeout = coerced if 0 < coerced < float("inf") else TIMEOUT_S  # таймаут мусором — обычный, а не TypeError из urllib
    request = urllib.request.Request(
        url, headers={"Accept": "application/vnd.github+json", "User-Agent": f"Govorilka/{version.VERSION}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout, context=net.ssl_context()) as response:  # noqa: S310
            return json.loads(response.read(2_000_000).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise UpdateError(f"GitHub ответил ошибкой {exc.code}") from exc
    except ValueError as exc:  # ответ пришёл, но не JSON: английский текст парсера человеку не нужен
        raise UpdateError("GitHub прислал непонятный ответ") from exc
    except OSError as exc:
        raise UpdateError(f"нет связи с GitHub: {net.unreachable_text(exc)}") from exc


def check(
    current: str = version.VERSION,
    fetch: Callable[[], dict] = fetch_latest,
    suffix: str | None = None,
) -> UpdateInfo | None:
    """Есть ли релиз новее current. None — у вас последняя версия. UpdateError — узнать не удалось."""
    try:
        data = fetch()
    except UpdateError:
        raise
    except Exception as exc:  # fetch мусором/упал сам: человеку по-русски, а не сырой TypeError/RuntimeError
        raise UpdateError(f"Не получилось проверить обновления: {exc}") from exc
    info = parse_release(data, suffix)
    if info is None:
        raise UpdateError("в ответе GitHub нет подходящего релиза")
    return info if version.is_newer(info.version, current) else None
