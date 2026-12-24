"""Голосовой ассистент Vox (волна 2, Q5): свободная фраза — в команду приложения.

Разбор — по ключевым основам на русском и английском («начни запись», «stop recording»,
«что мы решили про бюджет?»): этого хватает на базовые команды, а исполнение — контроллер
(vox_command): запись, пауза, отметка, итоги и память созвонов. Мусор на входе — команда
"unknown" с вежливой подсказкой, а не исключение.
"""

from __future__ import annotations

from dataclasses import dataclass

from govorilka.search import stem, words

HELP = (
    "Вокс умеет: начать и остановить запись («начни запись», «останови запись»), "
    "поставить на паузу, поставить отметку ★, сделать итоги («подведи итоги») "
    "и отвечать по памяти прошлых созвонов («что мы решили про бюджет?»)."
)
UNKNOWN = "Не понял команду. Скажите: «Вокс, что ты умеешь» — перечислю, что могу."

_WAKE = ("вокс", "vox", "эй", "ок", "okay", "ok")


@dataclass(frozen=True)
class VoxCommand:
    """Разобранная голосовая команда: действие и его аргумент (для памяти — вопрос целиком)."""

    action: str
    arg: str = ""


def parse(text: object) -> VoxCommand:
    """Фраза — в VoxCommand. Порядок проверок важен: «запиши итоги» — это итоги, «останови запись» — стоп."""
    if not isinstance(text, str):
        return VoxCommand("unknown")
    toks = words(text)
    if not toks:
        return VoxCommand("unknown")
    body = _without_wake(toks)
    probe = body or toks

    def has(*roots: str) -> bool:
        return any(tok.startswith(root) or stem(tok).startswith(root) for tok in probe for root in roots)

    # память созвонов: вопрос про прошлые решения — раньше всего, иначе «найди» уведёт не туда
    if has("реш", "договор", "соглас", "обсужд", "decid", "agree", "discuss") or (
        ("что" in probe or "what" in probe or has("найд", "find", "search"))
        and ("про" in probe or "about" in probe or has("найд", "find", "search"))
    ):
        return VoxCommand("memory", " ".join(body or toks))
    if has("итог", "summar"):
        return VoxCommand("summary")
    if has("останов", "стоп", "законч", "прекрат", "stop", "finish") and (
        has("запис", "record") or len(probe) <= 2
    ):
        return VoxCommand("record_stop")
    if has("пауз", "pause"):
        return VoxCommand("pause")
    if has("отмет", "mark"):
        return VoxCommand("mark")
    if has("начн", "включ", "start", "begin", "записыва") or "record" in probe:
        return VoxCommand("record_start")
    if "умеешь" in probe or "помощь" in probe or "help" in probe or probe[:2] == ["что", "ты"]:
        return VoxCommand("help")
    return VoxCommand("unknown")


def _without_wake(toks: list[str]) -> list[str]:
    """Снять ведущее wake-слово («вокс», «эй вокс», «ok vox») — тему вопроса оно не несёт."""
    body = list(toks)
    while body and body[0] in _WAKE:
        body.pop(0)
    return body
