"""Словарь правильных написаний: имена, термины и продукты, которые распознавание слышит по-своему.

Разговор пестрит «кубернетесом» и «джирой», а в заметках нужно «Kubernetes» и «Jira». Словарь состоит из
двух частей: огромного встроенного списка (govorilka/data/glossary.tsv) и личного файла человека
(glossary.txt рядом с настройками) — личный важнее. К вариантам подходит и словоформа («джирой» найдётся
по «джире»), а после каждого созвона Говорилка сама досматривает разговор: если слово встречается в двух
написаниях и отличается одной буквой, более частое написание запоминается как правильное.
"""

from __future__ import annotations

import json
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
FIXES_FILE = DATA_DIR / "word_fixes.json"  # счётчик ручных правок слов (волна 3, Q6): переживает рестарт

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
        # путь строкой от вызывающего — нормализуем; мусором — пустой словарь, а не AttributeError
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()  # BOM в начале испортила бы первую пару словаря
    except (OSError, TypeError, ValueError):
        return pairs
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "\t" not in line:
            continue
        canonical, _, rest = line.partition("\t")
        variants = [norm(v.strip()) for v in rest.split(",") if v.strip()]
        if canonical.strip() and variants:
            pairs.append((canonical.strip(), variants))
    return pairs


_builtin_cache: dict[str, str] | None = None  # встроенный словарь не меняется: читаем его один раз
_full_cache: tuple[float, dict[str, str], re.Pattern[str]] | None = None  # полная таблица + регулярка, по mtime личного файла


def _full() -> tuple[dict[str, str], re.Pattern[str]]:
    """Таблица «вариант → написание» и регулярка по ней. Личный словарь перекрывает встроенный."""
    global _builtin_cache, _full_cache
    if _builtin_cache is None:
        cache: dict[str, str] = {}
        for canonical, variants in _read_pairs(BUILTIN_FILE):
            for variant in variants:
                cache[variant] = canonical
        _builtin_cache = cache
    mtime = PERSONAL_FILE.stat().st_mtime if PERSONAL_FILE.exists() else 0.0
    if _full_cache is None or _full_cache[0] != mtime:
        table = dict(_builtin_cache)
        for canonical, variants in _read_pairs(PERSONAL_FILE):
            for variant in variants:
                table[variant] = canonical
        _full_cache = (mtime, table, _pattern(table))
    return _full_cache[1], _full_cache[2]


def _table() -> dict[str, str]:
    """Вариант (нормализованный) → написание."""
    return _full()[0]


def canonical_terms() -> list[str]:
    """Канонические написания с латиницей (Kubernetes, Jira) из обоих словарей — для живого перевода (LT-1).

    Длинные первыми: порядок важен, когда один термин — начало другого.
    """
    return sorted({c for c in _table().values() if re.search(r"[a-zA-Z]", c)}, key=len, reverse=True)


def _invalidate() -> None:
    """Мы сами переписали личный словарь: кэш перестроится при следующем обращении."""
    global _full_cache
    _full_cache = None


def _pattern(table: dict[str, str]) -> re.Pattern[str]:
    """Слова — с возможным русским окончанием, словосочетания — как есть. Длинные варианты важнее коротких."""
    words = sorted((v for v in table if " " not in v), key=len, reverse=True)
    phrases = sorted((v for v in table if " " in v), key=len, reverse=True)
    parts = [re.escape(p).replace(r"\ ", r"\s+") for p in phrases]
    parts += [re.escape(w) + _ENDING for w in words]
    return re.compile(rf"(?<![а-яёa-z-])({'|'.join(parts)})(?![а-яёa-z-])", re.IGNORECASE)


_URL_OR_EMAIL = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\S+@\S+")


def _in_url(text: str, start: int, end: int) -> bool:
    """Попал ли кусок текста внутрь ссылки или адреса почты: там правильное написание уже задано автором."""
    return any(span.start() <= start and end <= span.end() for span in _URL_OR_EMAIL.finditer(text))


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
    if not isinstance(text, str):
        return ""
    table, pattern = _full()
    if not table:
        return text
    flat = text.replace("ё", "е").replace("Ё", "Е")  # длина та же — позиции совпадают с оригиналом
    pieces = [(m.start(), m.end(), _canonical(table, norm(m.group(1)))) for m in pattern.finditer(flat)
              if not _in_url(flat, m.start(), m.end())]  # ссылка «https://slack.com/слак» не должна сломаться
    for start, end, canonical in reversed(pieces):
        if canonical:
            text = text[:start] + canonical + text[end:]
    return text


def terms(text: str) -> list[str]:
    """Какие термины из словаря прозвучали в тексте — в порядке появления и в правильном написании."""
    if not isinstance(text, str):
        return []  # как у correct(): не текст — терминов нет, а не AttributeError на replace
    table, pattern = _full()
    if not table:
        return []
    flat = text.replace("ё", "е").replace("Ё", "Е")
    found: list[str] = []
    for match in pattern.finditer(flat):
        canonical = _canonical(table, norm(match.group(1)))
        if canonical and canonical not in found and not _in_url(flat, match.start(), match.end()):
            found.append(canonical)
    return found


def personal_pairs() -> list[tuple[str, str]]:
    """Пары личного словаря (вариант, написание) — как их показываем в настройках."""
    return [(variant, canonical) for canonical, variants in _read_pairs(PERSONAL_FILE) for variant in variants]


def _write_personal(pairs: list[tuple[str, str]]) -> None:
    """Переписывает личный словарь целиком и атомарно: сбой записи не должен терять файл."""
    PERSONAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = PERSONAL_FILE.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as out:
        for canonical, variant in pairs:
            out.write(f"{canonical}\t{variant}\n")
    tmp.replace(PERSONAL_FILE)


def add_pair(variant: str, canonical: str) -> bool:
    """Добавляет пару в личный словарь: «как слышится» → «как правильно». Существующую переписывает."""
    if not isinstance(variant, str) or not isinstance(canonical, str):
        return False  # пара мусором в файл не попадёт, а не AttributeError на strip
    variant, canonical = norm(variant.strip()), canonical.strip()
    # таб, перевод строки и запятая ломали бы формат файла: варианты перечисляются через запятую,
    # «Сбер, банк» превратился бы в два варианта
    variant = re.sub(r"[\t\r\n,]+", " ", variant)
    variant = re.sub(r"\s+", " ", variant).strip()
    canonical = re.sub(r"[\t\r\n]+", " ", canonical).strip()
    if not variant or not canonical:
        return False
    kept = [(c, v) for c, vs in _read_pairs(PERSONAL_FILE) for v in vs if v != variant]
    _write_personal([*kept, (canonical, variant)])
    _invalidate()
    return True


def remove_pair(variant: str) -> bool:
    """Убирает вариант из личного словаря."""
    if not isinstance(variant, str):
        return False
    variant = norm(variant.strip())
    kept = [(c, v) for c, vs in _read_pairs(PERSONAL_FILE) for v in vs if v != variant]
    _write_personal(kept)
    _invalidate()
    return True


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
    try:
        iterator = iter(lines)
    except TypeError:
        return []  # строки мусором — подсказок нет, а не TypeError посреди разговора
    counts: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = {}
    for line in iterator:
        if not isinstance(line, str):
            continue
        for word in _WORDS.findall(line):
            low = norm(word)
            if len(low) >= 3:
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
            if min(len(word), len(rare)) < 4 and not (named and not name_rare):
                continue  # короткие пары без настоящего имени рядом — слишком много случайных совпадений
            if named and not name_rare:  # настоящее имя — истина в последней инстанции, даже если реже
                # осечку рядом с именем ловим и по двум репликам: «марына» — не слово, «Марина» — имя;
                # «ана» при этом — слово словаря, но рядом с настоящим именем «Анна» это всё равно осечка
                ok = rare_count + count >= (MIN_LEARN_COUNT if words.known(rare) else 2)
            elif name_rare and not named:
                continue  # каноном должно быть имя, а не наоборот
            elif words.known(rare) and words.known(word):
                continue  # два настоящих слова рядом — это не ошибка распознавания, а разные слова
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
    PERSONAL_FILE.parent.mkdir(parents=True, exist_ok=True)
    with PERSONAL_FILE.open("a", encoding="utf-8") as out:
        for rare, dominant in pairs:
            out.write(f"{dominant}\t{rare}\n")
    _invalidate()
    log.info("Словарь запомнил написания: %s", pairs)
    return pairs


def _read_fixes() -> dict[str, dict[str, object]]:
    """Счётчик ручных правок из JSON; битый файл или мусорные записи — пустой словарь, а не падение."""
    try:
        data = json.loads(FIXES_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    fixes: dict[str, dict[str, object]] = {}
    for key, entry in data.items():
        if not isinstance(key, str) or not isinstance(entry, dict):
            continue
        count, canonical = entry.get("count"), entry.get("canonical")
        if (isinstance(count, int) and not isinstance(count, bool) and count >= 1
                and isinstance(canonical, str) and canonical):
            fixes[key] = {"count": count, "canonical": canonical}
    return fixes


def _write_fixes(fixes: dict[str, dict[str, object]]) -> None:
    """Переписывает счётчик правок целиком и атомарно: сбой записи не теряет прошлые правки."""
    FIXES_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = FIXES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(fixes, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(FIXES_FILE)


def remember_fix(heard: object, fixed: object) -> bool:
    """Запоминает ручную правку слова; со второй такой же пара уходит в личный словарь.

    Возвращает True, когда пара только что легла в словарь (можно похвастаться тостом).
    Одноразовые правки копятся в word_fixes.json рядом с личным словарём: счётчик переживает
    рестарт программы. Передумал человек (другой вариант того же слова) — счёт с нуля.
    """
    if not isinstance(heard, str) or not isinstance(fixed, str):
        return False
    variant = norm(heard.strip())
    canonical = re.sub(r"[\t\r\n]+", " ", fixed.strip()).strip()
    if not variant or not canonical or norm(canonical) == variant:
        return False  # пусто или то же слово с другим регистром: учить нечего
    fixes = _read_fixes()
    entry = fixes.get(variant)
    prev = entry.get("count") if entry else None
    if entry is not None and entry.get("canonical") == canonical and isinstance(prev, int) and not isinstance(prev, bool):
        count = prev + 1
    else:
        count = 1
    if count >= 2:
        del fixes[variant]  # пара осела в словаре — счётчик её больше не хранит
        _write_fixes(fixes)
        return add_pair(heard.strip(), canonical)
    fixes[variant] = {"count": count, "canonical": canonical}
    _write_fixes(fixes)
    return False


def fix_suggestion(word: object) -> str | None:
    """Наша прошлая правка этого слова — подсказка в клике по слову, даже до второй правки.

    После второй правки запись из счётчика убрана, но слово уже в личном словаре — подсказка
    читается оттуда: своя правка предлагается, пока словарь её помнит.
    """
    if not isinstance(word, str):
        return None
    key = norm(word.strip())
    entry = _read_fixes().get(key)
    canonical = entry.get("canonical") if entry else None
    if isinstance(canonical, str) and canonical:
        return canonical
    return _table().get(key)


def fix_pairs(old: object, new: object) -> list[tuple[str, str]]:
    """Пары «было → стало» из ручной правки реплики целиком: слова по позициям, изменившиеся.

    Вставки и удаления — не пары: число слов изменилось, сопоставлять нечего, словарь молчит.
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return []
    before, after = _WORDS.findall(old), _WORDS.findall(new)
    if len(before) != len(after):
        return []
    return [(a, b) for a, b in zip(before, after, strict=True) if norm(a) != norm(b)]
