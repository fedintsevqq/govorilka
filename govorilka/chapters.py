"""Главы длинной расшифровки (волна 3, Q5): автоматические разделы по темам для лекций и подкастов.

Файл длиннее двадцати минут режется на главы там, где тема заметно меняется (новые слова вокруг
границы почти не пересекаются с предыдущими), где была длинная пауза, или просто по истечении
тринадцати минут — чтобы новая глава начиналась не реже. Заголовок главы берётся из первой
содержательной фразы раздела. Работает по готовому списку реплик и ничего не знает про сохранение:
FileJob ставит результат в Transcript.chapters перед финальным сохранением, а рендер вставляет
заголовки в Markdown и обычный текст.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING

from govorilka.search import stem, words

if TYPE_CHECKING:  # только для типов: transcript импортирует этот модуль лишь в аннотациях
    from govorilka.transcript import Utterance

LONG_S = 1200.0  # короче двадцати минут главы не нужны: файл и так читается целиком
MIN_CHAPTER_S = 240.0  # глава не короче четырёх минут: тема должна успеть раскрыться
MAX_CHAPTER_S = 780.0  # глава не длиннее тринадцати минут: принудительный раздел по времени
GAP_S = 45.0  # пауза такой длины между репликами — естественная граница раздела
NOVELTY = 0.8  # граница темы: в среднем столькими долями редкой лексики следующие реплики — новые
_PREV_WINDOW = 8  # реплик до границы смотрим назад при оценке новизны
_NEXT_WINDOW = 2  # реплик после границы смотрим вперёд: шире — граница уезжает раньше темы
_SKIP_SOURCES = ("mark", "note")  # служебные строки тему не несут и границы не начинают


@dataclass(frozen=True)
class Chapter:
    """Один раздел длинной расшифровки: заголовок и секунда начала."""

    title: str
    start: float


def boundaries(utterances: object) -> tuple[Chapter, ...]:
    """Главы по репликам длинного файла; короткий или мусорный вход — глав нет."""
    speech = _speech(utterances)
    if len(speech) < 2:
        return ()
    first_start = speech[0].start
    last_end = max(_end(u) for u in speech)
    if last_end - first_start < LONG_S:
        return ()
    # Тематические слова — редкие по всему файлу: общие («разбираем», «пример») тему не несут
    # и смену темы не показывают, а вот новое редкое слово в следующих репликах — показывает.
    stem_sets = [_stems(u) for u in speech]
    df: dict[str, int] = {}
    for one_set in stem_sets:
        for word in one_set:
            df[word] = df.get(word, 0) + 1
    rare_limit = max(2, int(len(speech) * 0.25))
    topic_sets = [{w for w in one_set if df[w] <= rare_limit} for one_set in stem_sets]
    starts: list[int] = [0]  # индексы реплик speech, с которых начинаются главы
    chapter_start = first_start
    for index in range(1, len(speech)):
        current = speech[index]
        age = current.start - chapter_start
        if age >= MAX_CHAPTER_S:
            starts.append(index)
            chapter_start = current.start
        elif age >= MIN_CHAPTER_S and (_after_gap(speech, index) or _is_topic_shift(topic_sets, index)):
            starts.append(index)
            chapter_start = current.start
    return tuple(_chapter(speech, start) for start in starts)


def _speech(utterances: object) -> list[Utterance]:
    """Только реплики речи с осмысленным временем; мусор отбрасывается, а не роняет нарезку."""
    if not isinstance(utterances, (list, tuple)):
        return []
    out: list[Utterance] = []
    for item in utterances:
        start = _seconds(getattr(item, "start", None))
        if start is None or getattr(item, "source", "") in _SKIP_SOURCES:
            continue
        if not isinstance(getattr(item, "text", None), str):
            continue
        out.append(item)
    return out


def _seconds(value: object) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _end(u: Utterance) -> float:
    end = _seconds(getattr(u, "end", None))
    return end if end is not None and end >= u.start else u.start


def _after_gap(speech: list[Utterance], index: int) -> bool:
    """Между предыдущей репликой и этой — пауза длиннее GAP_S секунд."""
    return speech[index].start - _end(speech[index - 1]) >= GAP_S


def _stems(item: Utterance) -> set[str]:
    """Основы содержательных слов реплики (длиннее трёх букв, чтобы обрезки не шумели)."""
    return {stem(word) for word in words(item.text) if len(word) >= 4}


def _is_topic_shift(topic_sets: list[set[str]], index: int) -> bool:
    """Тема сменилась: следующие реплики целиком из новой редкой лексики, а не из предыдущей.

    Считаем по каждой реплике окна вперёд отдельно: если хоть одна ещё из старой темы,
    граница не здесь, а следующей репликой — иначе раздел начинается раньше смены темы.
    """
    before: set[str] = set()
    for one_set in topic_sets[max(0, index - _PREV_WINDOW):index]:
        before |= one_set
    fresh = [one_set for one_set in topic_sets[index:index + _NEXT_WINDOW] if one_set]
    if not fresh:
        return False
    if sum(len(one_set - before) for one_set in fresh) < 2:
        return False  # пара новых слов — случайность, а не новая тема
    score = sum(len(one_set - before) / len(one_set) for one_set in fresh) / len(fresh)
    return score >= NOVELTY


def _chapter(speech: list[Utterance], start_index: int) -> Chapter:
    """Глава с границы start_index: название — первая содержательная фраза раздела."""
    title = ""
    for item in speech[start_index:]:
        if len(words(item.text)) >= 4:
            title = _title(item.text)
            break
    if not title and start_index < len(speech):
        title = _title(speech[start_index].text)
    return Chapter(title=title, start=speech[start_index].start)


def _title(text: str) -> str:
    """Фраза одной строкой не длиннее 64 символов, с заглавной буквы и без хвостовой пунктуации."""
    line = " ".join(text.split())
    if len(line) > 64:
        cut = line[:64]
        line = cut.rsplit(" ", 1)[0] if " " in cut else cut
    line = line.rstrip(" .,;:—-")
    return line[:1].upper() + line[1:] if line else ""
