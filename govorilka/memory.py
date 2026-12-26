"""Память созвонов (волна 4, Q4): вопрос обычным языком по всему архиву — ответ со ссылками на реплики.

Архив ищется ранжированным поиском (search.ranked): самые относящиеся к вопросу реплики собираются
выдержками и отдаются локальной модели (или облачной по ключу — решает контроллер), а модель отвечает
только по выдержкам и ссылается на источники в формате [дата · минута]. Сами места разговора всегда
возвращаются рядом с ответом: по ним видно, откуда взято утверждение, даже если модель ошиблась.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from govorilka import search
from govorilka.summary import clean_answer

log = logging.getLogger(__name__)

SYSTEM = (
    "Ты — помощник по памяти прошлых созвонов. Отвечай по-русски кратко и только по выдержкам "
    "из прошлых разговоров ниже: ничего не добавляй от себя и не выдумывай. Ссылайся на источники "
    "в квадратных скобках в формате [дата · минута], например [18.12.2026 · 0:05]. "
    "Если ответа в выдержках нет, честно скажи, что не нашёл."
)
NOT_FOUND = "В сохранённых разговорах ничего про это не нашлось. Попробуйте спросить короче — только тему, без подробностей."
NO_CHAT = "Модель сейчас недоступна, но ниже — места из прошлых разговоров, где это обсуждалось: их можно открыть и прочитать."
EMPTY_MODEL = "Модель не смогла ответить по этим выдержкам, но сами места разговора — ниже."

Chat = Callable[..., str]  # (system, user, max_tokens=...) -> текст; адаптер ставит контроллер


@dataclass(frozen=True)
class MemoryAnswer:
    """Ответ памяти: текст модели и реплики-источники, по которым он собран."""

    answer: str
    sources: tuple[search.Match, ...] = ()


def ask(question: object, folder: object, chat: Chat | None, limit: int = 30) -> MemoryAnswer:
    """Ответ на вопрос по архиву в folder: выдержки ищет ranked(), отвечает chat(system, user).

    Ошибки самой модели пробрасываются вызывающему (контроллер переводит их в понятный текст);
    мусор на входе — честный ответ без источников, а не исключение.
    """
    if not isinstance(question, str) or not question.strip():
        return MemoryAnswer("Задайте вопрос — например: «что мы решили про бюджет в марте?»")
    sources = tuple(search.ranked(folder, question, limit))  # type: ignore[arg-type]
    if not sources:
        return MemoryAnswer(NOT_FOUND)
    if not callable(chat):
        return MemoryAnswer(NO_CHAT, sources)
    context = "\n".join(_excerpt(match) for match in sources)
    prompt = (
        f"Вопрос: {question.strip()}\n\n"
        f"Выдержки из прошлых разговоров (в скобках — дата созвона и минута реплики):\n\n{context}\n\n"
        "Ответь на вопрос только по этим выдержкам и укажи источники в формате [дата · минута]."
    )
    answer = clean_answer(chat(SYSTEM, prompt))
    return MemoryAnswer(answer or EMPTY_MODEL, sources)


def _excerpt(match: search.Match) -> str:
    """Одна выдержка для промпта: источник, говорящий и текст (перевод — второй строкой, если есть)."""
    who = f"{match.speaker}: " if match.speaker else ""
    line = f"[{match.when or match.file.name} · {match.stamp or '—'}] {who}{match.text}"
    if match.translation:
        line += f"\n  перевод: {match.translation}"
    return line
