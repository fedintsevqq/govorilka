"""Подсветка неуверенных мест в расшифровке.

Два сигнала, что слово стоит проверить глазами:

- «модель» — сама модель распознавания была не уверена (средний logprob токенов ниже порога);
- «словарь» — слова нет в словаре русского языка на три миллиона словоформ: похоже на осечку.

Оценка считается по очищенному тексту реплики (после чистки textclean): подсвечивается то,
что человек реально видит в ленте. Разметка — символы внутри текста, чтобы интерфейс мог
подчеркнуть слово и предложить замену.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from difflib import SequenceMatcher

from govorilka import words

LOW_CONFIDENCE = 0.35  # ниже — модель сама сомневалась
MIN_WORD = 4  # короткие слова («для», «как») не шумим

_WORD = re.compile(r"\w+", re.UNICODE)


@dataclass(frozen=True)
class Mark:
    """Сомнительное слово: символы [start, end) внутри текста реплики."""

    start: int
    end: int
    score: float  # 0..1 — насколько всё плохо: чем меньше, тем хуже
    reason: str  # «модель» или «словарь»


def word_spans(text: str) -> list[tuple[int, int, str]]:
    """Слова текста с их позициями: (начало, конец, слово)."""
    if not isinstance(text, str):
        return []  # не текст — слов нет, а не TypeError из finditer
    return [(m.start(), m.end(), m.group()) for m in _WORD.finditer(text)]


def _norm(word: str) -> str:
    return word.casefold().replace("ё", "е")


def align_tokens(raw: str, tokens: list[str] | tuple[str, ...] | None,
                 logprobs: list[float] | tuple[float, ...] | None) -> dict[int, float]:
    """Средняя уверенность модели на слово исходного текста: номер слова → 0..1.

    Токены CTC выравниваются по тексту жадно: ищем каждый токен после позиции предыдущего.
    Не выровнялось — слова просто без оценки, хуже не станет.
    """
    if not isinstance(tokens, (list, tuple)) or not isinstance(logprobs, (list, tuple)) or len(tokens) != len(logprobs):
        return {}  # токены/оценки не списком или разной длины — оценок нет, а не TypeError на len
    spans = word_spans(raw)
    if not spans:
        return {}
    cursor = 0
    per_word: dict[int, list[float]] = {i: [] for i in range(len(spans))}
    lowered = raw.lower().replace("ё", "е") if isinstance(raw, str) else ""  # токены CTC могут писать «е» вместо «ё» — позиции те же
    for token, logprob in zip(tokens, logprobs, strict=True):  # длины уже сверены выше
        if not isinstance(token, str):
            continue  # токен мусором — пару пропускаем, а не AttributeError на strip
        try:
            value = float(logprob)
        except (TypeError, ValueError, OverflowError):
            continue  # оценка мусором — слова этой пары просто без оценки
        if not math.isfinite(value):
            continue  # NaN/inf — сбой модели, а не оценка: слово останется без оценки, а не «уверенность 1.0»
        piece = token.strip("▁_ ").strip(".,!?;:()…«»\"' ").lower().replace("ё", "е")
        if not piece:
            continue
        at = lowered.find(piece, cursor)
        if at < 0:
            continue
        end = at + len(piece)
        cursor = end
        for i, (start, stop, _word) in enumerate(spans):
            if start < end and stop > at:  # токен пересекается со словом
                per_word[i].append(value)
    scores: dict[int, float] = {}
    for i, probs in per_word.items():
        if probs:
            # logprob → вероятность; среднее выше нуля (мусор/переполнение) клампим в 1.0, а не падаем в exp
            scores[i] = math.exp(min(sum(probs) / len(probs), 0.0))
    return scores


def assess(raw: str, clean: str, tokens: list[str] | tuple[str, ...] | None = None,
           logprobs: list[float] | tuple[float, ...] | None = None) -> tuple[Mark, ...]:
    """Сомнительные слова очищенного текста по обоим сигналам."""
    raw = raw if isinstance(raw, str) else ""  # пустой вход — пустой разбор, а не TypeError
    clean = clean if isinstance(clean, str) else ""
    raw_words = [_norm(w) for _s, _e, w in word_spans(raw)]
    spans = word_spans(clean)
    scores = align_tokens(raw, tokens, logprobs)

    # уверенность модели переносим с исходных слов на очищенные (слова могли поправиться при чистке)
    clean_scores: dict[int, float] = {}
    clean_words = [_norm(w) for _s, _e, w in spans]
    matcher = SequenceMatcher(a=raw_words, b=clean_words, autojunk=False)
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag != "equal":
            continue
        for offset in range(i2 - i1):
            score = scores.get(i1 + offset)
            if score is not None:
                clean_scores[j1 + offset] = score

    marks: list[Mark] = []
    marked: set[int] = set()
    for i, (start, end, _word) in enumerate(spans):
        score = clean_scores.get(i)
        if score is not None and score < LOW_CONFIDENCE:
            marks.append(Mark(start, end, score, "модель"))
            marked.add(i)
    # словарный сигнал — только когда словарь действительно загружен
    dictionary_on = words.known("человек")
    for i, (start, end, word) in enumerate(spans):
        if i in marked or len(word) < MIN_WORD or any(ch.isdigit() for ch in word):
            continue
        if not re.fullmatch(r"[а-яёА-ЯЁ]+", word):  # латиницу словарь не знает — не штрафуем (Jira, Kubernetes)
            continue
        if dictionary_on and not words.known(word):
            marks.append(Mark(start, end, 0.5, "словарь"))
    return tuple(sorted(marks, key=lambda m: m.start))
