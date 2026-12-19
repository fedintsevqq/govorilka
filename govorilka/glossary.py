"""Словарь правильных написаний: имена, термины и продукты, которые распознавание слышит по-своему.

Разговор пестрит «кубернетесом» и «джирой», а в заметках нужно «Kubernetes» и «Jira». Словарь состоит из
двух частей: огромного встроенного списка (govorilka/data/glossary.tsv) и личного файла человека
(glossary.txt рядом с настройками) — личный важнее. К вариантам подходит и словоформа («джирой» найдётся
по «джире»), а после каждого созвона Говорилка сама досматривает разговор: если слово встречается в двух
написаниях и отличается одной буквой, более частое написание запоминается как правильное.
"""

from __future__ import annotations

import logging
import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

from govorilka import lexicon, words
from govorilka.config import DATA_DIR, PACKAGE_DIR
from govorilka.search import norm, stem

log = logging.getLogger(__name__)

BUILTIN_FILE = PACKAGE_DIR / "data" / "glossary.tsv"
PERSONAL_FILE = DATA_DIR / "glossary.txt"

# Русские окончания после варианта: «джирой», «гитхабом», «кубернетесе» находятся по «джире», «гитхабу», «кубернетесу».
_ENDINGS = ("ами", "ями", "ого", "ому", "ыми", "ов", "ев", "ей", "ах", "ях", "ам", "ям",
            "ой", "ою", "ее", "ые", "ие", "ом", "ем", "а", "я", "у", "ю", "е", "и", "ы", "о", "й", "ь")
_ENDING = rf"(?:{'|'.join(_ENDINGS)})?"
_WORDS = re.compile(r"[а-яёa-z]+", re.IGNORECASE)
MIN_LEARN_COUNT = 3  # столько раз слово должно прозвучать в двух написаниях, чтобы словарь его запомнил
MIN_LEARN_DOMINANT = 2  # правильное написание должно встречаться не меньше двух раз


def _read_pairs(path: Path) -> list[tuple[str, list[str]]]:
    """Строки файла словаря: «Написание<TAB>вариант, вариант». Пустые строки и комментарии — мимо."""
    pairs: list[tuple[str, list[str]]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return pairs
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "\t" not in line:
            continue
        canonical, _, raw = line.partition("\t")
        variants = [norm(v.strip()) for v in raw.split(",") if v.strip()]
        if canonical.strip() and variants:
            pairs.append((canonical.strip(), variants))
    return pairs


def _table() -> dict[str, str]:
    """Вариант (нормализованный) → написание. Личный словарь перекрывает встроенный."""
    table: dict[str, str] = {}
    for path in (BUILTIN_FILE, PERSONAL_FILE):
        for canonical, variants in _read_pairs(path):
            for variant in variants:
                table[variant] = canonical
    return table


def _pattern(table: dict[str, str]) -> re.Pattern[str]:
    """Слова — с возможным русским окончанием, словосочетания — как есть. Длинные варианты важнее коротких."""
    words = sorted((v for v in table if " " not in v), key=len, reverse=True)
    phrases = sorted((v for v in table if " " in v), key=len, reverse=True)
    parts = [re.escape(p).replace(r"\ ", r"\s+") for p in phrases]
    parts += [re.escape(w) + _ENDING for w in words]
    return re.compile(rf"(?<![а-яёa-z-])({'|'.join(parts)})(?![а-яёa-z-])", re.IGNORECASE)


def _canonical(table: dict[str, str], token: str) -> str | None:
    """Написание по слову из текста: сначала как есть, затем без русского окончания."""
    hit = table.get(token)
    if hit:
        return hit
    for ending in _ENDINGS:
        if token.endswith(ending) and token[: -len(ending)] in table:
            return table[token[: -len(ending)]]
    return None


def correct(text: str) -> str:
    """Заменяет варианты на каноническое написание. Формы слов, которых нет в словаре, не трогает."""
    table = _table()
    if not table:
        return text
    flat = text.replace("ё", "е").replace("Ё", "Е")  # длина та же — позиции совпадают с оригиналом
    pieces = [(m.start(), m.end(), _canonical(table, norm(m.group(1)))) for m in _pattern(table).finditer(flat)]
    for start, end, canonical in reversed(pieces):
        if canonical:
            text = text[:start] + canonical + text[end:]
    return text


def terms(text: str) -> list[str]:
    """Какие термины из словаря прозвучали в тексте — в порядке появления и в правильном написании."""
    table = _table()
    if not table:
        return []
    flat = text.replace("ё", "е").replace("Ё", "Е")
    found: list[str] = []
    for match in _pattern(table).finditer(flat):
        canonical = _canonical(table, norm(match.group(1)))
        if canonical and canonical not in found:
            found.append(canonical)
    return found


def _known() -> set[str]:
    known = set(_table())
    for canonical, variants in _read_pairs(BUILTIN_FILE) + _read_pairs(PERSONAL_FILE):
        known.add(norm(canonical))
        known.update(variants)
    return known


def suggest(lines: Iterable[str]) -> list[tuple[str, str]]:
    """Пары «ошибка → правильное написание» из слов разговора.

    Берём слова, которые отличаются одной буквой («Марына»/«Марина») и не являются формами одного слова
    («теста»/«тесте» отсекаются стеммером). Канон — более частое написание, но только если слово в двух
    написаниях прозвучало в сумме достаточно раз, чтобы это не было случайностью.
    """
    counts: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    for line in lines:
        for word in _WORDS.findall(line):
            low = norm(word)
            if len(low) >= 4:
                counts[low] += 1
                spellings.setdefault(low, Counter())[word] += 1
    from govorilka.names import known_name  # отложенный импорт: names → transcript → glossary

    known = _known()
    pairs: list[tuple[str, str]] = []
    taken: set[str] = set()
    for rare, rare_count in sorted(counts.items(), key=lambda item: (-item[1], item[0])):
        if rare in known or rare in taken:
            continue
        best: tuple[tuple[int, str], str] | None = None
        for word, count in counts.items():
            if word in known or word in taken or word == rare:
                continue
            if abs(len(word) - len(rare)) > 1 or word[0] != rare[0] or stem(word) == stem(rare):
                continue
            if not lexicon.distance_one(word, rare):
                continue
            named, name_rare = known_name(word), known_name(rare)
            if words.known(rare) and words.known(word):
                continue  # два настоящих слова рядом — это не ошибка распознавания, а разные слова
            if named and not name_rare:  # настоящее имя — истина в последней инстанции, даже если реже
                # осечку рядом с именем ловим и по двум репликам: «марына» — не слово, «Марина» — имя
                ok = rare_count + count >= (MIN_LEARN_COUNT if words.known(rare) else 2)
            elif name_rare and not named:
                continue  # каноном должно быть имя, а не наоборот
            else:
                ok = count > rare_count and count >= MIN_LEARN_DOMINANT
            score = (count, word)
            if ok and (best is None or score > best[0]):
                best = (score, named or spellings[word].most_common(1)[0][0])
        if best:
            pairs.append((rare, best[1]))  # канон — правильное имя или как слово писали чаще
            taken.add(rare)
    return pairs


def learn(lines: Iterable[str]) -> list[tuple[str, str]]:
    """Запоминает найденные пары в личный словарь. Возвращает, что запомнилось."""
    pairs = suggest(lines)
    if not pairs:
        return []
    with PERSONAL_FILE.open("a", encoding="utf-8") as out:
        for rare, dominant in pairs:
            out.write(f"{dominant}\t{rare}\n")
    log.info("Словарь запомнил написания: %s", pairs)
    return pairs
