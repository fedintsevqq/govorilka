"""Подсветка неуверенных мест: оценка модели, словарный контроль, перенос на очищенный текст."""

from __future__ import annotations

import math

from govorilka import confidence


def test_word_spans_finds_words_with_positions():
    text = "Привет, это тест"
    assert confidence.word_spans(text) == [(0, 6, "Привет"), (8, 11, "это"), (12, 16, "тест")]


def test_align_tokens_maps_logprobs_to_words():
    raw = "привет мир"
    tokens = ["▁привет", "▁мир"]
    logprobs = [math.log(0.9), math.log(0.2)]
    scores = confidence.align_tokens(raw, tokens, logprobs)
    assert abs(scores[0] - 0.9) < 1e-6 and abs(scores[1] - 0.2) < 1e-6


def test_align_tokens_mismatched_input_is_empty():
    assert confidence.align_tokens("текст", ["а", "б"], [1.0]) == {}
    assert confidence.align_tokens("текст", None, None) == {}


def test_align_tokens_ignores_non_finite_and_huge_logprobs():
    # мусорная оценка не отравляет слово: NaN раньше превращался в «уверенность 1.0»
    # (слово никогда не подсвечивалось, и соседняя честная оценка терялась),
    # а огромные значения роняли exp OverflowError-ом прямо в assess
    assert confidence.align_tokens("привет", ["привет"], [float("nan")]) == {}
    assert confidence.align_tokens("привет", ["привет"], [float("inf")]) == {}
    assert confidence.align_tokens("привет", ["привет"], [float("-inf")]) == {}
    assert confidence.align_tokens("привет", ["привет"], [10**400]) == {}
    assert confidence.align_tokens("привет", ["привет"], [1e6]) == {0: 1.0}  # конечная огромная — максимум уверенности, без падения
    scores = confidence.align_tokens("привет мир", ["привет", "мир"], [float("nan"), math.log(0.2)])
    assert 0 not in scores and abs(scores[1] - 0.2) < 1e-6
    scores = confidence.align_tokens("привет", ["при", "вет"], [float("nan"), math.log(0.2)])
    assert abs(scores[0] - 0.2) < 1e-6  # честная низкая оценка NaN-ом не стирается


def test_align_tokens_accepts_e_instead_of_io(monkeypatch):
    # токены CTC могут писать «елка» там, где текст распознавания — «ёлка»: оценка не должна теряться
    monkeypatch.setattr(confidence.words, "known", lambda w: True)
    scores = confidence.align_tokens("ёлка стоит", ["▁елка", "▁стоит"], [math.log(0.1), math.log(0.9)])
    assert abs(scores[0] - 0.1) < 1e-6 and abs(scores[1] - 0.9) < 1e-6
    marks = confidence.assess("ёлка стоит", "ёлка стоит", ["▁елка", "▁стоит"], [math.log(0.1), math.log(0.9)])
    assert [m.reason for m in marks] == ["модель"] and "ёлка стоит"[marks[0].start:marks[0].end] == "ёлка"


def test_low_confidence_word_is_marked(monkeypatch):
    monkeypatch.setattr(confidence.words, "known", lambda w: True)
    raw = "сегодня планерка"
    clean = raw
    marks = confidence.assess(raw, clean, ["▁сегодня", "▁планерка"], [math.log(0.9), math.log(0.1)])
    assert len(marks) == 1 and marks[0].reason == "модель"
    assert raw[marks[0].start:marks[0].end] == "планерка"


def test_dictionary_flags_unknown_cyrillic(monkeypatch):
    monkeypatch.setattr(confidence.words, "known", lambda w: w != "Марына")
    marks = confidence.assess("Марына пришла", "Марына пришла", None, None)
    assert len(marks) == 1 and marks[0].reason == "словарь" and marks[0].start == 0


def test_latin_words_are_not_flagged(monkeypatch):
    monkeypatch.setattr(confidence.words, "known", lambda w: w == "человек")  # словарь есть, но слов не знает
    marks = confidence.assess("Деплоим в Kubernetes", "Деплоим в Kubernetes", None, None)
    assert [m.reason for m in marks] == ["словарь"]  # «Деплоим» — кириллица; Kubernetes не трогаем


def test_corrected_word_gets_no_model_mark(monkeypatch):
    # слово поправилось при чистке («олга» → «Ольга»): оценка модели на замену не переносится
    monkeypatch.setattr(confidence.words, "known", lambda w: True)
    marks = confidence.assess("олга пришла", "Ольга пришла", ["▁олга", "▁пришла"], [math.log(0.1), math.log(0.9)])
    assert marks == ()


def test_marks_are_sorted_and_inside_text(monkeypatch):
    monkeypatch.setattr(confidence.words, "known", lambda w: w not in {"Абрек", "кодекс"})
    text = "Абрек принёс кодекс"
    marks = confidence.assess(text, text, None, None)
    assert [text[m.start:m.end] for m in marks] == ["Абрек", "кодекс"]


# ---------- метки идут через конвейер в реплику ----------

def test_phrase_processor_carries_marks_into_event(monkeypatch):
    import numpy as np

    from govorilka.pipeline import PhraseProcessor
    from govorilka.recognizer import Recognition
    from govorilka.segmenter import SegmentEvent

    monkeypatch.setattr(confidence.words, "known", lambda w: w.lower() in {"придёт", "человек"})

    class FakeRecognizer:
        def transcribe_detailed(self, audio, skip_if_busy=False):
            return Recognition("Фываолдж придёт", ("▁фываолдж", "▁придёт"), (math.log(0.9), math.log(0.9)))

    events = []
    processor = PhraseProcessor("mic", "Я", FakeRecognizer(), events.append)
    processor.handle(SegmentEvent("final", np.zeros(16000, dtype=np.float32), 1.0))

    assert len(events) == 1
    event = events[0]
    assert event.text == "Фываолдж придёт" and event.kind == "final"
    assert [event.text[m.start:m.end] for m in event.marks] == ["Фываолдж"]
    assert event.marks[0].reason == "словарь"


def test_phrase_processor_marks_survive_cleanup_positions():
    import numpy as np

    from govorilka.pipeline import PhraseProcessor
    from govorilka.recognizer import Recognition
    from govorilka.segmenter import SegmentEvent

    class FakeRecognizer:
        def transcribe_detailed(self, audio, skip_if_busy=False):
            return Recognition("ну это как бы планерка", None, None)

    events = []
    processor = PhraseProcessor("mic", "Я", FakeRecognizer(), events.append)
    processor.handle(SegmentEvent("final", np.zeros(16000, dtype=np.float32), 0.0))
    text, marks = events[0].text, events[0].marks
    # «ну» и «как бы» убраны чисткой — позиции меток должны попадать в слова нового текста
    for mark in marks:
        word = text[mark.start:mark.end]
        assert word and " " not in word


def test_assess_survives_none_raw_and_clean():
    # None на любом входе — пустой разбор, а не TypeError посреди реплики
    assert confidence.assess(None, "текст") == ()
    assert confidence.assess("текст", None) == ()
    assert confidence.assess(None, None) == ()


def test_align_and_spans_survive_garbage_tokens():
    # слова мусором: пустой разбор, а не TypeError из finditer
    assert confidence.word_spans(None) == []
    assert confidence.word_spans(123) == []
    # токены/оценки мусором: битая пара пропускается, годная рядом — считается
    assert confidence.align_tokens("привет мир", 123, [-0.1]) == {}
    got = confidence.align_tokens("привет мир", [123, "мир"], ["мусор", -0.5])
    assert set(got) == {1}
    assert confidence.assess("привет", "привет", tokens=[None], logprobs=[-0.1]) == ()
