"""Умный поиск по прошлым созвонам: слова в любом падеже и склонении, время реплики и контекст.

Сохранённые расшифровки — Markdown-файлы из transcript.py. Ищем по всему тексту файла, а совпадение
считаем по основам слов: «встреча» найдёт «встречу» и «встречами», надиктованное слово без окончания — тоже.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

# Строки транскрипта в Markdown (см. transcript.format_line)
# имя говорящего может содержать двоеточие («Марина: менеджер») — поэтому группы не жадные до конца строки
_TRANSLATION_PREFIXES = ("> EN:", ">EN:", "> RU:", ">RU:")  # LT-1/LT-2: строки перевода под репликой
_UTTERANCE = re.compile(r"^\*\*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s+(.+?):\*\*\s*(.*)$")
_MARK = re.compile(r"^\*\*\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s+★\s*(.*?)\*\*$")
_NOTE = re.compile(r"^_\[(\d{1,2}:\d{2}(?::\d{2})?)\]\s+(.*?)_$")
_DATE = re.compile(r"^Дата:\s*(.+)$", re.MULTILINE)
_HEADING = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_WORD = re.compile(r"[0-9a-zа-яё]+", re.IGNORECASE)
_MARKUP = re.compile(r"[*_`#>•]+")  # дефисы внутри слов («по-моему») — не разметка

# Русские окончания от длинных к коротким: обрезаем до основы, чтобы «встреча», «встречу»
# и «встречами» сходились. Основа короче четырёх букв не остаётся: короткие слова ищем точно.
ENDINGS = (
    "ами", "ями", "ого", "его", "ому", "ему", "ыми", "ими",
    "ться", "тся", "ешь", "ете", "ите", "уть", "ать", "ять", "ить", "еть",
    "ой", "ей", "ий", "ый", "ая", "яя", "ую", "юю", "ое", "ее", "ые", "ие",
    "ах", "ях", "ов", "ев", "ам", "ям", "ом", "ем", "ть", "ла", "ло", "ли",
    "ут", "ют", "ат", "ят", "ет", "ит", "ем",
    "а", "я", "ы", "и", "е", "о", "у", "ю", "ь", "й",
)

MAX_RESULTS = 50  # больше на экране не показываем: ищем точное, а не весь архив


@dataclass(frozen=True)
class Match:
    """Найденная строка одного из прошлых созвонов."""

    file: Path
    title: str
    when: str  # «12.01.2026 14:30» из шапки файла
    stamp: str  # «12:34» — время в записи; пусто для итогов и служебных строк
    speaker: str
    text: str  # строка без Markdown-разметки
    line: int  # номер строки в файле (с единицы)
    translation: str = ""  # перевод реплики (строка > EN:/> RU: в файле), пусто — перевода нет


def norm(word: str) -> str:
    return word.lower().replace("ё", "е") if isinstance(word, str) else ""


def words(text: str) -> list[str]:
    """Слова текста в нормализованном виде: нижний регистр, «ё» как «е», без знаков препинания."""
    if not isinstance(text, str):
        return []  # не текст — слов нет, а не TypeError из findall
    return [norm(word) for word in _WORD.findall(text)]


def stem(word: str) -> str:
    """Основа слова: обрезает типовое окончание, оставляя не меньше четырёх букв."""
    if not isinstance(word, str):
        return ""
    for ending in ENDINGS:
        if word.endswith(ending) and len(word) - len(ending) >= 4:
            return word[: -len(ending)]
    return word


def _forms_match(query_word: str, text_word: str) -> bool:
    """Слово запроса попадает в слово текста в любом падеже или склонении.

    Сравниваем основы: «встреча», «встречу» и «встречами» сходятся, обрезанное голосом окончание — тоже,
    а короткие слова ищем точно, чтобы «кот» не находил «котировку».
    """
    left, right = stem(query_word), stem(text_word)
    if left == right:
        return True
    if len(left) >= 4 and right.startswith(left):
        return True
    from govorilka import words  # отложенный импорт: словарь грузится, только когда понадобился

    if words.normal(query_word) == words.normal(text_word):  # «людей» и «человека» сходятся по словарю
        return True
    return len(right) >= 4 and left.startswith(right)


def _parse_query(query: str) -> tuple[list[str], list[tuple[str, ...]], list[str], list[tuple[str, ...]]]:
    """Запрос разбирается на слова, фразы в кавычках и исключения с минусом (слова и фразы).

    «встреча "по бюджету" -отмена -"смета в конце"» → слова ['встреча'], фразы [('по', 'бюджету')],
    слова-исключения ['отмена'], фразы-исключения [('смета', 'в', 'конце')].
    """
    # русская раскладка печатает «ёлочки» и „лапки“, а не прямые кавычки: для разбора фраз их приравниваем
    query = re.sub(r'[«„“”»]', '"', query)
    phrases: list[tuple[str, ...]] = []
    excluded_phrases: list[tuple[str, ...]] = []
    for match in re.finditer(r'(-?)\s*"([^"]*)"', query):
        phrase = tuple(words(match.group(2)))
        if phrase:
            (excluded_phrases if match.group(1) else phrases).append(phrase)
    rest = re.sub(r'-?\s*"[^"]*"', " ", query)
    wanted: list[str] = []
    excluded: list[str] = []
    for token in rest.split():
        if token.startswith("-") and token[1:].strip():
            excluded.extend(words(token[1:]))
        else:
            wanted.extend(words(token))
    return wanted, phrases, excluded, excluded_phrases


def _phrase_matches(phrase: tuple[str, ...], found: list[str]) -> bool:
    """Фраза попадает в строку, если её слова идут подряд (каждое — в любой форме)."""
    size = len(phrase)
    return any(
        all(_forms_match(phrase[i], found[start + i]) for i in range(size))
        for start in range(len(found) - size + 1)
    )


def line_matches(query: str, line: str) -> bool:
    """Строка попадает под запрос: каждое слово и каждая фраза (в любой форме) есть в ней,
    ни одного слова-исключения. Пустой запрос (только исключения) ничего не находит."""
    if not isinstance(query, str):
        return False  # запрос мусором — просто «не совпало», а не TypeError из re
    wanted, phrases, excluded, excluded_phrases = _parse_query(query)
    if not wanted and not phrases:
        return False
    found = words(line)
    if any(any(_forms_match(bad, word) for word in found) for bad in excluded):
        return False
    if any(_phrase_matches(phrase, found) for phrase in excluded_phrases):
        return False
    if not all(any(_forms_match(wanted_word, word) for word in found) for wanted_word in wanted):
        return False
    return all(_phrase_matches(phrase, found) for phrase in phrases)


def _plain(line: str) -> str:
    line = re.sub(r"^\s*[-–—]\s+", "", line)  # маркер списка, но не дефис внутри «по-моему»
    return _MARKUP.sub("", line).strip()


def _search_file(path: Path, text: str, query: str, budget: int,
                 keep: Callable[[Match], bool] | None = None) -> list[Match]:
    if budget <= 0:
        return []
    heading = _HEADING.search(text)
    date = _DATE.search(text)
    title = (heading.group(1).strip() if heading else "") or "Созвон"
    when = date.group(1).strip() if date else ""
    found: list[Match] = []
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        if line.lstrip().startswith(_TRANSLATION_PREFIXES):
            continue  # строка перевода — часть реплики строкой выше, а не отдельная находка
        translation = ""
        if number < len(lines):
            nxt = lines[number].lstrip()
            for prefix in _TRANSLATION_PREFIXES:  # LT-2: перевод бывает английским (EN:) и русским (RU:)
                if nxt.startswith(prefix):
                    translation = nxt[len(prefix):].strip()
                    break
        if not line_matches(query, line + " " + translation):
            continue
        stamp = speaker = ""
        body = line
        if match := _UTTERANCE.match(line):
            stamp, speaker, body = match.group(1), match.group(2).strip(), match.group(3)
        elif match := _MARK.match(line):
            stamp, body = match.group(1), match.group(2)
        elif match := _NOTE.match(line):
            stamp, body = match.group(1), match.group(2)
        item = Match(file=path, title=title, when=when, stamp=stamp, speaker=speaker,
                     text=_plain(body), line=number, translation=translation)
        if keep is not None and not keep(item):
            continue  # фильтры до лимита: иначе чужие реплики съедали бы бюджет, и свои не находились
        found.append(item)
        if len(found) >= budget:
            break
    return found


def search(folder: Path | str, query: str, limit: int = MAX_RESULTS, speaker: str = "", days: int = 0,
           now: datetime | None = None) -> list[Match]:
    """Ищет по сохранённым расшифровкам в папке. Новые созвоны идут первыми.

    Фильтры: speaker — реплики только этого участника (без учёта регистра);
    days — только созвоны за последние дни (1 — сегодня, 7 — неделя, 31 — месяц).
    """
    if not isinstance(query, str):  # не запрос — ничего не найдено, а не TypeError
        return []
    wanted, phrases, _excluded, _excluded_phrases = _parse_query(query)
    if not wanted and not phrases:
        return []
    try:
        root = Path(folder) if folder else None
    except (TypeError, ValueError):
        return []  # папку мусором в путь не собрать: ничего не найдено, поиск продолжается
    if root is None or not root.is_dir():
        return []
    speaker = speaker.strip().lower() if isinstance(speaker, str) else ""
    try:
        days = int(days)
    except (TypeError, ValueError):
        days = 0  # фильтр по дням мусором — без фильтра, а не TypeError из timedelta
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = MAX_RESULTS  # лимит мусором — обычный максимум, а не TypeError на вычитании
    if not isinstance(now, datetime):
        now = None  # момент мусором — как не задан (сегодня), а не AttributeError на replace
    if days == 1:
        # «сегодня» — календарный день: вчерашний вечерний созвон в 1 утра уже не сегодня
        deadline = (now or datetime.now()).replace(hour=0, minute=0, second=0, microsecond=0)
    elif days:
        deadline = (now or datetime.now()) - timedelta(days=days)
    else:
        deadline = None
    def keep(match: Match) -> bool:
        if speaker and not _speaker_hit(speaker, match.speaker):
            return False
        if deadline is not None:
            when = _parse_when(match.when)
            return when is not None and when >= deadline
        return True

    # M1 шаг 3: читаем обе раскладки — плоскую (старые записи) и папки созвонов; порядок — по времени файла
    candidates = [path for path in (*root.glob("*.md"), *root.glob("*/*.md")) if path.is_file()]

    def _newest(path: Path) -> tuple[float, str]:
        try:
            return path.stat().st_mtime, str(path)
        except OSError:
            return 0.0, str(path)

    out: list[Match] = []
    for path in sorted(candidates, key=_newest, reverse=True):  # новые созвоны выше
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out.extend(_search_file(path, text, query, limit - len(out), keep))  # общий лимит, а не на каждый файл
        if len(out) >= limit:
            break
    return out[:limit]


def _speaker_hit(wanted: str, speaker: str) -> bool:
    """Фильтр по участнику: «я» не должен попадать в «Мария», а «Собеседник» — в «Собеседник 1»."""
    low = speaker.lower()
    if wanted == low:
        return True
    match = re.search(rf"(?<![а-яёa-z]){re.escape(wanted)}", low)
    if not match:
        return False
    # «Собеседник 1» — другой участник, а не «Собеседник»: цифра после имени не считается его продолжением
    return not re.fullmatch(r"\s*\d+", low[match.end():])


def _parse_when(when: str) -> datetime | None:
    try:
        return datetime.strptime(when, "%d.%m.%Y %H:%M")
    except (TypeError, ValueError):
        return None


def relevant_lines(query: str, lines: list[str], limit: int = 8) -> list[str]:
    """Реплики, важные для вопроса: чем больше слов запроса совпадает (в любой форме), тем выше.

    Переиспользуется подсказками в звонке: модель отвечает с опорой на те места разговора, где
    обсуждалось то, о чём спрашивают, а не только на последние фразы.
    """
    if not isinstance(query, str):
        return []
    wanted = words(query)
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 8  # лимит мусором — обычный, а не TypeError на сравнении
    if not wanted or limit <= 0:
        return []
    if isinstance(lines, str):
        lines = [lines]
    elif not isinstance(lines, (list, tuple)):
        lines = []  # строки мусором (число/None): важных реплик нет, а не TypeError на переборе
    scored: list[tuple[int, int, str]] = []
    for index, line in enumerate(lines or []):
        if not isinstance(line, str):
            continue
        found = words(line)
        hits = sum(1 for wanted_word in wanted if any(_forms_match(wanted_word, word) for word in found))
        if hits:
            scored.append((-hits, -index, line))  # при равенстве свежие реплики важнее
    scored.sort()
    return [line for _, _, line in scored[:limit]]
