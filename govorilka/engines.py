"""Все модели приложения: грузятся один раз и живут до выхода."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from govorilka import models
from govorilka.recognizer import Recognizer, RecognizerError
from govorilka.speakers import SpeakerModel
from govorilka.vad import SileroModel

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Engines:
    recognizer: Recognizer
    vad: SileroModel
    speakers: SpeakerModel


LOADING = "Загружаю модели в память…"


def load_engines(model_name: str, on_status: models.StatusCallback, previous: Engines | None = None) -> Engines:
    """Грузит то, чего ещё нет. При смене модели распознавания детектор и голоса не перегружаются."""
    previous_name = getattr(getattr(previous, "recognizer", None), "model_name", None)
    if previous_name is not None and previous_name == model_name:
        return previous  # прежний recognizer той же модели — не перегружаем (мусорный previous имя не даст)
    report = on_status if callable(on_status) else (lambda _s: None)  # обработчик мусором: тихий, а не TypeError до первой модели
    report(LOADING)
    try:
        vad = previous.vad if previous else SileroModel(report)
        speakers = previous.speakers if previous else SpeakerModel(report)
        recognizer = Recognizer(model_name, report)
    except RecognizerError:
        raise
    except Exception as exc:  # сеть, диск, битый файл модели — подробности в журнал, человеку по-русски
        log.exception("Модели не загрузились")
        raise RecognizerError(
            "Не загрузил модели: не получилось прочитать их файлы. "
            "Проверьте интернет и свободное место на диске"
        ) from exc
    report("Модели готовы")
    return Engines(recognizer, vad, speakers)
