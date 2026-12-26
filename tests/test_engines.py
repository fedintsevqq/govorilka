"""Загрузка моделей: смена модели не перегружает детектор и голоса, ошибки доходят до окна."""

from types import SimpleNamespace

import pytest

from govorilka import engines
from govorilka.recognizer import RecognizerError


@pytest.fixture()
def fakes(monkeypatch):
    """Подменяет три модели: детектор речи, модель голосов и распознаватель."""
    state = SimpleNamespace(loaded=[], fail=None)

    class VAD:
        def __init__(self, on_status):
            state.loaded.append("vad")

    class Speakers:
        def __init__(self, on_status):
            state.loaded.append("speakers")

    def recognizer(name, on_status):
        state.loaded.append(f"recognizer:{name}")
        if state.fail:
            raise state.fail
        return SimpleNamespace(model_name=name)

    monkeypatch.setattr(engines, "SileroModel", VAD)
    monkeypatch.setattr(engines, "SpeakerModel", Speakers)
    monkeypatch.setattr(engines, "Recognizer", recognizer)
    return state


def test_first_load_loads_everything(fakes):
    statuses = []
    result = engines.load_engines("gigaam-v3-e2e-rnnt", statuses.append)
    assert fakes.loaded == ["vad", "speakers", "recognizer:gigaam-v3-e2e-rnnt"]
    assert result.recognizer.model_name == "gigaam-v3-e2e-rnnt"
    assert statuses[0] == engines.LOADING and statuses[-1] == "Модели готовы"


def test_same_model_returns_previous_engines(fakes):
    first = engines.load_engines("gigaam-v3-e2e-rnnt", lambda _s: None)
    fakes.loaded.clear()
    second = engines.load_engines("gigaam-v3-e2e-rnnt", lambda _s: None, previous=first)
    assert second is first
    assert fakes.loaded == []  # ничего не грузили заново


def test_model_change_keeps_vad_and_speakers(fakes):
    first = engines.load_engines("gigaam-v3-e2e-rnnt", lambda _s: None)
    fakes.loaded.clear()
    second = engines.load_engines("t-tech/t-one", lambda _s: None, previous=first)
    assert fakes.loaded == ["recognizer:t-tech/t-one"]  # детектор и голоса остались прежними
    assert second.vad is first.vad and second.speakers is first.speakers
    assert second.recognizer.model_name == "t-tech/t-one"


def test_recognizer_error_is_shown_as_is(fakes):
    fakes.fail = RecognizerError("Не загрузил модель: нет файлов")
    with pytest.raises(RecognizerError) as caught:
        engines.load_engines("gigaam-v3-e2e-rnnt", lambda _s: None)
    assert "нет файлов" in str(caught.value)  # текст уже понятный — не заворачиваем второй раз


def test_unexpected_error_is_explained(fakes):
    fakes.fail = OSError("disk full")
    with pytest.raises(RecognizerError) as caught:
        engines.load_engines("gigaam-v3-e2e-rnnt", lambda _s: None)
    message = str(caught.value)
    assert "интернет" in message and "свободное место" in message
    assert "disk full" not in message  # сырой английский текст — только в журнал


def test_load_engines_survives_garbage_previous(fakes):
    # «предыдущие движки» мусором: загрузка честно упала русской RecognizerError, а не AttributeError на recognizer
    with pytest.raises(RecognizerError):
        engines.load_engines("m", lambda _s: None, previous=object())


def test_load_engines_survives_garbage_on_status(fakes):
    # обработчик статуса мусором: тихий, а не TypeError «число не вызывается» ещё до первой модели
    result = engines.load_engines("m", 123)
    assert result.recognizer.model_name == "m"
