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

# \x00 — спрятанная точка сокращения (см. _hide_abbrev): буква рядом с ней — часть сокращения («н. э.»),
# а не запинка «э»; иначе из «до н. э.» оставалось «до н. .»
_NOISE_RE = re.compile(
    rf"(?<![\w\x00-])(?<!\x00\s)(?:{'|'.join(map(re.escape, _NOISE))})(?![\w\x00-])", re.IGNORECASE
)
_FILLER_PATTERNS = [
    re.escape(phrase) + (r"(?!\s+то\s+ни\s+(?:было|стало))" if phrase == "как бы" else "")
    # «как бы то ни было» — цельный оборот, а не запинка «как бы»: его не убираем
    for phrase in sorted(_FILLERS, key=len, reverse=True)
]
_FILLERS_RE = re.compile(
    rf"(?<![\w\x00-])(?<!\x00\s)(?:{'|'.join(_FILLER_PATTERNS)})(?![\w\x00-])", re.IGNORECASE
)

_ONES = {
    "один": 1, "одна": 1, "одно": 1, "два": 2, "две": 2, "три": 3, "четыре": 4, "пять": 5,
    "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10, "одиннадцать": 11,
    "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15, "шестнадцать": 16,
    "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19, "ноль": 0, "нуля": 0,
}
_TENS = {"двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50, "шестьдесят": 60,
         "семьдесят": 70, "восемьдесят": 80, "девяносто": 90}
_HUNDREDS = {"сто": 100, "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500,
             "шестьсот": 600, "семьсот": 700, "восемьсот": 800, "девятьсот": 900}
_SCALES = {"тысяча": 1000, "тысячи": 1000, "тысяч": 1000,
           "миллион": 10**6, "миллиона": 10**6, "миллионов": 10**6,
           "миллиард": 10**9, "миллиарда": 10**9, "миллиардов": 10**9}
# Косвенные падежи тех же числительных: речь сплошь в них («от двух до пяти», «к двум часам»),
# а раньше распознавались только именительный/винительный
_OBLIQUE = {
    "двух": 2, "двум": 2, "двумя": 2,
    "трех": 3, "трем": 3, "тремя": 3,
    "четырех": 4, "четырем": 4, "четырьмя": 4,
    "пяти": 5, "пятью": 5,
    "шести": 6, "шестью": 6,
    "семи": 7, "семью": 7,
    "восьми": 8, "восемью": 8, "восьмью": 8,
    "девяти": 9, "девятью": 9,
    "десяти": 10, "десятью": 10,
    "одиннадцати": 11, "двенадцати": 12, "тринадцати": 13, "четырнадцати": 14, "пятнадцати": 15,
    "шестнадцати": 16, "семнадцати": 17, "восемнадцати": 18, "девятнадцати": 19,
    "двадцати": 20, "тридцати": 30, "сорока": 40, "пятидесяти": 50, "шестидесяти": 60,
    "семидесяти": 70, "восьмидесяти": 80, "девяноста": 90,
    "ста": 100, "двухсот": 200, "двумстам": 200, "двумястами": 200,
    "трехсот": 300, "тремстам": 300, "тремястами": 300,
    "четырехсот": 400, "четыремстам": 400, "четырьмястами": 400,
    "пятисот": 500, "пятистам": 500, "пятьюстами": 500,
    "шестисот": 600, "шестистам": 600, "шестьюстами": 600,
    "семисот": 700, "семистам": 700, "семьюстами": 700,
    "восьмисот": 800, "восьмистам": 800, "восемьюстами": 800,
    "девятисот": 900, "девятистам": 900, "девятьюстами": 900,
    "тысячей": 1000, "тысячами": 1000,
    "миллионом": 10**6, "миллионами": 10**6, "миллиардом": 10**9, "миллиардами": 10**9,
}
_NUMBER_WORDS = {**_ONES, **_TENS, **_HUNDREDS, **_SCALES, **_OBLIQUE}
# «один» бывает не числом, а местоимением («один на один», «я один дома»): рядом с этими словами цифру не ставим
_NOT_A_COUNT = {"на", "дома", "был", "была", "было", "были", "есть", "сам", "сама", "само", "сами",
                "же", "бы", "и", "или", "не", "нет", "вот", "здесь", "там", "из", "без", "при"}
_HALF_WORDS = {"полтора": 1.5, "полторы": 1.5, "полутора": 1.5, "полтораста": 150, "полутораста": 150}
# «два с половиной миллиона»: дробная часть числа словами после «с» (прилипает к предыдущему числу)
_FRACTIONS = {"половиной": 0.5, "четвертью": 0.25, "третью": 1 / 3}
# «две целых пять десятых» — смешанная дробь: целая часть, потом числитель и знаменатель
_WHOLE_PARTS = {"целых", "целая", "целую", "целое"}
_DENOMINATORS = {"десятых": 10, "десятые": 10, "десятая": 10,
                 "сотых": 100, "сотые": 100, "сотая": 100,
                 "тысячных": 1000, "тысячные": 1000, "тысячная": 1000}

# Порядковые числительные — признаки дат и лет («двадцать шестой год» не трогаем).
_ORD_STEMS = {
    "перв": 1, "втор": 2, "трет": 3, "четвёрт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8,
    "девят": 9, "десят": 10, "одиннадцат": 11, "двенадцат": 12, "тринадцат": 13, "четырнадцат": 14,
    "пятнадцат": 15, "шестнадцат": 16, "семнадцат": 17, "восемнадцат": 18, "девятнадцат": 19,
}
_ORD_TENS = {"двадцат": 20, "тридцат": 30}
# «ё» в стемах («четвёрт») сравнивается с текстом, где «ё» уже заменена на «е»: иначе «четвёртый» не опознаётся
_ORD_RE = re.compile(rf"^(?:{'|'.join(sorted((s.replace('ё', 'е') for s in [*_ORD_STEMS, *_ORD_TENS]), key=len, reverse=True))})\w*$")

_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря")
_DATE_RE = re.compile(rf"(?<![\w-])(\w+(?:\s+\w+)?)\s+({'|'.join(_MONTHS)})(?![\w-])", re.IGNORECASE)


def _day_value(word: str, word2: str | None = None) -> int | None:
    """Число дня из порядкового слова: «третье», «двадцать шестого» — 3, 26. Не дата — None."""

    def unit(token: str) -> int | None:
        low = token.lower().replace("ё", "е")
        if low.startswith("трет"):  # третье, третьего
            return 3
        for raw_stem, value in {**_ORD_TENS, **_ORD_STEMS}.items():
            stem = raw_stem.replace("ё", "е")  # «четвёртое» → «четвертое» сопоставляется со стемом «четвёрт»
            if low.startswith(stem) and len(low) - len(stem) <= 4:
                return value
        return None

    if word2 is None:
        value = unit(word)
        return value if value and value <= 31 else None
    first, second = unit(word), unit(word2)
    if first in (20, 30) and second and second <= 9:
        value = first + second
        return value if value <= 31 else None  # «тридцать второе марта» — не бывает
    return None


def dates(text: str) -> str:
    """«двадцать третье марта» → «23 марта». Уже написанные даты не трогает."""
    if not isinstance(text, str):  # не текст (пустая реплика) — пустая строка, а не TypeError из re
        return ""

    def fix(match: re.Match[str]) -> str:
        head, month = match.group(1), match.group(2)
        parts = head.split()
        if len(parts) == 1:
            day, prefix = _day_value(parts[0]), ""
        else:
            day = _day_value(parts[-2], parts[-1])  # «двадцать третье» — оба слова это день
            if day is not None:
                prefix = ""
            elif _day_value(parts[-2]) is not None and _day_value(parts[-1]) is not None:
                return match.group(0)  # «тридцать второе марта» — такого дня не бывает, слова не трогаем
            else:
                day, prefix = _day_value(parts[-1]), " ".join(parts[:-1]) + " "
        if day is None:
            return match.group(0)
        return f"{prefix}{day} {month}"

    return _DATE_RE.sub(fix, text)


def _mixed_fraction(tokens: list[re.Match[str]], text: str, start: int) -> tuple[int, float] | None:
    """«пять десятых» после «целых»: (конец+1, доля). Не дробь — None, и число остаётся как было."""
    total, end = 0.0, start
    if text[tokens[start - 1].end(): tokens[start].start()].strip():
        return None  # «целых, пять» — это не дробь
    while end < len(tokens):
        word = tokens[end].group(0).lower().replace("ё", "е")
        value = _NUMBER_WORDS.get(word)
        if value is None or value >= 1000:
            break
        if end > start and text[tokens[end - 1].end(): tokens[end].start()].strip():
            break
        total += value
        end += 1
    if end == start or end >= len(tokens):
        return None
    if text[tokens[end - 1].end(): tokens[end].start()].strip():
        return None
    denom = _DENOMINATORS.get(tokens[end].group(0).lower().replace("ё", "е"))
    if denom is None:
        return None
    return end + 1, total / denom


def _fits_after(current: float, value: float) -> bool:
    """Можно ли приписать value к уже набранному current по правилам русских числительных.

    Складываются только «сотни + десятки/единицы» и «десятки + единицы»: «сто двадцать три», «двадцать пять».
    «Пятнадцать тридцать», «сорок тридцать» — это два разных числа (например, названное время).
    """
    if value >= 100:  # «сто двести» числом не бывает
        return False
    if current % 100 == 0:  # сотни принимают и десятки, и единицы: «сто двадцать», «сто пять»
        return True
    return value < 10 and current % 10 == 0  # «двадцать три», но не «пятнадцать тридцать»


def numbers(text: str) -> str:
    """«пять процентов» → «5%», «сто двадцать три» → «123». Годы («двадцать шестой») остаются словами."""
    if not isinstance(text, str):  # не текст (пустая реплика) — пустая строка, а не TypeError из re
        return ""
    tokens = list(re.finditer(r"[а-яёa-z]+", text, re.IGNORECASE))
    runs: list[tuple[int, int, float]] = []  # (начало, конец, значение)
    index = 0
    while index < len(tokens):
        low = tokens[index].group(0).lower().replace("ё", "е")
        if low not in _NUMBER_WORDS and low not in _HALF_WORDS:
            index += 1
            continue
        end, total, current, saw_scale, saw_zero = index, 0.0, 0.0, False, False  # дробные части («полтора») делают значение нецелым
        while end < len(tokens):
            word = tokens[end].group(0).lower().replace("ё", "е")
            value = _NUMBER_WORDS.get(word, _HALF_WORDS.get(word))
            if end > index and text[tokens[end - 1].end(): tokens[end].start()].strip():
                break  # «двадцать, три» — два числа, а не одно
            if word == "с" and end > index and end + 1 < len(tokens) and not text[tokens[end].end(): tokens[end + 1].start()].strip():
                # «два с половиной», «три с четвертью миллиона»: дробная часть прилипает к числу
                tail = tokens[end + 1].group(0).lower().replace("ё", "е")
                if tail in _FRACTIONS:
                    current += _FRACTIONS[tail]
                    end += 2
                    continue
                if tail == "двумя" and end + 2 < len(tokens) and tokens[end + 2].group(0).lower().replace("ё", "е") == "третями" \
                        and not text[tokens[end + 1].end(): tokens[end + 2].start()].strip():
                    current += 2 / 3
                    end += 3
                    continue
            if value is None or (value == 1.5 and end > index):
                break
            if value >= 1000:
                # «миллион миллионов» — масштабы перемножаются (10^12), а не складываются
                total = total * value if saw_scale and not current else total + max(current, 1) * value
                current = 0
                saw_scale = True
            elif value == 0 and (current or saw_zero):
                break  # ноль после числа — новое число: «десять ноль» — это «10 0», а не «10»
            elif current == 0 and saw_zero:
                break  # цифра после ведущего нуля — новое число: «ноль пять» — код 05, а не число 5
            elif current and not _fits_after(current, value):
                break  # «пятнадцать тридцать» — названное время, а не число 45
            else:
                saw_zero = saw_zero or value == 0
                current += value
            end += 1
        next_word = tokens[end].group(0).lower().replace("ё", "е") if end < len(tokens) else ""
        # порядковые — только если слово не количественное: «пять тридцать» — два числа, а «шестой» — год
        if next_word and next_word not in _NUMBER_WORDS and next_word not in _DENOMINATORS \
                and _ORD_RE.match(next_word):  # «двадцать шестой год» — это год, не число; «пять десятых» — дробь
            index = end
            continue
        value = total + current
        prev_word = tokens[index - 1].group(0).lower().replace("ё", "е") if index else ""
        if value == 1 and low in {"один", "одна", "одно", "одни"} and (
            prev_word in {"ни", "не"}  # «ни один человек», «не один день» — местоимение, а не счёт
            or not next_word or next_word in _NOT_A_COUNT
        ):
            index = end  # «один на один», «я один дома» — это местоимение, а не счёт
            continue
        start_token = tokens[index].start()
        if next_word in _WHOLE_PARTS and end + 1 < len(tokens):
            mixed = _mixed_fraction(tokens, text, end + 1)
            if mixed is not None:
                tail_end, fraction = mixed
                value, end = value + fraction, tail_end
        elif next_word in _DENOMINATORS and not saw_scale and float(value).is_integer() and 0 < value < 1000 \
                and not text[tokens[end - 1].end(): tokens[end].start()].strip():
            value = value / _DENOMINATORS[next_word]  # «пять десятых» без «целых» — всё ещё дробь
            end += 1
        runs.append((start_token, tokens[end - 1].end(), value))
        index = end
    result = text
    for start, end, value in reversed(runs):
        if float(value).is_integer():
            digit = str(int(value))
        else:
            digit = f"{value:.3f}".rstrip("0").rstrip(".").replace(".", ",")
        result = result[:start] + digit + result[end:]
    return re.sub(r"(\d+)\s+(?:процент[ао]в?|%)", r"\1%", result)


_ABBREV = re.compile(r"(?:[а-яёa-zА-ЯЁA-Z]\.){2,3}")  # «т.е.», «т.д.», «т.п.»: буквы подряд — сокращение
# одноточечные сокращения («см.», «рис.»): точка — тоже не конец предложения; только перед строчным словом,
# чтобы настоящий конец предложения («… см. Приложение») остался концом
_ABBREV_WORD = re.compile(
    r"(?<![а-яёa-zА-ЯЁA-Z])(?:см|ср|табл|рис|просп|бул|наб|корп|стр|комн|эт|тел|факс|ред|изд|обл|гг|ул|пр|гр|мин|макс|чел|тыс"
    r"|сокр|пер|пл|кв|коп|руб|оф)\.(?=\s+(?-i:[а-яё]))"
)
# однобуквенные сокращения распознаём только после цифры или другого сокращения («1999 г.», «5 т.», «кв. м»):
# так «г.» — год, а не инициал в «а. г. пушкин», где после точки нужна заглавная
_ABBREV_AFTER_NUMBER = re.compile(r"(?<=[\d\x00])\s*(?:г|ч|т|м|с|д|п|ш)\.")
# парные сокращения из однобуквенных («т. д.», «т. е.», «н. э.»): точки в них — не концы предложений.
# Инициалы («а. с. пушкин») устроены наоборот: после их точек нужна заглавная — их не трогаем
_ABBREV_PAIR = re.compile(
    r"(?<![а-яёa-zА-ЯЁA-Z])(?:т\.\s*[декпчн]|н\.\s*э|у\.\s*е|р\.\s*х|г\.\s*э)\.?", re.IGNORECASE
)


def _hide_abbrev(text: str) -> str:
    """Точки буквенных сокращений прячем: они не конец предложения и не требуют пробела после себя."""
    text = _ABBREV.sub(lambda m: m.group(0).replace(".", "\x00"), text)
    text = _ABBREV_PAIR.sub(lambda m: m.group(0).replace(".", "\x00"), text)
    # сначала словесные сокращения («кв.»), потом однобуквенные: те распознаются и после уже спрятанных точек — «кв. м»
    text = _ABBREV_WORD.sub(lambda m: m.group(0).replace(".", "\x00"), text)
    return _ABBREV_AFTER_NUMBER.sub(lambda m: m.group(0).replace(".", "\x00"), text)


def _show_abbrev(text: str) -> str:
    return text.replace("\x00", ".")


def remove_fillers(text: str) -> str:
    """Убирает звуки-запинки и слова-паразиты. Лишние пробелы и запятые за ними тоже."""
    if not isinstance(text, str):
        return ""  # как у clean(): не текст — пустая строка, а не TypeError из re
    text = _hide_abbrev(text)  # «т.е.» не разрезается на «т. е.»
    text = _NOISE_RE.sub(" ", text)
    text = _FILLERS_RE.sub(" ", text)
    text = re.sub(r"\s+([,.!?;:])", r"\1", text)  # «слово ,» → «слово,»
    text = re.sub(r",{2,}", ",", text)  # «запустим,,» → «запустим,» — от удалённого «, короче,»
    text = re.sub(r",\s*([.!?])", r"\1", text)  # «конец,» → «конец.»
    text = re.sub(r"([,.!?;:])(?=[а-яёa-zА-ЯЁA-Z])", r"\1 ", text)  # «да.нет» → «да. нет»
    text = re.sub(r"^[,.!?;\s]+", "", text)  # «хм. интересно» → «интересно»
    text = re.sub(r"[,\s]+$", "", text)
    text = re.sub(r"\s{2,}", " ", text)
    return _show_abbrev(text.strip())


def caps(text: str) -> str:
    """Предложения начинаются с заглавной — и первое, и каждое после точки, восклицательного или вопросительного знака.
    Точки буквенных сокращений («т.е.») концом предложения не считаются."""
    if not isinstance(text, str):
        return ""
    text = _hide_abbrev(text)
    # начало реплики — ещё и после открывающей кавычки и в начале с тире диалога
    text = re.sub(r"(^|[.!?…]\s+|«\s*|^—\s+)([а-яёa-z])", lambda m: m.group(1) + m.group(2).upper(), text)
    return _show_abbrev(text)


def clean(text: str) -> str:
    """Вся чистка по порядку: запинки и паразиты, даты, цифры, заглавные."""
    if not isinstance(text, str):  # не текст (пустая реплика) — пустая строка, а не TypeError из re
        return ""
    return caps(numbers(dates(remove_fillers(text))))


def tidy(text: str, names: Iterable[str] = (), terms: Iterable[str] = ()) -> str:
    """Текст сразу в читаемом виде: все слои чистки по порядку.

    Запинки и цифры, имена (по известным), термины из словаря написаний, термины проекта
    фонетически (этап 3), осечки распознавания по словарю русского языка. Один и тот же
    порядок — в транскрипте, диктовке и черновиках.
    """
    from govorilka import glossary, lexicon, project_glossary, words  # отложенные импорты: словари грузятся по требованию

    text = clean(text)
    text = lexicon.correct(text, names)
    text = glossary.correct(text)
    text = words.correct(text)
    # этап 3: термины проекта — последним слоем: человек перечислил их явно, словарь слов их не правит
    return project_glossary.correct(text, terms)
