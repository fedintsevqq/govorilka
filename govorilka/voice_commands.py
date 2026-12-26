"""Голосовые команды «Вокс» из собственного микрофона во время созвона (этап 1).

Фраза пользователя начинается со слова «Вокс» (распознавание может дать «Бокс»/«Воск»,
а человек — сказать «Эй Вокс»): дальше — отметка, задача голосом или запрос подсказки
по последним двум минутам. Служебная фраза не становится репликой в протоколе:
сессия перехватывает её до транскрипта и отдаёт сюда на разбор, а исполняет контроллер.

Разбор строгий: слово-разбудитель обязано стоять в самом начале фразы. «Вокс» в середине
разговора («бокс по телевизору») командой не считается — иначе Говорилка дёргалась бы
на обычный разговор. Совпадения ищем в нормализованной копии (нижний регистр, ё→е),
а текст задачи берём из оригинала — «позвонить Анне» не превратится в «анне».
Чистый разбор без побочных эффектов: мусор на входе — None, не падение.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Слово-разбудитель в начале фразы: каноническое и устойчивые огрехи распознавания.
WAKE_WORDS = ("вокс", "бокс", "воск")

_SEPARATORS = " ,.:;—-\"'«»()"
# Разбудитель как целое слово в самом начале (после него — разделитель или конец фразы)
_WAKE_RE = re.compile(r"(?:эй\s+)?(?:вокс|бокс|воск)(?=$|[\s,.:;—\-\"'«»()])")

_MARK_PHRASES = ("поставь отметку", "поставь закладку", "отметь момент", "отметь это место")
_MARK_WORDS = ("отметка", "закладка")
_TASK_VERBS = ("запиши задачу", "добавь задачу", "задача")
_HINT_PHRASES = ("подскажи", "подсказка", "что решили")

HELP_TEXT = (
    "Команды «Вокс»: «Вокс, отметка», «Вокс, запиши задачу: …», "
    "«Вокс, что решили?» или «Вокс, подскажи»."
)


@dataclass(frozen=True)
class VoiceCommand:
    """Разобранная голосовая команда: действие и его текст (задача, подпись отметки)."""

    action: str  # mark / task / hint / wake / unknown
    arg: str = ""


def _norm(text: str) -> str:
    """Нижний регистр и ё→е: «Вокс» и «вокс» — одно слово-разбудитель (длины совпадают)."""
    return text.lower().replace("ё", "е")


def _arg_after(original: str, prefix_len: int) -> str:
    """Остаток оригинала после префикса той же длины в нормализованной копии, обрезанный по краям."""
    return original[prefix_len:].strip(_SEPARATORS)


def parse_rest(rest: object) -> VoiceCommand | None:
    """Команда по тексту уже без разбудителя (кнопочный Vox): что услышали — то и разбираем.

    Не наша команда — None: кнопочный путь отдаёт фразу обычному разбору vox.py.
    """
    if not isinstance(rest, str):
        return None
    stripped = rest.strip()
    if not stripped:
        return None
    low = _norm(stripped).strip(_SEPARATORS)
    # позиции в low и в stripped совпадают, кроме обрезанных краёв: считаем от stripped,
    # у которого ведущие разделители уже срезаны тем же strip, что и у low в начале.
    lead = len(stripped) - len(stripped.lstrip(_SEPARATORS))
    base = stripped[lead:]
    for phrase in _MARK_PHRASES + _MARK_WORDS:
        if low == phrase:
            return VoiceCommand("mark")
        if low.startswith(phrase) and low[len(phrase)] in _SEPARATORS:
            return VoiceCommand("mark", _arg_after(base, len(phrase)))
    for verb in _TASK_VERBS:
        if low == verb:
            return VoiceCommand("task")
        if low.startswith(verb) and low[len(verb)] in _SEPARATORS:
            return VoiceCommand("task", _arg_after(base, len(verb)))
    for phrase in _HINT_PHRASES:
        if low.startswith(phrase):
            return VoiceCommand("hint", _arg_after(base, len(phrase)))
    return None


def detect(text: object) -> VoiceCommand | None:
    """Команда из готовой фразы микрофона «Я»; None — это обычный разговор, а не команда.

    Слово-разбудитель — только в начале фразы; после него: отметка/закладка, задача
    голосом или подсказка. Непонятное после «Вокс» — action="unknown" (контроллер
    подскажет, что умеет), а не тишина: человек позвал и ждёт ответа.
    """
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    match = _WAKE_RE.match(_norm(stripped))
    if match is None:
        return None
    rest = stripped[match.end():]
    command = parse_rest(rest)
    if command is not None:
        return command
    tail = rest.strip(_SEPARATORS)
    if not tail:
        return VoiceCommand("wake")
    return VoiceCommand("unknown", tail)


def has_wake_at_start(text: object) -> bool:
    """Есть ли разбудитель в начале фразы (для индикации «услышал Вокс»)."""
    if not isinstance(text, str):
        return False
    return _WAKE_RE.match(_norm(text.strip())) is not None
