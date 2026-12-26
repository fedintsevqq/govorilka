"""Озвучка подсказок голосом (Piper): текст → речь. Модель не скачиваем — движок подменяем."""

from __future__ import annotations

import pytest

from govorilka import tts


class FakeVoice:
    """Как PiperVoice: умеет написать WAV в файл."""

    def __init__(self) -> None:
        self.said: list[str] = []

    def synthesize_wav(self, text: str, out) -> None:  # noqa: ANN001
        self.said.append(text)
        out.write(b"RIFF-fake-wav")


@pytest.fixture()
def fake_engine(monkeypatch: pytest.MonkeyPatch) -> FakeVoice:
    voice = FakeVoice()
    monkeypatch.setattr(tts, "_voices", {})
    monkeypatch.setattr(tts, "_engine", lambda: type("E", (), {"load": staticmethod(lambda path: voice)}))
    monkeypatch.setattr(tts, "ensure_voice", lambda key, *a, **k: tts.voice_dir(key) / f"{key}.onnx")
    return voice


def test_plain_strips_markdown() -> None:
    text = "### Кратко\n**Привет** — это `код`\n```python\nскрыть\n```\n- пункт списка"
    said = tts.plain(text)
    assert "###" not in said and "**" not in said and "```" not in said
    assert "Привет" in said and "пункт списка" in said
    assert tts.plain("   ") == ""


def test_speak_synthesizes_and_plays(fake_engine: FakeVoice, monkeypatch: pytest.MonkeyPatch) -> None:
    played: list[str] = []
    monkeypatch.setattr(tts, "_play", lambda wav: played.append(wav.name))
    tts.speak("**Ответ**: готово", "dmitri")
    assert fake_engine.said == ["Ответ: готово"]   # без разметки
    assert played and played[0].startswith("govorilka-tts-")
    assert not list(tts.Path(tts.tempfile.gettempdir()).glob("govorilka-tts-*"))  # временный wav удалён


def test_speak_empty_text_is_an_error(fake_engine: FakeVoice) -> None:
    with pytest.raises(tts.TtsError):
        tts.speak("```пусто```", "dmitri")


def test_unknown_voice_is_an_error() -> None:
    with pytest.raises(tts.TtsError):
        tts.ensure_voice("nope")


def test_voice_urls() -> None:
    url = tts.BASE_URL.format(speaker="dmitri", name="ru_RU-dmitri-medium", ext="onnx")
    assert url.endswith("/ru/ru_RU/dmitri/medium/ru_RU-dmitri-medium.onnx")
    assert "huggingface.co" in url
    assert set(tts.VOICES) == {"dmitri", "irina"}


def test_missing_piper_message(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins

    real_import = builtins.__import__

    def blocked(name, *args, **kwargs):  # noqa: ANN001, ANN202
        if name.startswith("piper"):
            raise ImportError("no piper")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", blocked)
    with pytest.raises(tts.TtsError, match="piper-tts"):
        tts._engine()


def test_plain_survives_none_and_strips_link_targets():
    # None раньше ронял TypeError; ссылка читается текстом, а не адресом
    assert tts.plain(None) == ""
    assert tts.plain("смотри [ссылку](https://example.com/x) тут") == "смотри ссылку тут"


def test_voice_dir_survives_garbage_key():
    # ключ мусором (даже список): известный русский отказ, а не TypeError на хэше словаря
    with pytest.raises(tts.TtsError, match="Неизвестный голос"):
        tts.voice_dir([])
    with pytest.raises(tts.TtsError, match="Неизвестный голос"):
        tts.voice_dir(123)


def test_spoken_text_strips_markdown_and_survives_garbage():
    # волна 3 (Q6): итоги читаем голосом — разметку не произносим, слова остаются
    from govorilka.tts import spoken_text

    md = "### Кратко\nОбсудили **релиз** и `сроки`.\n\n### Задачи\n- Я — выпустить релиз до пятницы\n- [подробнее](https://example.com)"
    text = spoken_text(md)
    assert "**" not in text and "###" not in text and "`" not in text
    assert "Обсудили релиз и сроки." in text
    assert "Я — выпустить релиз до пятницы" in text
    assert "подробнее" in text and "https://" not in text
    assert spoken_text(None) == "" and spoken_text(123) == "" and spoken_text("") == ""
    assert spoken_text("Обычный текст.") == "Обычный текст."
