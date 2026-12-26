"""Проектный глоссарий: термины заказчика, которые распознавание слышит по-своему (этап 3).

Человек сам перечисляет термины проекта («Р7-Офис», «TestIT», «YouTrack», «GigaAM»,
«Кубернетес») — в настройках или быстрым полем перед звонком. Дальше два применения:

1. Фонетическая автокоррекция ASR: «горилка» становится «Говорилкой», «ютрек» —
   «YouTrack». Сравнение — по фонетическому ключу: латиницу транслитерируем в русское
   звучание («youtrack» → «ютрак» ≈ «ютрек»), регистр и «ё» не мешают. Пороги строгие
   (короткие слова — только точное совпадение ключа), правка — только целым словом,
   одним проходом без повторного сканирования замен, внутри адресов и почт не трогаем.
2. Подсказка итоговой модели (см. summary.template_system): «термины проекта пиши так».

Пустой список терминов — нулевая стоимость: correct() возвращает текст как есть,
поэтому выключенная функция не меняет поведение и не тратит время горячего потока.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

MAX_TERMS = 200
_TOKEN = re.compile(r"[0-9A-Za-zА-Яа-яЁё]+(?:[-./+][0-9A-Za-zА-Яа-яЁё]+)*\+*")
_SEPARATORS = re.compile(r"[,;\n]+")

# Фонетическая транслитерация латиницы в русское звучание: сначала диграфы/триграф.
_TRIGRAPHS = {"you": "ю"}
_DIGRAPHS = {
    "ya": "я", "yu": "ю", "yo": "е", "ye": "е", "je": "е", "ju": "ю",
    "ou": "у", "oo": "у", "ue": "у", "ph": "ф", "ch": "ч", "sh": "ш",
    "zh": "ж", "kh": "х", "th": "т", "ck": "к", "qu": "кв", "ts": "ц", "xx": "кс",
}
_SINGLES = {
    "a": "а", "b": "б", "c": "к", "d": "д", "e": "е", "f": "ф", "g": "г", "h": "х",
    "i": "и", "j": "й", "k": "к", "l": "л", "m": "м", "n": "н", "o": "о", "p": "п",
    "q": "к", "r": "р", "s": "с", "t": "т", "u": "у", "v": "в", "w": "в", "x": "кс",
    "y": "й", "z": "з",
}
_VOWELS = "аеёиоуюя"


def parse_terms(raw: object) -> list[str]:
    """Строка терминов из настроек — в список: разделители запятая, точка с запятой, перевод строки.

    Дубли и пустые куски убираются (совпадение без регистра), длинное обрезается:
    мусор в настройке не должен превращаться в сотни «терминов».
    """
    if not isinstance(raw, str):
        return []
    terms: list[str] = []
    seen: set[str] = set()
    for chunk in _SEPARATORS.split(raw):
        term = " ".join(chunk.split()).strip()[:60]
        folded = term.casefold()
        if not term or folded in seen:
            continue
        seen.add(folded)
        terms.append(term)
        if len(terms) >= MAX_TERMS:
            break
    return terms


def _key(word: str) -> str:
    """Фонетический ключ слова: латиница звучит по-русски, ё/э — как е, начальный й перед гласной долой."""
    lowered = word.lower().replace("ё", "е")
    out: list[str] = []
    index = 0
    while index < len(lowered):
        tri = lowered[index:index + 3]
        if tri in _TRIGRAPHS:
            out.append(_TRIGRAPHS[tri])
            index += 3
            continue
        di = lowered[index:index + 2]
        if di in _DIGRAPHS:
            out.append(_DIGRAPHS[di])
            index += 2
            continue
        char = lowered[index]
        out.append(_SINGLES.get(char, char))
        index += 1
    key = re.sub(r"[^0-9a-zа-я]", "", "".join(out))
    if len(key) > 1 and key[0] == "й" and key[1] in _VOWELS:
        key = key[1:]  # «йутрак» и «ютрек» начинаются с одного звука
    return key


def _distance(left: str, right: str) -> int:
    """Расстояние Левенштейна для коротких ключей (полный DP здесь дёшев)."""
    if left == right:
        return 0
    if not left or not right:
        return max(len(left), len(right))
    previous = list(range(len(right) + 1))
    for i, lchar in enumerate(left, 1):
        current = [i]
        for j, rchar in enumerate(right, 1):
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (lchar != rchar),
            ))
        previous = current
    return previous[-1]


def _threshold(key_length: int) -> int:
    """Допустимое расстояние по длине ключа: короткие слова не коверкаем никогда."""
    if key_length < 5:
        return 0
    if key_length < 7:
        return 1
    return 2


def _best_match(token_key: str, entries: list[tuple[str, str]], *, strict: bool = False) -> str | None:
    """Ближайший термин по фонетическому ключу; None — ничего достаточно близкого.

    strict — токен со спецсимволами («CI/CD», «Node.js»): только точное совпадение ключа,
    иначе домен или путь могли бы «исправиться» в чужой термин по сходству.
    """
    if not token_key:
        return None
    allowed = 0 if strict else _threshold(len(token_key))
    best: str | None = None
    best_distance = allowed + 1
    for term_key, term in entries:
        if not term_key or term_key[0] != token_key[0]:
            continue  # разное начало звука — чужое слово, а не этот термин
        if abs(len(term_key) - len(token_key)) > allowed:
            continue
        distance = _distance(token_key, term_key)
        if distance < best_distance:
            best, best_distance = term, distance
            if distance == 0:
                break
    return best


def _restore_case(token: str, term: str) -> str:
    """Регистр термина под токен: «Горилка» с заглавной — «Говорилка» с заглавной."""
    if token.isupper() and len(token) > 2:
        return term.upper()
    if token[:1].isupper() and term[:1].islower():
        return term[:1].upper() + term[1:]
    return term


def correct(text: str, terms: Iterable[str] | str | None) -> str:
    """Заменить токены текста ближайшими терминами проекта по фонетическому ключу.

    Один проход по токенам исходного текста: замена не сканируется повторно (нет рекурсии
    и каскадов), внутри слова правка не жирует (только целые токены), адреса/почты пропускаются.
    Многословные термины («Р7 Офис») ищутся по последовательности токенов через пробелы.
    """
    if not isinstance(text, str):
        return text  # мусор на входе — как есть, не падаем
    term_list = parse_terms(terms) if isinstance(terms, str) else [
        term.strip() for term in (terms or ()) if isinstance(term, str) and term.strip()
    ]
    if not term_list or not text:
        return text
    entries = [(_key(term), term) for term in term_list]
    entries = [(key, term) for key, term in entries if key]
    if not entries:
        return text

    exact_terms = {term for _key_text, term in entries}
    # многословные термины («Р7 Офис»): распознавание диктует их двумя токенами через пробел —
    # одиночный проход их никогда не видит, поэтому фразовый поиск идёт по последовательности токенов
    phrases: dict[int, list[tuple[str, str]]] = {}
    for key, term in entries:
        count = len(term.split())
        if count > 1:
            phrases.setdefault(count, []).append((key, term))
    max_words = max(phrases, default=0)

    def guarded(match: re.Match[str]) -> bool:
        # внутри адреса или почты («govorilka.ru», «ютрек@mail.com») — не наш текст
        return ((match.start() > 0 and text[match.start() - 1] in "/@._")
                or (match.end() < len(text) and text[match.end()] in "/@._"))

    def single(match: re.Match[str]) -> str:
        token = match.group()
        if guarded(match):
            return token
        if token in exact_terms:
            return token  # уже правильно написано — не трогаем
        has_separators = any(char in token for char in "/.+")
        # термин со спецсимволами («C++») матчится только с токеном со спецсимволами:
        # иначе предлог «к» превратился бы в «C++» по совпадению однобуквенного ключа
        usable = entries if has_separators else [
            entry for entry in entries if not any(char in entry[1] for char in "/.+")
        ]
        term = _best_match(_key(token), usable, strict=has_separators)
        return _restore_case(token, term) if term is not None else token

    def phrase_at(tokens: list[re.Match[str]], position: int) -> tuple[int, str] | None:
        """Многословный термин с позиции position: все зазоры — только пробелы, ключ — точный."""
        first = tokens[position]
        if guarded(first) or first.group() in exact_terms:
            return None
        for count in range(min(max_words, len(tokens) - position), 1, -1):
            group = tokens[position:position + count]
            if guarded(group[-1]):
                continue
            gaps = [text[group[i].end():group[i + 1].start()] for i in range(count - 1)]
            if any(not gap or gap.strip() for gap in gaps):
                continue  # пунктуация между словами («р7, офис») — не фраза
            concat = "".join(_key(match.group()) for match in group)
            for key, term in phrases.get(count, ()):
                if key == concat:
                    return count, term
        return None

    tokens = list(_TOKEN.finditer(text))
    if not tokens:
        return text
    out: list[str] = []
    cursor = 0
    position = 0
    while position < len(tokens):
        token = tokens[position]
        out.append(text[cursor:token.start()])
        matched = phrase_at(tokens, position) if max_words >= 2 else None
        if matched is not None:
            count, term = matched
            out.append(_restore_case(token.group(), term))
            cursor = tokens[position + count - 1].end()
            position += count
        else:
            out.append(single(token))
            cursor = token.end()
            position += 1
    out.append(text[cursor:])
    return "".join(out)
