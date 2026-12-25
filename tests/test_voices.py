"""Фаза 3: уточнение подписей говорящих после созвона, имена и память голосов."""

import json
import wave
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

from govorilka.refine import refine_transcript, remember_names
from govorilka.speakers import (
    MAX_SPEAKERS,
    OFFLINE_SAME,
    Diarizer,
    Sample,
    cluster_centroids,
    cluster_samples,
)
from govorilka.transcript import SOURCE_MARK, Transcript, Utterance
from govorilka.voices import RECOGNIZE_AT, VoiceBook

SR = 16_000
FIXTURES = Path(__file__).parent / "fixtures"
RNG = np.random.default_rng(7)


def unit(vector):
    return vector / np.linalg.norm(vector)


def base_voices(count=4, dim=256):
    return [unit(RNG.normal(0, 1, dim)) for _ in range(count)]


def noisy(base, noise=0.75):
    """Тот же человек в другой фразе. noise — длина «шума» относительно голоса: 0.75 даёт близость около 0.8, как у настоящих голосов."""
    return unit(base + RNG.normal(0, noise / np.sqrt(base.size), base.shape))


def partly_like(base, weight=1.6):
    """Вектор, лишь отчасти похожий на base (близость ≈ 0.5): осколок чужой речи или помеха."""
    other = RNG.normal(0, 1, base.shape)
    other -= base * float(other @ base)
    return unit(base + weight * unit(other))


# ---------- кластеризация ----------


def test_clustering_finds_the_right_number_of_people_in_any_order():
    a, b, c = base_voices(3)
    order = [a, a, b, a, b, c, b, a, c, c, a, b]
    labels = cluster_samples([noisy(v) for v in order], [4.0] * len(order))
    expected = {id(a): 0, id(b): 1, id(c): 2}
    assert labels == [expected[id(v)] for v in order]  # нумерация по порядку первого появления


def test_clustering_edge_cases():
    assert cluster_samples(123, 123) == []  # отпечатки мусором: кластеров нет, а не TypeError на len
    assert cluster_samples(None, None) == []
    assert cluster_samples([], []) == []
    assert cluster_samples([base_voices(1)[0]], [3.0]) == [0]
    same = base_voices(1)[0]
    assert cluster_samples([same, same, same], [2.0] * 3) == [0, 0, 0]
    with pytest.raises(ValueError, match="длительностей"):
        cluster_samples([same, same], None)  # длительности мусором: русский отказ о длине, а не TypeError на len
    # центроиды: отпечатки мусором — пусто; длительности мусором — русский отказ о длине
    assert cluster_centroids(123, 123, 123) == {}
    with pytest.raises(ValueError, match="одной длины"):
        cluster_centroids([same, same], None, [0, 0])


def test_clustering_survives_unusable_vectors():
    # нулевой или NaN-отпечаток ронял scipy на всей выборке: годные голоса кластеризуются как обычно
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    b = np.array([0, 1.0, 0, 0], dtype=np.float32)
    bad = [np.zeros(4, dtype=np.float32), np.full(4, np.nan, dtype=np.float32)]
    labels = cluster_samples([a, bad[0], b, a, bad[1], b], [4.0] * 6)
    assert labels[0] == labels[3] != labels[2] == labels[5]
    assert len({labels[1], labels[4]}) == 2  # битые фразы — каждый свой осколок, не голосы a и b
    assert cluster_samples(bad, [2.0, 2.0]) == [0, 1]


def test_clustering_survives_mismatched_dimensions():
    # отпечаток другой размерности (битая модель) раньше ронял vstack и кластеризацию целиком
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    b = np.array([0, 1.0, 0, 0], dtype=np.float32)
    odd = np.array([1.0, 0, 0], dtype=np.float32)
    labels = cluster_samples([a, odd, b, a], [4.0] * 4)
    assert labels[0] == labels[3] != labels[2]
    centroids = cluster_centroids([a, odd, b, a], [4.0] * 4, labels)
    assert set(centroids) == set(labels)


def test_diarizer_mismatched_embedding_does_not_poison_history():
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    b = np.array([0, 1.0, 0, 0], dtype=np.float32)
    odd = np.array([1.0, 0, 0], dtype=np.float32)
    vectors = iter([a, odd, b, odd, a])
    diarizer = Diarizer(embed=lambda _audio: next(vectors))
    long = np.zeros(SR * 2, dtype=np.float32)
    got = [diarizer.assign(long, key=float(i)) for i in range(5)]
    assert got == [1, 1, 2, 2, 1]
    assert [s.key for s in diarizer.history] == [0.0, 2.0, 4.0]


def test_clustering_survives_extreme_magnitudes():
    # отпечатки с огромной или ничтожной нормой: норма переполнялась в inf, и scipy ронял всю кластеризацию;
    # ничтожные нормы давали нулевые скалярные произведения — одинаковые голоса расходились по разным людям
    big = np.array([1e200, 0, 0, 0], dtype=np.float64)
    big_b = np.array([0, 1e200, 0, 0], dtype=np.float64)
    tiny = np.array([1e-200, 0, 0, 0], dtype=np.float64)
    tiny_b = np.array([0, 1e-200, 0, 0], dtype=np.float64)
    labels = cluster_samples([big, big, big_b], [4.0] * 3)
    assert labels[0] == labels[1] != labels[2]
    assert cluster_samples([tiny, tiny, tiny_b], [4.0] * 3) == [labels[0], labels[1], labels[2]]
    centroids = cluster_centroids([big, big, big_b], [4.0] * 3, labels)
    assert all(np.isfinite(c).all() for c in centroids.values())


def test_diarizer_extreme_embedding_does_not_kill_grouping():
    big = np.array([1e200, 0, 0, 0], dtype=np.float64)
    big_b = np.array([0, 1e200, 0, 0], dtype=np.float64)
    vectors = iter([big, big, big_b, big])
    diarizer = Diarizer(embed=lambda _audio: next(vectors))
    long = np.zeros(SR * 2, dtype=np.float32)
    got = [diarizer.assign(long, key=float(i)) for i in range(4)]
    assert got == [1, 1, 2, 1]
    assert [s.key for s in diarizer.history] == [0.0, 1.0, 2.0, 3.0]


def test_clustering_rejects_mismatched_lengths():
    # разная длина векторов и секунд/меток — явная ошибка вызывающего, а не IndexError из internals
    a = np.array([1.0, 0], dtype=np.float32)
    b = np.array([0, 1.0], dtype=np.float32)
    with pytest.raises(ValueError):
        cluster_samples([a, b], [1.0])
    with pytest.raises(ValueError):
        cluster_centroids([a, b], [1.0], [0, 1])
    with pytest.raises(ValueError):
        cluster_centroids([a, b], [1.0, 1.0], [0])


def test_diarizer_bad_embedding_does_not_poison_history():
    # одна пустая фраза отпечатка не должна ломать определение голосов до конца записи
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    b = np.array([0, 1.0, 0, 0], dtype=np.float32)
    vectors = iter([a, np.zeros_like(a), b, np.full_like(a, np.nan), a])
    diarizer = Diarizer(embed=lambda _audio: next(vectors))
    long = np.zeros(SR * 2, dtype=np.float32)
    got = [diarizer.assign(long, key=float(i)) for i in range(5)]
    assert got == [1, 1, 2, 2, 1]
    assert [s.key for s in diarizer.history] == [0.0, 2.0, 4.0]


def test_a_short_shard_does_not_become_a_new_person():
    a, b = base_voices(2)
    vectors = [noisy(a), noisy(b), noisy(a), noisy(b), noisy(a)]
    seconds = [4.0] * 5
    odd = partly_like(a)  # похож на «a», но слабо; 1.1 с речи
    assert cluster_samples(vectors + [odd], seconds + [1.1])[-1] == 0


def test_a_long_dissimilar_voice_is_a_new_person():
    a, b = base_voices(2)
    labels = cluster_samples([noisy(a), noisy(b)], [8.0, 8.0])
    assert labels == [0, 1]


def test_never_more_than_the_maximum_number_of_speakers():
    voices = base_voices(MAX_SPEAKERS + 5)
    labels = cluster_samples(voices, [6.0] * len(voices))
    assert len(set(labels)) <= MAX_SPEAKERS


def test_centroids_weigh_long_phrases_more():
    a, b = base_voices(2)
    centroid = cluster_centroids([a, b], [9.0, 1.0], [0, 0])[0]
    assert float(centroid @ a) > float(centroid @ b)


# ---------- отпечатки по ходу записи ----------


def test_diarizer_keeps_history_only_for_long_phrases():
    voices = iter(base_voices(2))
    diarizer = Diarizer(embed=lambda audio: next(voices))
    diarizer.assign(np.zeros(SR * 2, np.float32), key=1.0)
    diarizer.assign(np.zeros(SR // 2, np.float32), key=5.0)  # короткое «да» — отпечатка нет
    diarizer.assign(np.zeros(SR * 3, np.float32), key=9.0)
    assert [s.key for s in diarizer.history] == [1.0, 9.0]
    assert [round(s.seconds) for s in diarizer.history] == [2, 3]


def test_diarizer_without_key_keeps_no_history():
    diarizer = Diarizer(embed=lambda audio: base_voices(1)[0])
    diarizer.assign(np.zeros(SR * 2, np.float32))
    assert diarizer.history == []


# ---------- уточнение транскрипта ----------


def make_call(layout, voices, online_labels):
    """layout: [(время, источник, текст, номер голоса или None)]. Возвращает транскрипт и диаризатор «как после записи»."""
    transcript = Transcript(datetime(2026, 1, 1), "Созвон")
    diarizer = Diarizer(embed=lambda audio: voices[0])
    for start, source, text, voice in layout:
        if source == "system":
            label = f"Собеседник {online_labels[len(diarizer.history) if voice is not None else -1]}" if voice is not None else None
        if source == "mic":
            transcript.add(Utterance("Я", start, text, start + 3, "mic", "Я"))
        elif source == SOURCE_MARK:
            transcript.add(Utterance("", start, text, start, SOURCE_MARK))
        elif voice is None:  # короткая реплика без отпечатка: по ходу записи получила подпись предыдущей
            transcript.add(Utterance("Собеседник 1", start, text, start + 0.5, "system", "Собеседник 1"))
        else:
            diarizer.history.append(Sample(start, noisy(voices[voice]), 4.0, int(label.split()[-1])))
            transcript.add(Utterance(label, start, text, start + 4, "system", label))
    return transcript, diarizer


def test_refine_merges_a_person_who_got_two_numbers_and_renumbers_by_appearance():
    a, b = base_voices(2)
    layout = [(0, "system", "раз", 0), (10, "system", "два", 1), (20, "system", "три", 0), (30, "system", "четыре", 1), (40, "system", "пять", 0)]
    # по ходу записи «a» получил номера 1, 3, 1 (первая фраза не узнана), «b» — 2 и 2
    transcript, diarizer = make_call(layout, [a, b], online_labels=[1, 2, 3, 2, 1])
    result = refine_transcript(transcript, {"system": diarizer}, {"system": "Собеседник"})
    assert [u.speaker for u in transcript.utterances] == ["Собеседник 1", "Собеседник 2", "Собеседник 1", "Собеседник 2", "Собеседник 1"]
    assert result.speakers == 2 and result.changed == 1  # поменялась подпись у одной реплики


def test_refine_keeps_the_online_label_of_a_short_phrase_with_an_embedding():
    a, b = base_voices(2)
    layout = [
        (0, "system", "длинная A", 0),
        (10, "system", "длинная B", 1),
        (20, "system", "короткая A", None),
        (30, "system", "ещё длинная A", 0),
    ]
    transcript, diarizer = make_call(layout, [a, b], online_labels=[1, 2, 1])
    # короткая реплика на ходу всё же получила отпечаток и подпись «Собеседник 1» (diarizer.short);
    # уточнение не должно переподписывать её в предыдущего говорящего B
    diarizer.short.append(Sample(20.0, noisy(a), 0.5, 1))
    refine_transcript(transcript, {"system": diarizer}, {"system": "Собеседник"})
    by_text = {u.text: u for u in transcript.utterances}
    assert by_text["Короткая A"].speaker == "Собеседник 1"
    assert by_text["Длинная B"].speaker == "Собеседник 2"


def test_refine_leaves_microphone_marks_and_notes_alone_and_short_replies_follow_the_previous_speaker():
    a, b = base_voices(2)
    layout = [
        (0, "system", "длинная A", 0),
        (6, "mic", "это я", None),
        (9, "system", "да", None),  # короткая реплика без отпечатка
        (12, "system", "длинная B", 1),
        (16, SOURCE_MARK, "Баги", None),
        (18, "system", "ага", None),
    ]
    transcript, diarizer = make_call(layout, [a, b], online_labels=[1, 2])
    refine_transcript(transcript, {"system": diarizer}, {"system": "Собеседник"})
    by_text = {u.text: u for u in transcript.utterances}
    assert by_text["Это я"].speaker == "Я" and by_text["Баги"].source == SOURCE_MARK  # чистка пишет предложения с заглавной
    assert by_text["Да"].speaker == "Собеседник 1"  # продолжает A
    assert by_text["Ага"].speaker == "Собеседник 2"  # продолжает B


def test_names_given_during_the_call_survive_renumbering():
    a, b = base_voices(2)
    layout = [(0, "system", "раз", 0), (10, "system", "два", 1), (20, "system", "три", 0), (30, "system", "четыре", 1)]
    # по ходу записи: A получил 1, потом 3 (не узнан), B — 2; пользователь подписал B как «Аня»
    transcript, diarizer = make_call(layout, [a, b], online_labels=[1, 2, 3, 2])
    transcript.rename_voice("Собеседник 2", "Аня")
    refine_transcript(transcript, {"system": diarizer}, {"system": "Собеседник"})
    speakers = [u.speaker for u in transcript.utterances]
    assert speakers == ["Собеседник 1", "Аня", "Собеседник 1", "Аня"]
    assert transcript.aliases == {"Собеседник 2": "Аня"}


def test_nothing_changes_when_there_are_no_voice_samples():
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 1", 0, "текст", 3, "system", "Собеседник 1"))
    result = refine_transcript(transcript, {"system": Diarizer(embed=lambda a: a)}, {"system": "Собеседник"})
    assert result.speakers == 0 and transcript.utterances[0].speaker == "Собеседник 1"


def test_voice_memory_names_known_people_and_never_gives_one_name_to_two():
    a, b = base_voices(2)
    layout = [(0, "system", "раз", 0), (10, "system", "два", 1), (20, "system", "три", 0)]
    transcript, diarizer = make_call(layout, [a, b], online_labels=[1, 2, 1])
    book = VoiceBook(Path("нет-файла.json"))
    book.remember("Ирина", a)
    book.remember("Ирина", b)  # то же имя: усредняется, одно имя на двоих не должно достаться обоим
    result = refine_transcript(transcript, {"system": diarizer}, {"system": "Собеседник"}, book)
    named = [u.speaker for u in transcript.utterances]
    assert named.count("Ирина") in (0, 2) and len({s for s in named if s == "Ирина"}) <= 1
    assert len(result.recognized) <= 1


# ---------- переименование ----------


def test_rename_voice_changes_every_reply_and_ignores_empty_names():
    transcript = Transcript(datetime(2026, 1, 1), "т")
    for i in range(3):
        transcript.add(Utterance("Собеседник 2", i * 5, f"р{i}", i * 5 + 2, "system", "Собеседник 2"))
    transcript.add(Utterance("Собеседник 1", 20, "чужая", 22, "system", "Собеседник 1"))
    assert transcript.rename_voice("Собеседник 2", "  Аня ") == 3
    assert [u.speaker for u in transcript.utterances] == ["Аня", "Аня", "Аня", "Собеседник 1"]
    assert transcript.rename_voice("Собеседник 2", "   ") == 0
    assert transcript.rename_voice("Собеседник 2", "Аня") == 0  # уже так названо
    assert "Аня:" in transcript.to_markdown() and "Собеседник 1:" in transcript.to_markdown()


def test_rename_twice_keeps_the_voice_id():
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 2", 0, "р", 2, "system", "Собеседник 2"))
    transcript.rename_voice("Собеседник 2", "Аня")
    transcript.rename_voice("Собеседник 2", "Анна")
    assert transcript.utterances[0].speaker == "Анна" and transcript.utterances[0].voice_id == "Собеседник 2"


# ---------- память голосов ----------


def test_voicebook_recognizes_remembers_and_forgets(tmp_path):
    a, b = base_voices(2)
    book = VoiceBook(tmp_path / "voices.json")
    assert book.match(a) is None
    book.remember("Аня", a)
    book.remember("Борис", b)
    book.save()
    again = VoiceBook(tmp_path / "voices.json")
    assert again.match(noisy(a, 0.1))[0] == "Аня" and again.match(noisy(b, 0.1))[0] == "Борис"
    assert again.match(base_voices(1)[0]) is None  # чужой голос не принимаем за знакомого
    assert again.forget("аня") == 1 and again.names == ["Борис"]  # без учёта регистра
    assert again.forget() == 1 and not (tmp_path / "voices.json").exists()


def test_voicebook_averages_the_same_name_instead_of_duplicating(tmp_path):
    a = base_voices(1)[0]
    book = VoiceBook(tmp_path / "v.json")
    for _ in range(3):
        book.remember("Аня", noisy(a))
    assert book.names == ["Аня"] and book.voices[0].count == 3
    assert float(book.voices[0].vector @ a) > 0.88  # усреднение возвращает голос к «настоящему» (у одной записи ≈ 0.8)


def test_voicebook_stores_only_numbers_not_audio(tmp_path):
    book = VoiceBook(tmp_path / "v.json")
    book.remember("Аня", base_voices(1)[0])
    book.save()
    data = json.loads((tmp_path / "v.json").read_text(encoding="utf-8"))
    assert set(data["voices"][0]) == {"name", "count", "vector"} and len(data["voices"][0]["vector"]) == 256


def test_voicebook_with_bom_keeps_voices(tmp_path):
    # BOM в начале voices.json (правили Блокнотом): раньше файл уезжал в карантин, память голосов терялась
    book = VoiceBook(tmp_path / "v.json")
    book.remember("Аня", base_voices(1)[0])
    book.save()
    path = tmp_path / "v.json"
    path.write_bytes(b"\xef\xbb\xbf" + path.read_bytes())
    again = VoiceBook(path)
    assert again.load_error is None and again.names == ["Аня"]


def test_broken_voicebook_does_not_stop_the_app(tmp_path):
    path = tmp_path / "v.json"
    path.write_text("{битый", encoding="utf-8")
    assert VoiceBook(path).voices == []
    assert list(tmp_path.glob("v*.broken"))


def test_remember_names_saves_only_people_with_real_names(tmp_path):
    a, b = base_voices(2)
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.aliases = {"Собеседник 1": "Аня", "Собеседник 2": "Собеседник 2"}
    transcript.centroids = {"Собеседник 1": a, "Собеседник 2": b}
    transcript.user_named = {"Собеседник 1"}
    book = VoiceBook(tmp_path / "v.json")
    assert remember_names(transcript, book) == 1 and book.names == ["Аня"]


def test_recognition_threshold_is_stricter_than_the_in_call_threshold():
    assert RECOGNIZE_AT > OFFLINE_SAME  # узнать «знакомого» из памяти надо увереннее, чем сказать «тот же человек в этом созвоне»


# ---------- контроллер ----------


def make_controller(tmp_path, monkeypatch, remember=False):
    from govorilka import controller as controller_module
    from govorilka.config import Settings
    from govorilka.controller import Controller, Listener

    monkeypatch.setattr(controller_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)

    class Hotkeys:
        def set_chord(self, c): ...
        def start(self): ...
        def stop(self): ...

    class Events(Listener):
        def __init__(self):
            self.statuses, self.transcripts, self.errors = [], [], []

        def on_error(self, text):
            self.errors.append(text)

        def on_status(self, text):
            self.statuses.append(text)

        def on_transcript(self, transcript, path):
            self.transcripts.append(transcript)

    events = Events()
    return Controller(events, Settings(transcripts_dir=str(tmp_path), remember_voices=remember), hotkeys=Hotkeys()), events


def test_rename_speaker_in_finished_call_is_remembered_when_enabled(tmp_path, monkeypatch):
    a = base_voices(1)[0]
    c, _ = make_controller(tmp_path, monkeypatch, remember=True)
    c.transcript = Transcript(datetime(2026, 1, 1), "т")
    c.transcript.add(Utterance("Собеседник 1", 0, "р", 3, "system", "Собеседник 1"))
    c.transcript.centroids = {"Собеседник 1": a}
    c.last_file = tmp_path / "x.md"
    assert c.rename_speaker("Собеседник 1", "Аня") == (1, True)
    assert VoiceBook(tmp_path / "voices.json").names == ["Аня"]  # голос ушёл в память
    assert c.known_voices() == ["Аня"]
    assert c.forget_voices() == 1 and c.known_voices() == []


def test_rename_without_memory_enabled_stores_nothing(tmp_path, monkeypatch):
    c, _ = make_controller(tmp_path, monkeypatch, remember=False)
    c.transcript = Transcript(datetime(2026, 1, 1), "т")
    c.transcript.add(Utterance("Собеседник 1", 0, "р", 3, "system", "Собеседник 1"))
    c.transcript.centroids = {"Собеседник 1": base_voices(1)[0]}
    c.last_file = tmp_path / "x.md"
    c.rename_speaker("Собеседник 1", "Аня")
    assert not (tmp_path / "voices.json").exists()


def test_refine_failure_is_reported_and_does_not_break_the_call(tmp_path, monkeypatch):
    from govorilka import controller as controller_module

    c, events = make_controller(tmp_path, monkeypatch)
    monkeypatch.setattr(controller_module, "refine_transcript", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("упало")))
    transcript = Transcript(datetime(2026, 1, 1), "т")
    diarizer = Diarizer(embed=lambda a: a)
    diarizer.history.append(Sample(0.0, base_voices(1)[0], 3.0, 1))
    saved = []
    c._refine(transcript, {"system": diarizer}, {"system": "Собеседник"}, lambda: saved.append(1))
    assert any("уточнить голоса" in e for e in events.errors) and saved == []


# ---------- настоящие голоса (нужны модели) ----------


def _models_present():
    from govorilka import models
    from govorilka.config import DEFAULT_MODEL

    return all(models.is_downloaded(k, n) for k, n in (("asr", DEFAULT_MODEL), ("vad", models.VAD_NAME), ("se", models.SPEAKER_REPO)))


needs_models = pytest.mark.skipif(not _models_present(), reason="модели не скачаны")


def _read(name):
    with wave.open(str(FIXTURES / name)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768


@pytest.fixture(scope="module")
def engines():
    from govorilka.config import DEFAULT_MODEL
    from govorilka.engines import load_engines

    return load_engines(DEFAULT_MODEL, lambda _: None)


def _dialog_file(tmp_path):
    gap = np.zeros(SR, np.float32)
    parts = [_read("speech_ru.wav"), gap, _read("zira1.wav"), gap, _read("irina2.wav"), gap, _read("zira2.wav"), gap]
    path = tmp_path / "dialog.wav"
    with wave.open(str(path), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((np.concatenate(parts) * 32767).astype(np.int16).tobytes())
    return path


def _run_file_job(path, engines, tmp_path):
    from govorilka.config import Settings
    from govorilka.filejob import FileJob

    done = {}
    job = FileJob(path, replace(Settings(), transcripts_dir=str(tmp_path)), engines, lambda e: None, lambda p: None,
                  lambda saved, error: done.update(saved=saved, error=error))
    job.start()
    job.wait()
    assert done["error"] is None
    return job


@needs_models
def test_real_voices_two_people_stay_two_people_after_refinement(engines, tmp_path):
    job = _run_file_job(_dialog_file(tmp_path), engines, tmp_path)
    refine_transcript(job.transcript, {"file": job.diarizer}, {"file": "Спикер"})
    labels = {u.speaker for u in job.transcript.utterances}
    assert labels == {"Спикер 1", "Спикер 2"}


@needs_models
def test_real_voices_refinement_repairs_a_mistake_made_during_recording(engines, tmp_path):
    """Если по ходу записи порог был слишком строгим и один человек получил несколько номеров, после созвона они сливаются."""
    from govorilka.speakers import Diarizer as RealDiarizer

    path = _dialog_file(tmp_path)
    job = _run_file_job(path, engines, tmp_path)
    strict = RealDiarizer(engines.speakers.embed, threshold=0.97)  # почти каждая фраза — «новый человек»
    for sample in job.diarizer.history:
        strict.history.append(replace(sample, label=0))
    transcript = Transcript(datetime(2026, 1, 1), "т")
    for i, u in enumerate(job.transcript.utterances):
        transcript.add(replace(u, speaker=f"Спикер {i + 1}", voice_id=f"Спикер {i + 1}"))  # онлайн: у каждой реплики свой номер
    assert len({u.speaker for u in transcript.utterances}) == len(job.transcript.utterances) > 2
    refine_transcript(transcript, {"file": strict}, {"file": "Спикер"})
    assert len({u.speaker for u in transcript.utterances}) == 2


@needs_models
def test_real_voices_known_person_is_recognized_in_the_next_call(engines, tmp_path):
    first = _run_file_job(_dialog_file(tmp_path), engines, tmp_path)
    refine_transcript(first.transcript, {"file": first.diarizer}, {"file": "Спикер"})
    irina_label = next(u.voice_id for u in first.transcript.utterances if "коллеги" in u.text.lower())
    book = VoiceBook(tmp_path / "voices.json")
    first.transcript.rename_voice(irina_label, "Ирина")
    assert remember_names(first.transcript, book) == 1

    tmp2 = tmp_path / "second"
    tmp2.mkdir()
    second = _run_file_job(_dialog_file(tmp2), engines, tmp2)
    result = refine_transcript(second.transcript, {"file": second.diarizer}, {"file": "Спикер"}, VoiceBook(tmp_path / "voices.json"))
    assert result.recognized == ["Ирина"]
    assert any(u.speaker == "Ирина" and "коллеги" in u.text.lower() for u in second.transcript.utterances)
    assert any(u.speaker.startswith("Спикер") for u in second.transcript.utterances)  # вторая — незнакомая, осталась по номеру


# ---------- пересчёт голосов по ходу записи ----------


def test_stable_numbers_keep_the_number_people_already_saw():
    from govorilka.speakers import stable_numbers

    # пересчёт перенумеровал группы (0 и 1 поменялись местами), а люди видели «2» и «1»
    assert stable_numbers([0, 0, 1, 1, 2], [2, 2, 1, 1, 0]) == [2, 2, 1, 1, 3]
    # группы слились: номер достаётся тому, у кого больше фраз
    assert stable_numbers([0, 0, 0], [1, 1, 2]) == [1, 1, 1]
    # первые фразы: номера с 1 по порядку появления
    assert stable_numbers([1, 0, 1], [0, 0, 0]) == [1, 2, 1]


def test_live_regrouping_fixes_a_person_who_first_looked_new():
    a, b = base_voices(2)
    # первая фраза Ани вышла «странной» (похожа на неё лишь отчасти): по очереди она стала бы отдельным человеком
    vectors = iter([partly_like(a, 1.1), noisy(a), noisy(b), noisy(a), noisy(b), noisy(a)])
    diarizer = Diarizer(embed=lambda audio: next(vectors))
    long = np.zeros(SR * 3, np.float32)
    labels = [diarizer.assign(long, key=float(i)) for i in range(6)]
    final = {s.key: s.label for s in diarizer.history}
    assert len(set(final.values())) == 2  # в итоге двое, а не трое
    assert final[0.0] == final[1.0] == final[3.0] == final[5.0] != final[2.0] == final[4.0]
    assert labels[-1] == final[5.0]


def test_relabel_moves_lines_and_the_name_follows_the_person():
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 2", 1.0, "привет", 2.0, "system", "Собеседник 2"))
    transcript.add(Utterance("Я", 1.5, "здравствуйте", 2.0, "mic", "Я"))
    transcript.add(Utterance("Собеседник 1", 3.0, "это я, Аня", 4.0, "system", "Собеседник 1"))
    transcript.rename_voice("Собеседник 2", "Аня")
    # пересчёт понял: фраза в 1.0 — тот же человек, что и в 3.0
    assert transcript.relabel("system", {1.0: "Собеседник 1"}) == 1
    speakers = [(u.speaker, u.voice_id) for u in transcript.utterances]
    assert speakers == [("Аня", "Собеседник 1"), ("Я", "Я"), ("Аня", "Собеседник 1")]
    assert transcript.aliases == {"Собеседник 1": "Аня"} and transcript.user_named == {"Собеседник 1"}


def test_phrase_processor_passes_regrouped_labels_to_the_transcript():
    from govorilka.pipeline import PhraseProcessor
    from govorilka.segmenter import SegmentEvent

    class Recognizer:
        def transcribe(self, audio, skip_if_busy=False):
            return "текст"

    class Regrouping:
        def assign(self, audio, key=None):
            return 1

        def drain_changes(self):
            return {0.0: 1, 2.0: 3}

    relabels, texts = [], []
    processor = PhraseProcessor(
        "system", "Собеседник", Recognizer(), texts.append, Regrouping(),
        on_relabel=lambda source, labels: relabels.append((source, labels)),
    )
    processor.handle(SegmentEvent("final", np.zeros(SR * 3, np.float32), 5.0))
    assert relabels == [("system", {0.0: "Собеседник 1", 2.0: "Собеседник 3"})]
    assert texts[0].speaker == "Собеседник 1"


def test_stable_numbers_refuse_mismatched_history():
    """Длины обязаны совпадать: раньше zip молча обрезал список, и часть реплик теряла подпись.

    Теперь несовпадение — это ValueError сразу, а не тихо испорченные подписи в готовом транскрипте.
    """
    import pytest

    from govorilka.speakers import stable_numbers

    with pytest.raises(ValueError):
        stable_numbers([0, 0, 1], [1, 1])


def test_refine_result_heard_is_never_shared():
    """«heard» по умолчанию — свой список, а не один на все результаты.

    Раньше в аннотации стоял list, а значением по умолчанию был кортеж: код, дописывающий имена,
    падал бы на нём с AttributeError, а общий список на все результаты подмешивал бы чужие имена.
    """
    from govorilka.refine import RefineResult

    first, second = RefineResult(0, 0, []), RefineResult(0, 0, [])
    first.heard.append("Аня")
    assert second.heard == []


def test_remember_survives_non_string_name(tmp_path):
    # None/число вместо имени раньше роняли AttributeError на strip
    book = VoiceBook(tmp_path / "v.json")
    assert book.remember(None, np.array([1.0, 0.0])) is False
    assert book.remember(123, np.array([1.0, 0.0])) is False
    assert book.names == []


def test_rank_and_match_survive_garbage_vector(tmp_path):
    # строка/число вместо отпечатка раньше роняли английский ValueError из numpy
    book = VoiceBook(tmp_path / "v.json")
    book.remember("Анна", np.array([1.0, 0.0]))
    assert book.rank("мусор") == []
    assert book.match("мусор") is None
    assert book.match(123) is None


def test_refine_survives_none_diarizers():
    # None вместо словаря диаризаторов — пустой результат, а не AttributeError на items
    tr = Transcript(datetime(2026, 12, 19), "t")
    tr.add(Utterance("A", 0, "текст", 2, "system"))
    out = refine_transcript(tr, None, {})
    assert out is not None


def test_cluster_samples_survives_none_vectors():
    # None вместо списка отпечатков — пустой список меток, а не TypeError на len
    assert cluster_samples(None, []) == []


def test_cluster_centroids_skips_none_labels():
    # None-метка в списке роняла сортировку меток; такая фраза просто не получает центроид
    v1 = np.array([1.0, 0.0], dtype=np.float32)
    v2 = np.array([0.0, 1.0], dtype=np.float32)
    out = cluster_centroids([v1, v2], [1.0, 1.0], [0, None])
    assert set(out) == {0}
    assert cluster_centroids([v1], [1.0], [None]) == {}


def test_phrase_processor_ignores_broken_events():
    # событие не от сегментера (None/мусор) — пропускаем, а не падаем на event.start посреди записи
    from govorilka.pipeline import PhraseProcessor

    proc = PhraseProcessor("system", "Гость", object(), lambda e: None)
    proc.handle(None)
    proc.handle(object())


def test_phrase_processor_ignores_events_with_broken_fields():
    # у фразы битый звук/время: пропускаем, а не падаем на len()/сложении посреди записи
    import numpy as np

    from govorilka.pipeline import PhraseProcessor
    from govorilka.segmenter import SegmentEvent

    proc = PhraseProcessor("system", "Гость", object(), lambda e: None)
    proc.handle(SegmentEvent("discard", None, 0.0))
    proc.handle(SegmentEvent("final", 123, 0.0))
    proc.handle(SegmentEvent("final", np.zeros(0, np.float32), "x"))


def test_refine_survives_garbage_inputs():
    # уточнение мусором: пустой результат/ноль сохранённых, а не AttributeError посреди созвона
    from datetime import datetime

    import numpy as np

    from govorilka import refine
    from govorilka.transcript import Transcript

    tr = Transcript(datetime(2026, 12, 19), "тест")
    state = tr.full_state()
    tr.restore((state[0], {"Собеседник 1": "Аня"}, {"Собеседник 1"}, {"Собеседник 1": np.array([1.0, 0.0])}))
    assert refine.remember_names(tr, None) == 0
    assert refine.remember_names(tr, object()) == 0
    assert refine.refine_transcript(tr, 123, {}) == refine.RefineResult(0, 0, [])
    assert refine.refine_transcript(tr, {"system": None}, None) == refine.RefineResult(0, 0, [])
    assert refine.refine_transcript(None, {}, {}) == refine.RefineResult(0, 0, [])


def test_voice_book_survives_garbage_inputs(tmp_path):
    # путь строкой — нормальный случай; совсем мусор — русская ошибка при создании, а не AttributeError в карантине
    import numpy as np

    from govorilka.voices import VoiceBook

    book = VoiceBook(str(tmp_path / "voices.json"))
    vector = np.zeros(4, dtype=np.float32)
    vector[0] = 1.0
    assert book.remember("Аня", vector) is True
    assert book.forget(123) == 0
    assert book.match(None) is None
    assert book.rank(None) == []
    with pytest.raises(ValueError, match="Не указан файл памяти голосов"):
        VoiceBook(None)


def test_refine_survives_garbage_diarizer_bits():
    # образцы с битым временем/короткими фразами None и чужая «память голосов» не роняют уточнение
    from types import SimpleNamespace

    from govorilka.transcript import Transcript, Utterance

    def fresh():
        tr = Transcript(datetime(2026, 12, 19), "тест")
        tr.add(Utterance("Собеседник 1", 0.0, "текст", 2.0, "system", voice_id="v1"))
        return tr

    bad = SimpleNamespace(vector=np.array([1.0, 0.0]), seconds="мусор", key=0.0, label="Собеседник 1")
    diarizer = SimpleNamespace(history=[bad], short=None)
    result = refine_transcript(fresh(), {"system": diarizer}, {"system": 123}, voicebook=123)
    assert result.speakers == 0  # негодный образец отфильтрован — уточнять нечего
    good = SimpleNamespace(vector=np.array([1.0, 0.0]), seconds=2.0, key=0.0, label="Собеседник 1")
    diarizer2 = SimpleNamespace(history=[good], short=None)
    result2 = refine_transcript(fresh(), {"system": diarizer2}, {}, voicebook=123)
    assert result2.speakers == 1  # короткий список None и чужая память голосов уточнению не мешают


def test_diarizer_assign_survives_garbage_audio_and_embed():
    from govorilka.speakers import Diarizer

    long_audio = np.zeros(48000, dtype=np.float32)
    # звука нет вовсе: прежняя подпись, а не TypeError на len
    assert Diarizer(embed=None).assign(None) == 1
    # отпечаток посчитать нечем: подпись прежняя, история не отравлена
    diarizer = Diarizer(embed=None)
    assert diarizer.assign(long_audio) == 1
    assert diarizer.history == []
    # ключ мусором: фраза идёт как без истории, битый ключ в историю не попадает
    keyed = Diarizer(embed=lambda audio: np.array([1.0, 0.0]))
    assert keyed.assign(long_audio, key="мусор") == 1
    assert keyed.history == []


def test_phrase_processor_survives_garbage_callbacks():
    # колбэки мусором: фраза молча отбрасывается, а не TypeError из _report_failure наружу в поток записи
    from govorilka.pipeline import PhraseProcessor
    from govorilka.segmenter import SegmentEvent

    processor = PhraseProcessor(123, None, None, 123, diarizer=object(), on_problem=123, on_relabel="x")
    processor.handle(SegmentEvent("final", np.zeros(480, dtype=np.float32), 0.0))


def test_source_pipeline_ctor_survives_garbage_processor():
    # процессор мусором: поток назван нейтрально, конструктор не падает на processor.source
    from govorilka.pipeline import SourcePipeline

    pipe = SourcePipeline(None, None, "x", on_level=123)
    assert pipe._thread.name == "pipeline-?"  # noqa: SLF001 — имя потока видно в логах


def test_source_pipeline_process_survives_garbage_chunks():
    # кусок мусором: тихо пропущен, а не AttributeError на chunk.samples в потоке источника
    from govorilka.pipeline import PhraseProcessor, SourcePipeline

    processor = PhraseProcessor("mic", "Я", object(), lambda e: None)
    pipe = SourcePipeline(processor, None, 0.0)
    pipe._process(None)
    pipe._process("строка")
    pipe._process(object())


def test_speaker_unit_survives_garbage_vector():
    # отпечаток строкой: пустой вектор, а не английский ValueError из numpy
    from govorilka.speakers import _unit

    assert _unit("x").size == 0
    assert _unit(None).tolist() == [0.0]


def test_is_echo_survives_garbage_utterances():
    # реплика с битыми полями и мусор в остальных: эха нет, а не TypeError на сравнениях времени
    from govorilka.echo import is_echo
    from govorilka.transcript import Utterance

    assert is_echo(Utterance("Я", "x", "текст", None, "mic"), [None, 123, "строка"]) is False


def test_diarizer_regroups_are_throttled_on_long_calls(monkeypatch):
    # аудит A-05: полная перегруппировка всех фраз не на каждой длинной реплике —
    # на длинном созвоне это стоило секунд на фразу; между пересчётами — ближайший центроид
    from govorilka import speakers

    monkeypatch.setattr(speakers, "REGROUP_ALWAYS_UNTIL", 4)
    monkeypatch.setattr(speakers, "REGROUP_EVERY", 8)
    a = np.array([1.0, 0, 0, 0], dtype=np.float32)
    b = np.array([0, 1.0, 0, 0], dtype=np.float32)
    vectors = iter([a, b] * 30)
    diarizer = Diarizer(embed=lambda _audio: next(vectors))
    calls = 0
    original = diarizer._regroup

    def counting():
        nonlocal calls
        calls += 1
        original()

    diarizer._regroup = counting  # type: ignore[method-assign]
    long = np.zeros(SR * 2, dtype=np.float32)
    for i in range(60):
        diarizer.assign(long, key=float(i))
    assert calls < 20  # без троттлинга было бы 60 полных пересчётов
    diarizer.flush()
    labels = {sample.key: sample.label for sample in diarizer.history}
    a_labels = {labels[float(i)] for i in range(0, 60, 2)}
    b_labels = {labels[float(i)] for i in range(1, 60, 2)}
    assert len(a_labels) == 1 and len(b_labels) == 1 and a_labels != b_labels
