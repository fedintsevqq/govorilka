"""Фильтр эха: если вы без наушников, микрофон слышит колонки.

Реплика микрофона считается эхом, если почти все её слова уже есть
в репликах собеседника, которые звучали в то же время.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from govorilka.transcript import Utterance

TIME_MARGIN_S = 1.5
CONTAINMENT_THRESHOLD = 0.7
MIN_WORDS = 3  # «да», «ок», «понял» могли быть настоящим ответом, а не эхом: короткие фразы не трогаем

_WORD = re.compile(r"[\wё]+", re.IGNORECASE)


def words(text: str) -> set[str]:
    if not isinstance(text, str):
        return set()  # не текст — слов нет, а не TypeError из findall
    return {w.lower().replace("ё", "е") for w in _WORD.findall(text)}


def _overlaps(a: Utterance, b: Utterance) -> bool:
    return a.start - TIME_MARGIN_S <= b.end and b.start <= a.end + TIME_MARGIN_S


def is_echo(mic: Utterance, others: Iterable[Utterance]) -> bool:
    if not isinstance(mic, Utterance):
        return False  # реплика не от транскрипта: эхом назвать нечего, а не AttributeError на text
    if not isinstance(mic.text, str):  # реплика без текста эхом быть не может
        return False
    mic_words = words(mic.text)
    if len(mic_words) < MIN_WORDS:
        return False
    nearby: set[str] = set()
    for other in others or []:
        if not isinstance(other, Utterance):  # мусор в списке чужих реплик — пропускаем, а не падаем
            continue
        if _overlaps(mic, other) and isinstance(other.text, str):
            nearby |= words(other.text)
    if not nearby:
        return False
    return len(mic_words & nearby) / len(mic_words) >= CONTAINMENT_THRESHOLD
