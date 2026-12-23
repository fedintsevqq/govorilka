"""Распознавание фразы: короткое не зовёт модель, черновик не ждёт занятую модель, тишина — не «None»."""

import sys
import types

import numpy as np
import pytest

from govorilka import recognizer
from govorilka.config import SAMPLE_RATE


class _Model:
    """Модель onnx-asr: подробный режим есть или нет, результат настраивается."""

    def __init__(self, text="привет", detailed=True, tokens=("при", "вет"), logprobs=(-0.1, -0.2)):
        self.text = text
        self.detailed = detailed
        self.tokens = tokens
        self.logprobs = logprobs
        self.calls = 0

    def with_timestamps(self):
        if not self.detailed:
            raise AttributeError("нет такого режима")
        return self

    def recognize(self, audio, sample_rate=0):
        self.calls += 1
        if self.detailed:
            return types.SimpleNamespace(text=self.text, tokens=self.tokens, logprobs=self.logprobs)
        return self.text


@pytest.fixture()
def make(monkeypatch):
    """Собирает Recognizer поверх подменённых onnx_asr, asr_models и скачивания."""
    def build(model, model_name="gigaam-v3-e2e-rnnt"):
        module = types.SimpleNamespace(load_model=lambda *a, **k: model)
        monkeypatch.setitem(sys.modules, "onnx_asr", module)
        monkeypatch.setattr(recognizer.models, "ensure_downloaded", lambda *a, **k: None)
        monkeypatch.setattr(recognizer.asr_models, "parse", lambda name: types.SimpleNamespace(
            load_name=name, local_dir=None, quantization=None))
        monkeypatch.setattr(recognizer.asr_models, "display_name", lambda name: "GigaAM v3 RNNT")
        return recognizer.Recognizer(model_name)
    return build


def test_phrase_with_confidence(make):
    speech = np.zeros(SAMPLE_RATE, np.float32)
    result = make(_Model()).transcribe_detailed(speech)
    assert result.text == "привет"
    assert result.tokens == ("при", "вет")
    assert result.logprobs == (-0.1, -0.2)


def test_too_short_audio_does_not_call_the_model(make):
    model = _Model()
    result = make(model).transcribe_detailed(np.zeros(10, np.float32))
    assert result is not None and result.text == ""
    assert model.calls == 0  # щелчок в 10 сэмплов распознавать незачем


def test_model_without_detailed_mode_still_works(make):
    result = make(_Model(text="ответ", detailed=False)).transcribe(np.zeros(SAMPLE_RATE, np.float32))
    assert result == "ответ"


def test_silence_is_empty_text_not_the_word_none(make):
    # некоторые модели возвращают None на тишине: в транскрипт не должно попасть слово «None»
    assert make(_Model(text=None)).transcribe(np.zeros(SAMPLE_RATE, np.float32)) == ""


def test_mismatched_tokens_and_logprobs_are_dropped(make):
    # без пар «токен → уверенность» подсветка сомнительных слов невозможна
    result = make(_Model(tokens=("а", "б"), logprobs=(-0.1,))).transcribe_detailed(np.zeros(SAMPLE_RATE, np.float32))
    assert result.text == "привет" and result.tokens is None and result.logprobs is None


def test_loading_error_names_the_model(make):
    monkeypatch = pytest.MonkeyPatch()
    try:
        module = types.SimpleNamespace(load_model=lambda *a, **k: (_ for _ in ()).throw(OSError("no such files")))
        monkeypatch.setitem(sys.modules, "onnx_asr", module)
        monkeypatch.setattr(recognizer.models, "ensure_downloaded", lambda *a, **k: None)
        monkeypatch.setattr(recognizer.asr_models, "parse", lambda name: types.SimpleNamespace(
            load_name=name, local_dir=None, quantization=None))
        monkeypatch.setattr(recognizer.asr_models, "display_name", lambda name: "GigaAM v3 RNNT")
        with pytest.raises(recognizer.RecognizerError) as caught:
            recognizer.Recognizer("gigaam-v3-e2e-rnnt")
        assert "GigaAM v3 RNNT" in str(caught.value) and "не получилось прочитать" in str(caught.value)
        assert "no such files" not in str(caught.value)  # английский текст библиотеки — только в журнал
    finally:
        monkeypatch.undo()


def test_draft_does_not_wait_for_a_busy_model(make):
    model = _Model()
    speech = np.zeros(SAMPLE_RATE, np.float32)
    instance = make(model)
    instance._busy = 1  # модель занята расшифровкой живой реплики
    assert instance.transcribe(speech, skip_if_busy=True) is None
    assert model.calls == 0
    assert instance._busy == 1  # счётчик чужих вызовов не испорчен


def test_busy_counter_is_released_after_failure(make):
    class Broken(_Model):
        def recognize(self, audio, sample_rate=0):
            raise RuntimeError("модель упала")

    instance = make(Broken())
    with pytest.raises(RuntimeError):
        instance.transcribe_detailed(np.zeros(SAMPLE_RATE, np.float32))
    assert instance._busy == 0  # иначе черновики замолчали бы навсегда


def test_transcribe_survives_garbage_audio(make):
    # None/список вместо звука — пустой результат, как слишком короткий звук, а не AttributeError на size
    recognizer = make(_Model())
    result = recognizer.transcribe_detailed(None)
    assert result is not None and result.text == ""
    result = recognizer.transcribe_detailed([0.0] * 100)
    assert result is not None and result.text == ""


def test_garbage_tokens_and_logprobs_fall_back_to_text(make):
    # tokens/logprobs от модели мусором: остаётся только текст, а не ValueError/TypeError наружу
    speech = np.zeros(SAMPLE_RATE, np.float32)
    result = make(_Model(tokens=123, logprobs=["x"])).transcribe_detailed(speech)
    assert result.text == "привет" and result.tokens is None and result.logprobs is None
