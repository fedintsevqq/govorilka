"""Личный словарь разговора: имена, которые распознавание слышит неточно.

Модель слышит «Олга» вместо «Ольга» или «Ольгe» без мягкого знака. Известные имена (их дал сам
человек или Говорилка подобрала из разговора) поправляют такие слова в тексте реплик. Правка
бережная: слово меняется, только если повреждена основа имени — первая и последняя буквы основы
на месте, а середина отличается одной правкой, и слово похоже на само имя, а не на другое слово.
Формы слов («Ольге», «Ань») остаются как есть.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from govorilka.search import ENDINGS, norm

_LETTERS = re.compile(r"[а-яёa-z]+", re.IGNORECASE)

MIN_NAME_LEN = 3  # короче не трогаем: «Я», «он» — это не имена


def _stem(word: str) -> str:
    """Основа имени: тот же приём, что в поиске, но имена короткие — порог две буквы."""
    for ending in ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 2:
            return word[: -len(ending)]
    return word


def distance_one(left: str, right: str) -> bool:
    """Различаются одной правкой: заменой, вставкой или удалением буквы."""
    if not isinstance(left, str) or not isinstance(right, str):
        return False
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(1 for a, b in zip(left, right, strict=True) if a != b) == 1
    short, long = (left, right) if len(left) < len(right) else (right, left)
    i = j = skipped = 0
    while i < len(short) and j < len(long):
        if short[i] == long[j]:
            i += 1
        else:
            if skipped:
                return False
            skipped = 1
        j += 1
    return True


def known_forms(names: Iterable[str]) -> dict[str, str]:
    """Основа имени → написание, как назвал человек. Из «Ани Петровой» берутся слова «Аня» и «Петрова»."""
    found: dict[str, str] = {}
    try:
        iterator = iter(names) if names else iter(())  # None/пусто — как пустой список: вызывающие вправе не знать имён
    except TypeError:
        iterator = iter(())  # имена числом/мусором: перебирать нечего, а не TypeError
    for name in iterator:
        if not isinstance(name, str):
            continue  # список имён мог прийти из битого файла настроек: не наши типы пропускаем молча
        for word in _LETTERS.findall(name):
            if len(norm(word)) < MIN_NAME_LEN:
                continue
            found.setdefault(_stem(norm(word)), word)
    return found


def _fix_word(match: re.Match[str], forms: dict[str, str]) -> str:
    word = match.group(0)
    low = norm(word)
    key = _stem(low)
    if key in forms:
        return word  # слово уже правильно или это форма имени — не трогаем
    from govorilka.names import known_name  # отложенный импорт: names → transcript → …

    if known_name(low):
        return word  # это другое настоящее имя («Маша» рядом с «Мишей») — переписывать нельзя
    for name_key, spelling in forms.items():
        if abs(len(word) - len(spelling)) > 1:  # дальше одного символа по длине — это похожее слово или прозвище
            continue
        if not (low[0] == name_key[0] and distance_one(key, name_key)):
            continue
        if key[-1:] != name_key[-1:]:  # конец основы цел: правим только середину
            continue
        fixed = spelling[: len(name_key)] + word[len(key):]  # основа имени + окончание слова
        return fixed if word[:1].isupper() else fixed.lower()
    return word


def correct(text: str, names: Iterable[str]) -> str:
    """Поправляет слова с повреждённой основой имени. Остальной текст остаётся как есть."""
    if not isinstance(text, str):
        return ""
    forms = known_forms(names)
    if not forms:
        return text
    from govorilka.words import _in_url  # отложенный импорт: словарь тянет за собой слова

    def fix(match: re.Match[str]) -> str:
        if _in_url(text, match.start(), match.end()):
            return match.group(0)  # внутри ссылки или адреса почты не правим
        return _fix_word(match, forms)

    return _LETTERS.sub(fix, text)
