"""Куда отдавать разговор нейросети: просто скопировать, чат в браузере (ChatGPT, Claude, Gemini…) или Claude Code.

Защита от блокировки аккаунта. ChatGPT, Claude, Gemini и Claude Code не работают из России и ещё нескольких стран, а
вход в аккаунт оттуда может кончиться баном. Поэтому перед тем как что-то открыть, Говорилка анонимно (без аккаунта
и без текста) спрашивает у самого сервиса, из какой страны он нас видит (`/cdn-cgi/trace`). Если из такой страны
или сервис недоступен — ничего не открываем и не отправляем, а подсказываем включить VPN или выбрать GigaChat,
Алису, DeepSeek: они работают в России.

Claude Code сам читает файл транскрипта. Веб-чатам длинный текст снаружи не передать (ссылка с текстом обрезается
браузером и Windows), поэтому разговор кладётся в буфер обмена, чат открывается, а на Windows Говорилка сама
вставляет текст в поле ввода, когда окно чата окажется впереди (govorilka/qt/autopaste.py). Отправляете вы.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from govorilka import net

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Target:
    name: str  # как называть в кнопке: «Отправить в ChatGPT»
    short: str  # в круговом меню места мало
    url: str = ""  # веб-чат; пусто — не браузер
    probe: str = ""  # где спросить, из какой страны нас видно; пусто — сервис работает и без VPN
    reach: str = ""  # сам сайт чата, если страну он не сообщает: он обязан ответить, иначе не открываем


CLAUDE_CODE = "claude_code"
CLIPBOARD = "clipboard"

TARGETS: dict[str, Target] = {
    "chatgpt": Target("ChatGPT", "ChatGPT", "https://chatgpt.com/", "https://chatgpt.com/cdn-cgi/trace"),
    "claude": Target("Claude", "Claude", "https://claude.ai/new", "https://claude.ai/cdn-cgi/trace"),
    CLAUDE_CODE: Target("Claude Code", "Claude Code", probe="https://claude.ai/cdn-cgi/trace"),
    # у Google нет такой страницы; Gemini недоступен там же, где ChatGPT, — спрашиваем у него
    "gemini": Target(
        "Gemini", "Gemini", "https://gemini.google.com/app",
        probe="https://chatgpt.com/cdn-cgi/trace", reach="https://gemini.google.com/",
    ),
    "deepseek": Target("DeepSeek", "DeepSeek", "https://chat.deepseek.com/"),
    "gigachat": Target("GigaChat", "GigaChat", "https://giga.chat/"),
    "alice": Target("Алису", "Алиса", "https://alice.yandex.ru/"),
    CLIPBOARD: Target("буфер обмена", "Копировать"),
}

# для настроек: как выбор называется в списке
CHOICES: list[tuple[str, str]] = [
    (CLIPBOARD, "Скопировать — вставлю в любую нейросеть сам"),
    ("chatgpt", "ChatGPT — откроется в браузере, разговор вставится сам"),
    ("claude", "Claude — откроется в браузере, разговор вставится сам"),
    (CLAUDE_CODE, "Claude Code — на этом компьютере"),
    ("gemini", "Gemini — откроется в браузере, разговор вставится сам"),
    ("deepseek", "DeepSeek — откроется в браузере, разговор вставится сам"),
    ("gigachat", "GigaChat — откроется в браузере, разговор вставится сам"),
    ("alice", "Алиса (Яндекс) — откроется в браузере, разговор вставится сам"),
]


# где эти сервисы не работают (и где вход грозит блокировкой аккаунта)
BLOCKED_REGIONS = {"RU", "BY", "IR", "KP", "CU", "SY", "CN", "HK", "MO"}
PROBE_TIMEOUT_S = 4.0


def _probe_timeout(value: float) -> float:
    """Таймаут проверки мусором: обычный срок, а не TypeError/ValueError из urlopen."""
    try:
        timeout = float(value)
    except (TypeError, ValueError, OverflowError):
        return PROBE_TIMEOUT_S
    return timeout if 0 < timeout < float("inf") else PROBE_TIMEOUT_S


def probe_country(url: str, timeout: float = PROBE_TIMEOUT_S) -> str | None:
    """Код страны, как её видит сервис (например, «SE»). None — сервис не ответил (заблокирован или нет сети).
    Запрос анонимный: без cookies, аккаунта и текста разговора."""
    if not isinstance(url, str) or not url:
        return None  # адреса нет: страна неизвестна, а не ValueError из urlopen мимо перехваченного OSError
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Govorilka"})
        with urllib.request.urlopen(request, timeout=_probe_timeout(timeout), context=net.ssl_context()) as response:  # noqa: S310
            body = response.read(4096).decode("ascii", "replace")
    except OSError as exc:
        log.info("Не достучался до %s: %s", url, exc)
        return None
    for line in body.splitlines():
        if line.startswith("loc="):
            return line[4:].strip().upper() or None
    return None


def reachable(url: str, timeout: float = PROBE_TIMEOUT_S) -> bool:
    """Отвечает ли сайт вообще (любым кодом). Нет — значит, его режет сеть: открывать бесполезно."""
    if not isinstance(url, str) or not url:
        return False  # адреса нет: сайт не отвечает, а не ValueError из urlopen
    try:
        request = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "Govorilka"})
        with urllib.request.urlopen(request, timeout=_probe_timeout(timeout), context=net.ssl_context()):  # noqa: S310
            return True
    except urllib.error.HTTPError:
        return True  # 403, 405 и прочие ответы — сайт жив
    except OSError as exc:
        log.info("Сайт %s не отвечает: %s", url, exc)
        return False


def availability_problem(target: Target, country: str | None) -> str:
    """Почему сейчас нельзя открывать сервис (пустая строка — можно)."""
    if not isinstance(target, Target) or not target.probe:
        return ""  # цели нет: открывать можно (дальше честно подскажет сам сервис)
    if country is None:
        return f"{target.name} сейчас не отвечает"
    if isinstance(country, str) and country in BLOCKED_REGIONS:  # список вместо кода страны ронял проверку в множестве
        return f"{target.name} не работает без VPN в вашей стране, а вход без него может привести к блокировке аккаунта"
    return ""


def availability_hint(country: str | None) -> str:
    """Что делать дальше. Без допущений про страну: человек может быть где угодно, с VPN или без."""
    if isinstance(country, str) and country in BLOCKED_REGIONS:  # нехешируемый мусор вместо кода страны — не «заблокирован»
        return "Включите VPN и нажмите ещё раз — или выберите GigaChat, Алису или DeepSeek: им VPN не нужен."
    return "Проверьте интернет (или VPN, если он нужен в вашей стране) и нажмите ещё раз — или выберите другую нейросеть."


def resolve(choice: str) -> str:
    """Неизвестное или устаревшее значение (например, прежнее «auto») — просто скопировать."""
    if not isinstance(choice, str):  # мусор вместо выбора — просто скопировать, а не AttributeError
        return CLIPBOARD
    key = choice.strip().lower()  # регистр и пробелы из ручной правки настроек не должны терять выбор
    return key if key in TARGETS else CLIPBOARD


def chat_text(template: str, markdown: str) -> str:
    """Текст для веб-чата: запрос, а под ним весь разговор. {file} в запросе — это и есть разговор ниже."""
    template = template if isinstance(template, str) else ""  # битый шаблон/разговор — пустые части, а не AttributeError
    markdown = markdown if isinstance(markdown, str) else ""
    request = template.replace("{file}", "он ниже").strip()
    return f"{request}\n\n---\n\n{markdown.strip()}\n"
