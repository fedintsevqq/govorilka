"""Чистка текста реплик: междометия, цифры и даты, заглавные буквы.

Распознавание пишет речь как есть: «э-э, ну мы запустим в двадцать третье марта, там пять процентов».
Заметкам и саммари мешают и «э-э», и слова вместо цифр, и строчные буквы в начале предложений. Здесь
текст приводится к виду, в котором его приятно читать: слова-паразиты убираются, числа и даты пишутся
цифрами, предложения начинаются с заглавной. Смысл фраз при этом не меняется.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# Звуки-запинки: не слова, убрать безопасно всегда.
_NOISE = ("э", "ээ", "э-э", "э-э-э", "эээ", "ээээ", "м", "мм", "м-м", "м-м-м", "ммм", "хм", "хмм", "мхм", "умм", "эмм")

# Слова-паразиты: их убираем, но только эти — «значит», «вот» и «вообще» часто несут смысл.
_FILLERS = (
    "вот это самое", "в общем-то", "в общем", "так сказать", "по сути", "в принципе",
    "как бы", "короче", "типа", "собственно", "понимаешь", "знаешь", "блин", "прям", "ну",
)

_NOISE_RE = re.compile(rf"(?<![\w-])(?:{'|'.join(map(re.escape, _NOISE))})(?![\w-])", re.IGNORECASE)
_FILLERS_RE = re.compile(
    rf"(?<![\w-])(?:{'|'.join(map(re.escape, sorted(_FILLERS, key=len, reverse=True)))})(?![\w-])",
    re.IGNORECASE,
)

_ONES = {
    "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
}
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
         "семьдесят": 70, "восемьдесят": 80, "девяносто": 90}
_HUNDREDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
             "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
_SCALES = {"тысяча": 1000, "тысячи": 1000, "тысяч": 1000,
           "миллион": 10**6, "миллиона": 10**6, "миллионов": 10**6}
_NUMBER_WORDS = {**_ONES, **_TENS, **_HUNDREDS, **_SCALES}

# Порядковые числительные — признаки дат и лет («двадцать шестой год» не трогаем).
_ORD_STEMS = {
    "перв": 1, "втор": 2, "трет": 3, "четвёрт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8,
    "девят": 9, "десят": 10, "одиннадцат": 11, "двенадцат": 12, "тринадцат": 13, "четырнадцат": 14,
    "пятнадцат": 15, "шестнадцат": 16, "семнадцат": 17, "восемнадцат": 18, "девятнадцат": 19,
}
_ORD_TENS = {"двадцат": 20, "тридцат": 30}
_ORD_RE = re.compile(rf"^(?:{'|'.join(sorted([*_ORD_STEMS, *_ORD_TENS], key=len, reverse=True))})\w*$")

_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря")
_DATE_RE = re.compile(rf"(?<![\w-])(\w+(?:\s+\w+)?)\s+({'|'.join(_MONTHS)})(?![\w-])", re.IGNORECASE)


def _day_value(word: str, word2: str | None = None) -> int | None:
    """Число дня из порядкового слова: «третье», «двадцать шестого» — 3, 26. Не дата — None."""

    def unit(token: str) -> int | None:
        low = token.lower().replace("ё", "е")
        if low.startswith("трет"):  # третье, третьего
            return 3
        for stem, value in {**_ORD_TENS, **_ORD_STEMS}.items():
            if low.startswith(stem) and len(low) - len(stem) <= 4:
                return value
        return None

    if word2 is None:
        value = unit(word)
        return value if value and value <= 31 else None
    first, second = unit(word), unit(word2)
    if first in (20, 30) and second and second <= 9:
        return first + second
    return None


def dates(text: str) -> str:
    """«двадцать третье марта» → «23 марта». Уже написанные даты не трогает."""

    def fix(match: re.Match[str]) -> str:
        head, month = match.group(1), match.group(2)
        parts = head.split()
        if len(parts) == 1:
            day, prefix = _day_value(parts[0]), ""
        else:
            day = _day_value(parts[-2], parts[-1])  # «двадцать третье» — оба слова это день
            if day is not None:
                prefix = ""
            else:
                day, prefix = _day_value(parts[-1]), " ".join(parts[:-1]) + " "
        if day is None:
            return match.group(0)
        return f"{prefix}{day} {month}"

    return _DATE_RE.sub(fix, text)


def numbers(text: str) -> str:
    """«пять процентов» → «5%», «сто двадцать три» → «123». Годы («двадцать шестой») остаются словами."""
    tokens = list(re.finditer(r"[а-яёa-z]+", text, re.IGNORECASE))
    runs: list[tuple[int, int, int]] = []  # (начало, конец, значение)
    index = 0
    while index < len(tokens):
        low = tokens[index].group(0).lower().replace("ё", "е")
        if low not in _NUMBER_WORDS:
            index += 1
            continue
        end, total, current = index, 0, 0
        while end < len(tokens):
            word = tokens[end].group(0).lower().replace("ё", "е")
            value = _NUMBER_WORDS.get(word)
            if value is None:
                break
            if end > index and text[tokens[end - 1].end(): tokens[end].start()].strip():
                break  # «двадцать, три» — два числа, а не одно
            if value >= 1000:
                total += max(current, 1) * value
                current = 0
            else:
                current += value
            end += 1
        next_word = tokens[end].group(0).lower().replace("ё", "е") if end < len(tokens) else ""
        if next_word and _ORD_RE.match(next_word):  # «двадцать шестой год» — это год, не число
            index = end
            continue
        runs.append((tokens[index].start(), tokens[end - 1].end(), total + current))
        index = end
    result = text
    for start, end, value in reversed(runs):
        result = result[:start] + str(value) + result[end:]
    return re.sub(r"(\d+)\s+(?:процент[ао]в?|%)", r"\1%", result)


def remove_fillers(text: str) -> str:
    """Убирает звуки-запинки и слова-паразиты. Лишние пробелы и запятые за ними тоже."""
    text = _NOISE_RE.sub(" ", text)
    text = _FILLERS_RE.sub(" ", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)  # «слово ,» → «слово,»
    text = re.sub(r",{2,}", ",", text)  # «запустим,,» → «запустим,» — от удалённого «, короче,»
    text = re.sub(r",\s*([.!?])", r"\1", text)  # «конец,» → «конец.»
    text = re.sub(r"([,.!?;:])(?=[а-яёa-zА-ЯЁA-Z])", r"\1 ", text)  # «да.нет» → «да. нет»
    text = re.sub(r"^[,.!?;\s]+", "", text)  # «хм. интересно» → «интересно»
    text = re.sub(r"[,\s]+$", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    return text.strip()


def caps(text: str) -> str:
    """Предложения начинаются с заглавной — и первое, и каждое после точки, восклицательного или вопросительного знака."""
    return re.sub(r"(^|[.!?…]\s+)([а-яёa-z])", lambda m: m.group(1) + m.group(2).upper(), text)


def clean(text: str) -> str:
    """Вся чистка по порядку: запинки и паразиты, даты, цифры, заглавные."""
    return caps(numbers(dates(remove_fillers(text))))


def tidy(text: str, names: Iterable[str] = ()) -> str:
    """Текст сразу в читаемом виде: все слои чистки по порядку.

    Запинки и цифры, имена (по известным), термины из словаря написаний, осечки распознавания
    по словарю русского языка. Один и тот же порядок — в транскрипте, диктовке и черновиках.
    """
    from govorilka import glossary, lexicon, words  # отложенные импорты: словари грузятся по требованию

    text = clean(text)
    text = lexicon.correct(text, names)
    text = glossary.correct(text)
    return words.correct(text)
