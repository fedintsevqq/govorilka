"""Имена собеседников из самого разговора.

Люди сами называют себя и друг друга: «меня зовут Аня», «это Олег, на связи», «Ира, что скажешь?», «спасибо, Дима».
По таким фразам Говорилка подписывает голоса сама — с десятком участников не нужно вводить каждого вручную.

Осторожно, чтобы не выдумать: имя берётся только из списка настоящих имён (иначе «это плохо» дало бы «Плохо»),
представление себя считается сразу, обращение — только если повторилось или подтверждено ответом. Имена, которые
дал пользователь, не трогаем, одно имя — одному человеку.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable

from govorilka.transcript import Utterance

ANSWER_WITHIN_S = 8.0  # на обращение «Аня, …» отвечают быстро: следующий другой голос в этом окне — Аня
SELF_INTRO = 3  # «меня зовут Аня» — почти наверняка
ADDRESS = 1  # «Аня, …» — догадка, нужна вторая такая же
ENOUGH = 2

# Полные имена и самые частые короткие формы. Ключ — как пишут в речи (нижний регистр, «е» вместо «ё»), значение —
# как подписать. Короткую форму оставляем короткой: в созвоне человека так и зовут.
_RAW = """
александр саша алексей леша андрей анатолий антон аркадий арсений артем артур богдан борис вадим валентин валерий
василий вася виктор витя виталий влад владимир вова володя владислав всеволод вячеслав слава гена геннадий георгий
гоша глеб григорий гриша давид даниил данил даня денис дима дмитрий евгений женя егор захар иван ваня игорь илья
кирилл константин костя лев лева леонид максим макс марат марк матвей миша михаил никита николай коля олег павел
паша петр петя роман рома руслан семен сергей сережа серега станислав стас степан тимофей тимур федор федя филипп
эдуард юрий юра ярослав
александра алена алина алиса алла анастасия настя ангелина анна аня антонина арина валентина валя валерия лера
вера вероника вика виктория галина галя дарья даша диана ева евгения екатерина катя елена лена елизавета лиза жанна
зоя инна ирина ира карина кристина ксения ксюша лариса лида лидия любовь люба людмила люда маргарита рита марина
мария маша милана надежда надя наталья наталия наташа нина оксана ольга оля полина раиса регина светлана света
софия софья соня таисия тамара татьяна таня ульяна юлия юля яна
"""
_YO = {"алена": "Алёна", "петр": "Пётр", "федор": "Фёдор", "семен": "Семён", "артем": "Артём", "лева": "Лёва",
       "леша": "Лёша", "сережа": "Серёжа", "серега": "Серёга", "петя": "Петя"}  # как пишут правильно, с «ё»
NAMES = {word: _YO.get(word, word.capitalize()) for word in _RAW.split()}

_WORD = r"([А-Яа-яЁё]+)"
_GREETING_PREFIX = (
    r"(?:да|привет|приветствую(?:\s+всех|\s+вас)?|здравствуйте|здравствуй|добрый\s+день|доброе\s+утро|добрый\s+вечер|"
    r"всем\s+привет|всем\s+здравствуйте)[,!.…]?\s*"
)
_INTRO = [
    re.compile(rf"\bменя зовут {_WORD}", re.IGNORECASE),
    re.compile(rf"\bя\s*[—–-]\s*{_WORD}\b", re.IGNORECASE),  # «Я — Анна, менеджер»
    re.compile(rf"\bговорит\s+{_WORD}\b", re.IGNORECASE),  # «Говорит Анна»
    re.compile(rf"\b(?:мо[её] имя|имя мо[её])\s*[—–:-]?\s*{_WORD}\b", re.IGNORECASE),  # «Моё имя — Дмитрий»
    re.compile(rf"\b{_WORD}\s+зовут\b", re.IGNORECASE),  # «а Олегом зовут» — имя перед «зовут»
    re.compile(rf"^(?:{_GREETING_PREFIX})?это {_WORD}\b", re.IGNORECASE),
    re.compile(rf"^(?:{_GREETING_PREFIX})?это я[,—–-]?\s*{_WORD}\b", re.IGNORECASE),  # «Это я, Анна»
    re.compile(rf"^(?:{_GREETING_PREFIX})?{_WORD},\s+(?:менеджер|руководитель|директор|начальник|специалист|инженер|разработчик|аналитик|дизайнер|бухгалтер|юрист|продаж|поддержки|проекта|продукта|команды|отдела)\b", re.IGNORECASE),  # «Анна, менеджер по продажам» — представление с ролью
    re.compile(rf"\b{_WORD},? на связи\b", re.IGNORECASE),
    re.compile(rf"\bна связи,? {_WORD}\b", re.IGNORECASE),  # «На связи Дмитрий»
    re.compile(rf"\bс вами {_WORD}\b", re.IGNORECASE),
    re.compile(rf"\b{_WORD},? с вами\b", re.IGNORECASE),  # «Иван с вами»
    re.compile(rf"\b{_WORD},? на проводе\b", re.IGNORECASE),  # «Анна на проводе»
    re.compile(rf"\bбеспокоит {_WORD}\b", re.IGNORECASE),  # «Вас беспокоит Анна»
    re.compile(rf"^{_WORD} беспокоит\b", re.IGNORECASE),  # «Анна беспокоит»
    re.compile(rf"(?:^|[.!?…]\s+)(?:{_GREETING_PREFIX})?это {_WORD}\b", re.IGNORECASE),  # «Меня слышно? Это Анна»
    # «я Олег», «привет, я Олег», «добрый день, я Олег из команды»: знак в конце модель может не поставить
    re.compile(rf"^(?:{_GREETING_PREFIX})?я {_WORD}(?:[,.!…]|$|\s+(?=[а-яё]))", re.IGNORECASE),
]
_ADDRESS_START = re.compile(rf"^{_WORD}[,!?…]", re.IGNORECASE)  # «Аня, …», «Аня!», «Аня?» — ответит Аня
_GREETING = re.compile(  # «Привет, Дима» — тоже обращение: ответит Дима
    rf"^(?:всем\s+привет|всем\s+здравствуйте|привет|приветствую(?:\s+всех|\s+вас)?|здравствуй|здравствуйте|добрый\s+день|доброе\s+утро|добрый\s+вечер|доброго\s+времени|хай|салют)"
    rf",?\s+{_WORD}",
    re.IGNORECASE,
)
_THANKS = re.compile(rf"\b(?:спасибо|благодарю|понял|поняла|ок|хорошо),? {_WORD}[.!]?$", re.IGNORECASE)  # «спасибо, Дима» — Дима говорил


def known_name(word: str, exact: bool = False) -> str | None:
    """Настоящее имя по словарю. exact=True — только именительная форма («ольга», но не «олега»):
    словарю осечек нужно отличать кандидат именно-имя от чужой формы другого имени."""
    if not isinstance(word, str):  # не слово — не имя, а не AttributeError
        return None
    low = word.lower().replace("ё", "е")
    if low in NAMES:
        return NAMES[low]
    if exact:
        return None
    # Формы имён в косвенных падежах («Олегом», «Анну», «Игоря»): основа та же, окончание другое.
    # Кандидаты проверяем по словарю настоящих имён, поэтому обычные слова («домом») сюда не попадают.
    candidates: list[str] = []
    if low.endswith(("ом", "ем")):
        stem = low[:-2]
        candidates += [stem, stem + "ь", stem + "й"]  # Олегом → Олег, Игорем → Игорь, Дмитрием → Дмитрий
    if low.endswith("ой"):
        candidates.append(low[:-2] + "а")  # Анной → Анна
    if low.endswith(("а", "я", "у", "ю")):
        candidates += [low[:-1], low[:-1] + "а"]  # Олега/Олегу → Олег; Анну → Анна
        if low.endswith("я"):
            candidates.append(low[:-1] + "ь")  # Игоря → Игорь
        if low.endswith("ю"):
            candidates.append(low[:-1] + "я")  # Таню → Таня (винительный падеж уменьшительного имени)
    if low.endswith(("ы", "и", "е")):
        candidates.append(low[:-1] + "а")  # Анны/Анне → Анна
    for candidate in candidates:
        if candidate in NAMES:
            return NAMES[candidate]
    return None


def assign_participants(utterances: Iterable[Utterance], sources: set[str], taken: dict[str, str],
                        participants: Iterable[str]) -> dict[str, str]:
    """Имена участников из настроек — голосам по порядку появления реплик.

    Так реплики подписываются именами с самого начала, даже если никто не представлялся.
    Голоса, которым имя уже дали (из речи, пользователь, память голосов), не трогаем; нумерованные
    голоса берут имена по порядку, а одиночный «Собеседник» без разделения получает имя, только
    когда участник один — иначе непонятно, кто из них это.
    """
    taken = taken if isinstance(taken, dict) else {}
    sources = sources if isinstance(sources, (set, frozenset, list, tuple)) else set()
    used = set(taken.values())
    free: list[str] = []
    for raw in participants if isinstance(participants, (list, tuple, set, frozenset)) else ():
        if not isinstance(raw, str):
            continue  # участник не строкой (битый файл настроек): пропускаем, а не падаем на strip
        name = raw.strip()
        # одно имя — одному человеку: дубли в списке участников не должны подписать два голоса одинаково
        if name and name not in used and name not in free:
            free.append(name)
    if not free:
        return {}
    order: list[str] = []
    for u in utterances if isinstance(utterances, (list, tuple)) else ():
        if not isinstance(u, Utterance) or not isinstance(u.text, str) or not u.text or u.source not in sources:
            continue
        voice = u.voice_id or u.speaker
        if voice and voice not in taken and voice not in order:
            order.append(voice)
    if not order:
        return {}
    numbered = any(v.rsplit(" ", 1)[-1].isdigit() for v in order)
    if not numbered and len(free) > 1:
        return {}  # голоса не разделены, а участников несколько: не угадываем
    return {voice: free[i] for i, voice in enumerate(order) if i < len(free)}


def suggest_names(utterances: Iterable[Utterance], sources: set[str], taken: dict[str, str]) -> dict[str, str]:
    """Ярлык голоса -> имя, которое прозвучало в разговоре. taken — уже подписанные (их не трогаем, их имена не раздаём)."""
    sources = sources if isinstance(sources, (set, frozenset, list, tuple)) else set()
    taken = taken if isinstance(taken, dict) else {}
    items = ([u for u in utterances if isinstance(u, Utterance) and isinstance(u.text, str) and u.text]
             if isinstance(utterances, (list, tuple)) else [])
    votes: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for i, u in enumerate(items):
        voice = u.voice_id or u.speaker
        if u.source in sources:
            for pattern in _INTRO:
                match = pattern.search(u.text)
                name = known_name(match.group(1)) if match else None
                if name:
                    votes[voice][name] += SELF_INTRO
                    break
            thanks = _THANKS.search(u.text)
            name = known_name(thanks.group(1)) if thanks else None
            previous = _previous_other(items, i, sources)
            if name and previous is not None:
                votes[previous][name] += ADDRESS
        name = None
        for pattern in (_ADDRESS_START, _GREETING):  # «Аня, …» и «Привет, Аня» — оба обращения
            match = pattern.match(u.text)
            name = known_name(match.group(1)) if match else None
            if name:
                break
        answer = _next_other(items, i, sources) if name else None
        if name and answer is not None:
            votes[answer][name] += ADDRESS
    return _pick(votes, taken)


def _previous_other(items: list[Utterance], i: int, sources: set[str]) -> str | None:
    voice = items[i].voice_id or items[i].speaker
    for u in reversed(items[:i]):
        if items[i].start - u.end > ANSWER_WITHIN_S:
            return None
        if u.source not in sources:
            continue  # отметка или пауза между репликами — не голос, настоящего говорящего ищем дальше
        other = u.voice_id or u.speaker
        if other and other != voice:
            return other
    return None


def _next_other(items: list[Utterance], i: int, sources: set[str]) -> str | None:
    voice = items[i].voice_id or items[i].speaker
    for u in items[i + 1 :]:
        if u.start - items[i].end > ANSWER_WITHIN_S:
            return None
        if u.source not in sources:
            continue  # служебная пометка между обращением и ответом — не голос и не преграда
        other = u.voice_id or u.speaker
        if other != voice:
            return other
    return None


def _pick(votes: dict[str, dict[str, int]], taken: dict[str, str]) -> dict[str, str]:
    """Самые уверенные пары первыми; одно имя — одному голосу. Чужие имена и уже подписанных не трогаем."""
    used = set(taken.values())
    pairs = sorted(
        ((score, voice, name) for voice, names in votes.items() for name, score in names.items()
         if score >= ENOUGH and voice),
        key=lambda p: (-p[0], p[1], p[2]),
    )
    result: dict[str, str] = {}
    for _score, voice, name in pairs:
        if voice in taken or voice in result or name in used:
            continue
        result[voice] = name
        used.add(name)
    return result
