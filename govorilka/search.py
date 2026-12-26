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

# Смысловые сорта реплик (волна 3, Q4): по ним фильтруются поиск и лента.
TAGS = ("decision", "deadline", "money")  # решения / сроки / суммы — в этом порядке идут теги строки

_MONTHS = r"(?:января|февраля|марта|апреля|мая|июня|июля|августа|сентября|октября|ноября|декабря)"
_WEEKDAYS = r"(?:понедельник|вторник|сред[ауе]|четверг|пятниц|суббот|воскресень)\w*"
_NUM = r"\d{1,3}(?:[\s\u00a0]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?"
_MAGNITUDE = r"(?:тыс\.?|млн\.?|миллион\w*|миллиард\w*)"
_CURRENCY = r"(?:₽|руб\w*|доллар\w*|евро|[$€])"
_MONEY = re.compile(rf"(?:{_NUM}\s*{_MAGNITUDE}(?:\s*{_CURRENCY})?|{_NUM}\s*{_CURRENCY})", re.IGNORECASE)
_DATE_TEXT = re.compile(rf"\d{{1,2}}[.\-/]\d{{1,2}}(?:[.\-/]\d{{2,4}})?|\d{{1,2}}\s+{_MONTHS}", re.IGNORECASE)
_WEEKDAY = re.compile(rf"\b{_WEEKDAYS}", re.IGNORECASE)
_NUMBER = re.compile(_NUM)
_NAME = re.compile(r"[А-ЯЁA-Z][а-яёa-z]{1,}")
_DECISION_STEMS = ("реш", "договор", "согласов", "утверд", "одобр", "постанов", "голосован")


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
    tags: tuple[str, ...] = ()  # смысловые сорта строки (волна 3, Q4): решение / срок / сумма


def classify(text: object) -> tuple[str, ...]:
    """Смысловые теги реплики (волна 3, Q4): решение, срок, сумма — по словам и сущностям текста.

    Решения — «решили», «договорились», «согласовали»; сроки — дата, день недели, «дедлайн», «срок»;
    суммы — число с валютой или порядком («1,5 млн рублей», «300 тыс.»). Мусор вместо текста — тегов нет.
    """
    if not isinstance(text, str):
        return ()
    low = norm(text)
    found: set[str] = set()
    if any(stem_word in low for stem_word in _DECISION_STEMS):
        found.add("decision")
    if _DATE_TEXT.search(text) or _WEEKDAY.search(text) or "дедлайн" in low or "срок" in low:
        found.add("deadline")
    if _MONEY.search(text):
        found.add("money")
    return tuple(tag for tag in TAGS if tag in found)


def entities(text: object) -> tuple[dict[str, object], ...]:
    """Сущности текста для подсветки в ленте (волна 3, Q4): суммы, даты, числа и имена.

    Каждая сущность — {\"start\", \"end\", \"kind\"} с позициями в исходном тексте; перекрытия убираются
    в пользу суммы и даты перед числом, а числа — перед именем. Имя в начале фразы («Аня сказала…»)
    сущностью не считается: это начало предложения, а не упомянутый человек.
    """
    if not isinstance(text, str):
        return ()
    candidates: list[tuple[int, int, str, int]] = []  # начало, конец, вид, приоритет (меньше — важнее)
    for match in _MONEY.finditer(text):
        candidates.append((match.start(), match.end(), "money", 0))
    for match in _DATE_TEXT.finditer(text):
        candidates.append((match.start(), match.end(), "date", 0))
    for match in _WEEKDAY.finditer(text):
        candidates.append((match.start(), match.end(), "date", 0))
    for match in _NUMBER.finditer(text):
        end = match.end() + (1 if text[match.end():match.end() + 1] == "%" else 0)
        candidates.append((match.start(), end, "number", 1))
    for match in _NAME.finditer(text):
        if _is_sentence_start(text, match.start()):
            continue
        candidates.append((match.start(), match.end(), "name", 2))
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, int, str]] = []
    for start, end, kind, _prio in sorted(candidates, key=lambda item: (item[0], item[3])):
        if any(start < taken_end and end > taken_start for taken_start, taken_end in taken):
            continue
        taken.append((start, end))
        found.append((start, end, kind))
    return tuple({"start": start, "end": end, "kind": kind} for start, end, kind in sorted(found))


def _is_sentence_start(text: str, start: int) -> bool:
    """Позиция — начало фразы: до неё только пробелы или конец предыдущего предложения."""
    index = start - 1
    while index >= 0 and text[index].isspace():
        index -= 1
    return index < 0 or text[index] in ".!?\n"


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
                     text=_plain(body), line=number, translation=translation, tags=classify(body))
        if keep is not None and not keep(item):
            continue  # фильтры до лимита: иначе чужие реплики съедали бы бюджет, и свои не находились
        found.append(item)
        if len(found) >= budget:
            break
    return found


def search(folder: Path | str, query: str, limit: int = MAX_RESULTS, speaker: str = "", days: int = 0,
           now: datetime | None = None, kind: str = "") -> list[Match]:
    """Ищет по сохранённым расшифровкам в папке. Новые созвоны идут первыми.

    Фильтры: speaker — реплики только этого участника (без учёта регистра);
    days — только созвоны за последние дни (1 — сегодня, 7 — неделя, 31 — месяц);
    kind — только реплики одного смыслового сорта (decision/deadline/money, волна 3, Q4).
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
    kind = kind.strip().lower() if isinstance(kind, str) else ""
    if kind not in TAGS:
        kind = ""  # сорт мусором или пустой — без фильтра по смыслу, а не пустой результат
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
        if kind and kind not in match.tags:
            return False
        if deadline is not None:
            when = _parse_when(match.when)
            return when is not None and when >= deadline
        return True

    out: list[Match] = []
    for path in _candidate_files(root):  # новые созвоны выше
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        out.extend(_search_file(path, text, query, limit - len(out), keep))  # общий лимит, а не на каждый файл
        if len(out) >= limit:
            break
    return out[:limit]


def _candidate_files(root: Path) -> list[Path]:
    """Файлы расшифровок в обеих раскладках (плоская и папки созвонов), новые по времени файла — выше."""
    candidates = [path for path in (*root.glob("*.md"), *root.glob("*/*.md")) if path.is_file()]

    def _newest(path: Path) -> tuple[float, str]:
        try:
            return path.stat().st_mtime, str(path)
        except OSError:
            return 0.0, str(path)

    return sorted(candidates, key=_newest, reverse=True)


# Служебные слова вопроса памяти («что мы решили про бюджет в марте?»): тему несут остальные.
_STOPWORDS = frozenset({
    "что", "мы", "в", "во", "про", "о", "об", "на", "и", "это", "как", "когда", "где", "кто",
    "почему", "зачем", "какой", "какая", "какие", "до", "из", "у", "по", "для", "с", "к", "от",
    "он", "она", "они", "я", "ты", "вы", "был", "была", "было", "были", "будет", "быть", "там", "тут",
})


def ranked(folder: Path | str, query: str, limit: int = 30) -> list[Match]:
    """Реплики архива по релевантности вопросу: чем больше содержательных слов вопроса в строке, тем выше.

    В отличие от search() не требует всех слов сразу: естественный вопрос («что мы решили про бюджет
    в марте?») так не находится никогда. Служебные слова вопроса отбрасываются; при равенстве
    совпадений выше более свежие созвоны. Мусор на входе — пустой список, а не исключение.
    """
    if not isinstance(query, str):
        return []
    wanted = [word for word in words(query) if word not in _STOPWORDS]
    if not wanted:
        return []
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 30  # лимит мусором — обычный, а не TypeError на сравнении
    if limit <= 0:
        return []
    try:
        root = Path(folder) if folder else None
    except (TypeError, ValueError):
        return []
    if root is None or not root.is_dir():
        return []
    scored: list[tuple[int, float, int, Match]] = []
    for path in _candidate_files(root):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
            mtime = path.stat().st_mtime
        except OSError:
            continue
        heading = _HEADING.search(text)
        date = _DATE.search(text)
        title = (heading.group(1).strip() if heading else "") or "Созвон"
        when = date.group(1).strip() if date else ""
        lines = text.splitlines()
        for number, line in enumerate(lines, 1):
            if line.lstrip().startswith(_TRANSLATION_PREFIXES):
                continue  # строка перевода учтена в реплике строкой выше
            translation = ""
            if number < len(lines):
                nxt = lines[number].lstrip()
                for prefix in _TRANSLATION_PREFIXES:
                    if nxt.startswith(prefix):
                        translation = nxt[len(prefix):].strip()
                        break
            found = words(line + " " + translation)
            hits = sum(1 for word in wanted if any(_forms_match(word, one) for one in found))
            if not hits:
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
                         text=_plain(body), line=number, translation=translation, tags=classify(body))
            scored.append((-hits, -mtime, number, item))
    scored.sort(key=lambda entry: entry[:3])
    return [item for _hits, _mtime, _number, item in scored[:limit]]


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
