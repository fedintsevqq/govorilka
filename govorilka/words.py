"""Словарь русского языка: три миллиона словоформ — что настоящее слово, а что осечка распознавания.

Источник — морфологический словарь OpenCorpora (pymorphy3-dicts-ru, CC BY-SA; см. THIRD_PARTY_NOTICES.md).
Данные лежат в архиве govorilka/data/morph.tar.gz: при первом обращении распаковываются в данные
пользователя и грузятся за 0,03 с (память около 30 МБ, выгружается вместе с моделями).

Что даёт:
- known: есть ли слово в языке («света» — есть, «марына» — нет);
- correction: осечку распознавания («марына», «олга») поправляем на настоящее слово — с той же первой
  буквой и одной правкой. Если кандидатов несколько, выбираем осмысленный: имя из списка имён или
  самую вероятную по звучанию замену (ы/и, о/а — распознавание их путает чаще всего);
- normal: нормальная форма слова («встречами» → «встреча») — для поиска по формам слов.
"""

from __future__ import annotations

import logging
import re
import tarfile
from functools import lru_cache
from pathlib import Path
from typing import Any

from govorilka.config import DATA_DIR, PACKAGE_DIR

log = logging.getLogger(__name__)

ARCHIVE = PACKAGE_DIR / "data" / "morph.tar.gz"


def _data_dir() -> Path:
    """Папка со словарём: распакованная рядом с кодом (удобно в разработке) или в данных пользователя."""
    plain = PACKAGE_DIR / "data" / "morph"
    if (plain / "words.dawg").exists():
        return plain
    target = DATA_DIR / "morph"
    if not (target / "words.dawg").exists():
        target.mkdir(parents=True, exist_ok=True)
        with tarfile.open(ARCHIVE) as tar:
            names = tar.getnames()
            if any(name.startswith("/") or ".." in Path(name).parts for name in names):
                raise RuntimeError("подозрительный архив словаря")
            try:
                tar.extractall(target, filter="data")  # без путей за пределы папки (Python 3.12+)
            except TypeError:  # Python < 3.11.4 filter= не знает — имена сверены строкой выше
                tar.extractall(target)  # noqa: S202
        log.info("Словарь русского языка распакован в %s", target)
    return target

_CYRILLIC = "абвгдеёжзийклмнопрстуфхцчшщъыьэюя"
_ALPHABET = _CYRILLIC + _CYRILLIC.upper()
MIN_LEN = 4  # короткие слова не трогаем: «уд», «сад» править нельзя
MAX_LEN = 64  # длиннее — не слово, а мусор распознавания: перебор правок строит O(n²) строк и вешает чистку

# Замены, которые распознавание путает чаще всего: безударные о/а, ы/и после согласных, е/и/я.
_CONFUSABLE = {frozenset(pair) for pair in (("ы", "и"), ("о", "а"), ("е", "и"), ("е", "я"), ("а", "я"), ("у", "ю"), ("э", "е"), ("ё", "е"))}

_morph: Any = None  # MorphAnalyzer или False (словарь не загрузился): тип задаёт сторонняя библиотека


def unload() -> None:
    """Выгружает словарь из памяти (~30 МБ). Следующее обращение загрузит его заново за 0,03 с."""
    global _morph
    _morph = None
    normal.cache_clear()


def _analyzer() -> Any:
    global _morph
    if _morph is None:
        import pymorphy3  # тяжёлый импорт: грузим, только когда словарь понадобился (типы — в mypy.ini)

        try:
            _morph = pymorphy3.MorphAnalyzer(path=str(_data_dir()))
        except Exception as exc:  # noqa: BLE001 — без словаря работаем как раньше, просто без правок
            log.error("Словарь русского языка не загрузился: %s", exc)
            _morph = False
    return _morph or None


def known(word: str) -> bool:
    """Есть ли слово в языке. Заглавные буквы не важны: «Ольге» — да, «марына» — нет."""
    if not isinstance(word, str):  # мусор вместо слова — не слово, а не TypeError посреди фразы
        return False
    morph = _analyzer()
    if morph is None or len(word) < 2:
        return False
    return bool(morph.word_is_known(word))


@lru_cache(maxsize=100_000)
def normal(word: str) -> str:
    """Нормальная форма слова: «встречами» → «встреча». Незнакомые слова остаются как есть."""
    if not isinstance(word, str):
        return ""
    morph = _analyzer()
    if morph is None or len(word) < 2:
        return word.lower()
    try:
        return str(morph.parse(word)[0].normal_form)
    except Exception:  # noqa: BLE001 — сломанное слово не должно ломать поиск
        return word.lower()


def _edits(word: str) -> list[tuple[str, frozenset[str]]]:
    """Слова в одной правке от данного и что в ней поменялось: буква → буква (или вставка/удаление)."""
    out: list[tuple[str, frozenset[str]]] = []
    for i in range(len(word)):
        for c in _CYRILLIC:
            if c != word[i]:
                out.append((word[:i] + c + word[i + 1:], frozenset((word[i], c))))  # замена буквы
            out.append((word[:i] + c + word[i:], frozenset((c,))))  # пропущена буква
        if i + 1 < len(word) and word[i] != word[i + 1]:
            swapped = word[:i] + word[i + 1] + word[i] + word[i + 2:]
            out.append((swapped, frozenset((word[i], word[i + 1]))))  # буквы перепутаны местами
        out.append((word[:i] + word[i + 1:], frozenset((word[i],))))  # лишняя буква
    for c in _CYRILLIC:
        out.append((word + c, frozenset((c,))))  # пропущена последняя буква
    return out


def _fits_case(candidate: str, word: str) -> str:
    return candidate.capitalize() if word[:1].isupper() else candidate


_URL_OR_EMAIL = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+|\S+@\S+")


def _in_url(text: str, start: int, end: int) -> bool:
    """Внутри ссылки или адреса почты слов не правим: «https://марына.рф» и «марына@mail.ru» — это не осечка."""
    return any(span.start() <= start and end <= span.end() for span in _URL_OR_EMAIL.finditer(text))


def correction(word: str) -> str | None:
    """Правка осечки распознавания на ближайшее настоящее слово. Не уверены — возвращаем None.

    Берём только слова с той же первой буквой и одной правкой. Из нескольких кандидатов: имя из
    списка имён — главный; иначе — единственный кандидат; иначе — единственная правдоподобная
    по звучанию замена. Остальное не трогаем: лучше осечка, чем выдуманное слово.
    """
    if not isinstance(word, str):
        return None
    morph = _analyzer()
    if morph is None or not MIN_LEN <= len(word) <= MAX_LEN or not all(c in _ALPHABET for c in word):
        return None
    low = word.lower()
    if morph.word_is_known(low):
        return None
    candidates: dict[str, frozenset[str]] = {}
    for cand, edit in _edits(low):
        if cand[0] != low[0] or not morph.word_is_known(cand):
            continue
        candidates.setdefault(cand, edit)
    if not candidates:
        return None
    from govorilka.names import known_name  # отложенный импорт: names → transcript → words

    named = [cand for cand in candidates if known_name(cand.capitalize(), exact=True)]
    if word[:1].isupper() and len(named) == 1:  # имя с заглавной — почти наверняка это оно
        return _fits_case(named[0], word)
    if word[:1].isupper() and len(candidates) > 1:
        # заглавная: скорее название компании или термин («Сбере»), а не осечка; звуковая пара («Сбире»)
        # имя бы испортила, а оставить осечку безопаснее — правим только по словарю имён или единственному кандидату
        return None
    if len(candidates) == 1:
        return _fits_case(next(iter(candidates)), word)
    confusable = [
        cand for cand, edit in candidates.items()
        if (len(edit) == 2 and frozenset(edit) in _CONFUSABLE) or edit <= {"ь", "ъ"}  # олга → ольга
    ]
    if len(confusable) == 1:
        return _fits_case(confusable[0], word)
    return None


def candidates(word: str, limit: int = 3) -> list[str]:
    """Ближайшие настоящие слова для замены осечки — от самых правдоподобных.

    В отличие от correction() не боится нескольких кандидатов: выбирать человеку,
    поэтому в подсказку идут и «почти подходит» (имена и звуковые пары — первыми).
    """
    if not isinstance(word, str):
        return []
    morph = _analyzer()
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 3  # лимит мусором — обычный, а не TypeError на сравнении и срезе
    if limit <= 0:
        return []  # «покажи минус один вариант» срезом [:limit] отдавал почти весь список вместо пустого
    if morph is None or not MIN_LEN <= len(word) <= MAX_LEN or not all(c in _ALPHABET for c in word):
        return []
    low = word.lower()
    if morph.word_is_known(low):
        return []
    found: dict[str, frozenset[str]] = {}
    for cand, edit in _edits(low):
        if cand[0] != low[0] or not morph.word_is_known(cand):
            continue
        found.setdefault(cand, edit)
    if not found:
        return []
    from govorilka.names import known_name  # отложенный импорт: names → transcript → words

    named = [c for c in found if known_name(c.capitalize(), exact=True)]
    confusable = [c for c, edit in found.items()
                  if (len(edit) == 2 and frozenset(edit) in _CONFUSABLE) or edit <= {"ь", "ъ"}]
    rest = sorted(c for c in found if c not in named and c not in confusable)
    ordered: list[str] = []
    for group in (named, confusable, rest):
        for cand in group:
            if cand not in ordered:
                ordered.append(cand)
    return [_fits_case(c, word) for c in ordered[:limit]]


def correct(text: str) -> str:
    """Правит осечки распознавания в тексте. Настоящие слова и незнакомые термины не трогает."""
    if not isinstance(text, str):  # не текст — пустая строка, а не TypeError из re
        return ""
    import re

    out = text
    for match in reversed(list(re.finditer(r"[а-яёa-z]+", text, re.IGNORECASE))):
        token = match.group(0)
        if len(token) < MIN_LEN:
            continue
        # «дом 5 корп. 2» и «дом 5 корп»: короткое незнакомое слово рядом с числом — адресное сокращение
        # («корп», «стр»), а не осечка; правка дала бы «карп.» и «стя.»
        if re.match(r"[\s.]*\d", text[match.end():]) or re.search(r"\d[\s.]*$", text[: match.start()]):
            continue
        if _in_url(text, match.start(), match.end()):
            continue  # «марына@mail.ru», «https://марына.рф» — настоящие адреса, а не осечки
        fixed = correction(token)
        if fixed and fixed != token:
            out = out[: match.start()] + fixed + out[match.end():]
    return out
