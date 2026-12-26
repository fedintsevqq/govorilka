"""Бриф перед созвоном (волна 2, Q4): что было договорено с этими людьми и что осталось открытым.

Перед встречей из календаря Говорилка смотрит сохранённые разговоры: ищет реплики участников
(имена — из названия/заметок встречи и известных карточек) и темы встречи, отдаёт выдержки
модели. Ответ — договорённости и открытые задачи со ссылками [дата · минута] на реплики.
Без выдержек модель не вызывается: бриф «из головы» опаснее, чем честное «не нашлось».
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime

from govorilka import search
from govorilka.memory import _excerpt
from govorilka.summary import clean_answer

log = logging.getLogger(__name__)

SYSTEM = (
    "Ты готовишь короткий бриф перед встречей по-русски. Отвечай только по выдержкам из прошлых "
    "разговоров ниже, ничего не добавляй от себя. Структура: сначала договорённости с этими людьми, "
    "потом открытые задачи — кто что обещал и к какому сроку, если срок назван. Ссылайся на источники "
    "в формате [дата · минута]. Если в выдержках нет ни договорённостей, ни задач, честно скажи это."
)
NOT_FOUND = (
    "По прошлым разговорам ничего подходящего не нашлось: ни договорённостей, ни открытых задач "
    "с этими людьми в архиве пока нет."
)
NO_CHAT = "Модель сейчас недоступна, но ниже — места прошлых разговоров с этими людьми: их можно открыть и прочитать."
EMPTY_MODEL = "Модель не смогла собрать бриф по этим выдержкам, но сами места прошлых разговоров — ниже."

Chat = Callable[..., str]  # (system, user, max_tokens=...) -> текст; адаптер ставит контроллер

_CAPITALIZED = re.compile(r"[А-ЯA-ZЁ][а-яa-zё]+(?:-[А-ЯA-ZЁ][а-яa-zё]+)?")


@dataclass(frozen=True)
class BriefAnswer:
    """Текст брифа и реплики-источники, по которым он собран."""

    text: str
    sources: tuple[search.Match, ...] = ()


def extract_people(title: object, notes: object, known: Iterable[str] = ()) -> tuple[str, ...]:
    """Люди встречи: сущности-имена из названия/заметок плюс известные имена, там встреченные.

    Имя из карточек (known) предпочитается: «Анна» из настроек найдёт в архиве больше, чем
    падежная форма «Анной» из заголовка. Мусор на входе — пустой список, а не исключение.
    """
    texts = [t for t in (title, notes) if isinstance(t, str) and t.strip()]
    if not texts:
        return ()
    found: list[str] = []
    seen: set[str] = set()

    def add(name: str) -> None:
        key = name.lower()
        if key and key not in seen and len(found) < 6:
            seen.add(key)
            found.append(name)

    joined = "\n".join(texts)
    known_names = [name for name in known if isinstance(name, str) and name.strip()]
    lowered = joined.lower()
    toks = search.words(joined)
    if known_names:
        from govorilka import words as dictionary  # лениво: словарь грузится, только когда есть известные люди

        for name in known_names:  # известные люди — в их карточном написании («Анной» в заголовке — «Анна»)
            normed = name.lower()
            if normed in lowered or any(
                search.stem(word) == search.stem(normed) or dictionary.normal(word) == dictionary.normal(normed)
                for word in toks
            ):
                add(name)
    for text in texts:
        for ent in search.entities(text):
            if ent["kind"] == "name":
                add(text[ent["start"]:ent["end"]].strip())  # type: ignore[index]
    # запасной проход: слова с заглавной (в начале предложения тоже может стоять человек)
    for token in _CAPITALIZED.findall(joined):
        if token.lower() not in {"созвон", "встреча", "обсудить", "участники"}:
            add(token)
    return tuple(found)


def compose(title: object, notes: object, when: object, folder: object,
            known_people: Iterable[str] = (), chat: Chat | None = None, limit: int = 24) -> BriefAnswer:
    """Бриф по встрече: выдержки ищут люди и тема; отвечает chat(system, user).

    Ошибки самой модели пробрасываются вызывающему (контроллер переводит их в понятный текст);
    мусор на входе — честный ответ без источников, а не исключение.
    """
    title_text = title if isinstance(title, str) else ""
    notes_text = notes if isinstance(notes, str) else ""
    people = extract_people(title_text, notes_text, known_people)
    sources: list[search.Match] = []
    seen: set[tuple[str, int]] = set()

    def take(matches: Iterable[search.Match], cap: int) -> None:
        for match in matches:
            key = (str(match.file), match.line)
            if key in seen:
                continue
            seen.add(key)
            sources.append(match)
            if len(sources) >= cap:
                return

    for person in people:
        take(search.ranked(folder, person, 8), limit)  # type: ignore[arg-type]
        if len(sources) >= limit:
            break
    if len(sources) < limit and title_text.strip():
        take(search.ranked(folder, title_text, 12), limit)  # type: ignore[arg-type]
    found = tuple(sources[:limit])
    if not found:
        return BriefAnswer(NOT_FOUND)
    if not callable(chat):
        return BriefAnswer(NO_CHAT, found)
    who = ", ".join(people) if people else "участники из выдержек"
    context = "\n".join(_excerpt(match) for match in found)
    prompt = (
        f"Встреча: «{title_text.strip() or 'без названия'}»"
        + (f", {when_text(when)}" if when_text(when) else "")
        + f". Люди: {who}.\n"
        + (f"Заметки к встрече: {notes_text.strip()}\n" if notes_text.strip() else "")
        + "\nВыдержки из прошлых разговоров (в скобках — дата и минута реплики):\n\n"
        + context
        + "\n\nСобери бриф: договорённости с этими людьми и открытые задачи со сроками, "
        "со ссылками [дата · минута]."
    )
    answer = clean_answer(chat(SYSTEM, prompt))
    return BriefAnswer(answer or EMPTY_MODEL, found)


def when_text(when: object) -> str:
    """ISO-начало встречи из календаря — человеку одной строкой; мусор остаётся как есть."""
    if not isinstance(when, str) or not when.strip():
        return ""
    try:
        moment = datetime.fromisoformat(when.strip())
    except ValueError:
        return when.strip()
    return moment.strftime("%d.%m.%Y %H:%M")
