"""Участники созвона из окна приложения: Zoom, Яндекс.Телемост, Teams и похожие показывают список участников —
Говорилка читает его и подписывает голоса, пока запись только началась.

Это удобство, а не условие: если окна нет, список не открыт или разрешения нет — всё работает как раньше
(«Собеседник 1», имена из речи, ручная подпись в ленте). Какие строки — имена, а какие надписи интерфейса,
решает parse_names: он систему не трогает, поэтому проверяется тестами напрямую.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Iterable

log = logging.getLogger(__name__)

# метки приложений и окон, в которых бывает список участников; узнаём по имени приложения или заголовку окна
APP_MARKERS = ("zoom", "телемост", "telemost", "teams", "discord", "skype", "slack", "rsem", "рсем")

MAX_NAMES = 15  # участников созвона и столько; больше — похоже на мусор из интерфейса
_ROLE_SUFFIX = re.compile(r"\s*[（(][^)）]+[)）]\s*$")  # «Иван Иванов (Организатор)»: роль — не часть имени
_PART = re.compile(r"[A-Za-zА-Яа-яЁё][A-Za-zА-Яа-яЁё'’\-]*")
# надписи интерфейса вместо имен — встречаем ровно так, как их пишут программы
_UI = frozenset({
    "участники", "участник", "участника", "участников", "пригласить", "пригласить всех", "пригласить участника",
    "управление участниками", "панель участников", "список участников", "все", "вы", "молчать",
    "включить звук", "отключить звук", "чат", "реакции", "поднять руку", "показать реакции",
    "поделиться экраном", "демонстрация экрана", "запись", "остановить запись", "выйти", "выйти из встречи",
    "закрыть", "ещё", "еще", "назад", "далее", "начать", "начать запись", "копировать", "копировать приглашение",
    "настройки", "помощь", "отключиться", "подключиться", "камера", "микрофон", "динамик",
    "организатор", "ведущий", "со-ведущий", "диктор", "переводчик",
    "participants", "participant", "invite", "invite all", "mute", "unmute", "chat", "reactions",
    "raise hand", "share screen", "share", "record", "stop recording", "leave", "leave meeting", "end meeting",
    "more", "back", "next", "start", "settings", "help", "host", "co-host", "you", "everyone",
    "camera", "microphone", "audio", "video",
})
# те же надписи по одному слову: «Запись идет» отбрасываем по слову «запись», не помня всей строки целиком
_UI_WORDS = frozenset(word for entry in _UI for word in entry.split())


def parse_names(lines: Iterable[str]) -> list[str]:
    """Строки из окна созвона → имена участников по порядку. Надписи интерфейса, счётчики и дубли отбрасываем.

    Полные имена («Аня Орлова») надёжнее одиночных слов: среди них спрятаны кнопки («Начать»), поэтому
    одиночные берём, только когда полных имён в окне вообще нет.
    """
    if isinstance(lines, (str, bytes)) or lines is None:
        return []
    try:
        iterator = iter(lines)
    except TypeError:
        return []
    full: list[str] = []
    short: list[str] = []
    seen: set[str] = set()
    for raw in iterator:
        if not isinstance(raw, str):
            continue  # мусорная строка окна не должна ронять чтение участников
        line = _ROLE_SUFFIX.sub("", raw).strip().strip("«»")
        if not (2 <= len(line) <= 60) or line.endswith(":") or any(char.isdigit() for char in line):
            continue  # счётчики («Участники (3)»), время и пустые строки — не имена
        parts = line.split()
        if not (1 <= len(parts) <= 4) or not all(_PART.fullmatch(part) for part in parts):
            continue  # кнопки с иконками, «Вы (Аня)», «12:34» — не похоже на имя
        lowered = [part.lower() for part in parts]
        if any(word in _UI_WORDS for word in lowered) or line.lower() in seen:
            continue
        seen.add(line.lower())
        (full if len(parts) >= 2 else short).append(line)
    return (full or short)[:MAX_NAMES]


def read(budget_s: float = 4.0) -> tuple[str, list[str]]:
    """(приложение, имена участников) из окна созвона. Пусто — прочитать не удалось; это не ошибка."""
    if sys.platform == "darwin":
        return _mac_read(budget_s)
    if sys.platform == "win32":
        return _windows_read(budget_s)
    return ("", [])


def _is_meeting(name: str) -> bool:
    lowered = name.lower()
    return any(marker in lowered for marker in APP_MARKERS)


def _mac_read(budget_s: float) -> tuple[str, list[str]]:
    from govorilka import mac_ax

    try:
        apps = mac_ax.running_apps()
    except Exception:  # noqa: BLE001 — без разрешения или сбоя системы список участников просто не прочитаем
        log.debug("Не получил список запущенных приложений", exc_info=True)
        return ("", [])
    for pid, name in apps:
        if not pid or not _is_meeting(name):
            continue
        try:
            names = parse_names(mac_ax.window_lines(pid, budget_s))
        except mac_ax.NotTrustedError:
            log.debug("Нет «Универсального доступа» — список участников из окна недоступен")
            return ("", [])
        except Exception:  # noqa: BLE001 — одно приложение не отдало дерево окон: попробуем следующее
            log.debug("Не прочитал окна приложения %s", name, exc_info=True)
            continue
        if names:
            return (name, names)
    return ("", [])


def _windows_read(_budget_s: float) -> tuple[str, list[str]]:
    """Windows: те же участники через UI Automation — как автовставка в чат (см. qt/autopaste.py)."""
    UIA_TEXT, UIA_CONTROL_TYPE, CHILDREN, DESCENDANTS = 50002, 30003, 2, 4  # ControlType.Text, TreeScope
    try:
        import comtypes
        import comtypes.client

        comtypes.CoInitialize()
        try:
            comtypes.client.GetModule("UIAutomationCore.dll")
            from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation

            automation = comtypes.client.CreateObject(CUIAutomation, interface=IUIAutomation)
            root = automation.GetRootElement()
            windows = root.FindAll(CHILDREN, automation.CreateTrueCondition())
            for index in range(windows.Length):
                window = windows.GetElement(index)
                title = window.CurrentName or ""
                if not _is_meeting(title):
                    continue
                texts = window.FindAll(DESCENDANTS, automation.CreatePropertyCondition(UIA_CONTROL_TYPE, UIA_TEXT))
                names = parse_names((texts.GetElement(i).CurrentName or "") for i in range(texts.Length))
                if names:
                    return (title.split(" - ")[0].strip() or title, names)
        finally:
            comtypes.CoUninitialize()
    except Exception:  # noqa: BLE001 — UI Automation может быть недоступна: список участников не критичен
        log.debug("Не прочитал участников из окна", exc_info=True)
    return ("", [])
