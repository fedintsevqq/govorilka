import numpy as np

from govorilka.segmenter import Segmenter, SegmenterParams

SR = 16_000


def tone(seconds: float, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


def silence(seconds: float) -> np.ndarray:
    return np.zeros(int(SR * seconds), dtype=np.float32)


def feed_in_chunks(seg: Segmenter, audio: np.ndarray, chunk_s: float = 0.1):
    events = []
    step = int(SR * chunk_s)
    for i in range(0, len(audio), step):
        events.extend(seg.feed(audio[i : i + step], i / SR))
    return events


def test_silence_produces_no_events():
    events = feed_in_chunks(Segmenter(), silence(3))
    assert events == []


def test_phrase_then_pause_gives_one_final_with_start_time():
    audio = np.concatenate([silence(1.0), tone(1.5), silence(1.0)])
    events = feed_in_chunks(Segmenter(), audio)
    finals = [e for e in events if e.kind == "final"]
    assert len(finals) == 1
    # старт с учётом preroll 0.3 с
    assert 0.6 <= finals[0].start <= 1.0
    assert len(finals[0].audio) / SR >= 1.5


def test_partials_emitted_during_long_phrase():
    audio = np.concatenate([tone(3.0), silence(1.0)])
    events = feed_in_chunks(Segmenter(), audio)
    partials = [e for e in events if e.kind == "partial"]
    assert len(partials) >= 2
    assert events[-1].kind == "final"


def test_short_click_is_discarded():
    audio = np.concatenate([silence(0.5), tone(0.06), silence(1.0)])
    events = feed_in_chunks(Segmenter(), audio)
    assert [e.kind for e in events] == ["discard"]


def test_long_speech_is_split_at_max_length():
    params = SegmenterParams(max_segment_s=2.0, partial_every_s=100)
    audio = np.concatenate([tone(5.0), silence(1.0)])
    events = feed_in_chunks(Segmenter(params), audio)
    finals = [e for e in events if e.kind == "final"]
    assert len(finals) == 3
    assert all(len(e.audio) / SR <= 2.05 for e in finals)
    assert finals[1].start > finals[0].start


def test_flush_closes_open_phrase():
    seg = Segmenter()
    feed_in_chunks(seg, tone(1.0))
    events = seg.flush()
    assert [e.kind for e in events] == ["final"]
    assert seg.flush() == []


def test_feed_survives_garbage_inputs():
    # None/список вместо сэмплов и мусорное время раньше роняли AttributeError/TypeError в потоке звука
    seg = Segmenter()
    assert seg.feed(None, 0.0) == []
    assert isinstance(seg.feed([0.0] * 1600, 0.0), list)
    assert isinstance(seg.feed(np.zeros(1600, dtype=np.float32), None), list)
    assert isinstance(seg.feed(np.zeros((10, 10), dtype=np.float32), "x"), list)


def test_feed_survives_garbage_samples():
    # звук не массивом (строка/словарь): пустой кусок, а не ValueError/TypeError из преобразования в float32
    segmenter = Segmenter()
    assert segmenter.feed("мусор", 0.0) == []
    assert segmenter.feed({"a": 1}, 0.0) == []
    assert segmenter.feed(None, None) == []
    assert segmenter.feed(np.zeros(480, dtype=np.float32), "x") == []


def test_segmenter_ctor_survives_garbage_parts():
    from govorilka.segmenter import Segmenter

    # детектор/параметры/частота мусором: рабочие умолчания, а не падения в конструкторе
    seg = Segmenter(detector=123, params=123, sample_rate="x")
    assert seg.feed(np.zeros(480, dtype=np.float32), 0.0) == []


def test_segmenter_survives_garbage_param_fields():
    # числовые поля параметров мусором: умолчания, а не TypeError на сравнениях в потоке фраз
    from govorilka.segmenter import Segmenter, SegmenterParams

    seg = Segmenter(params=SegmenterParams(silence_end_s="x", max_segment_s=None,
                                           partial_every_s="y", min_speech_s=[], cut_search_s="z"))
    loud = (np.random.default_rng(1).standard_normal(480) * 0.5).astype(np.float32)
    events = []
    for i in range(100):  # 3 секунды громкого звука (кадр 30 мс)
        events += seg.feed(loud, i * 0.03)
    events += seg.feed(np.zeros(480, dtype=np.float32), 3.0)
    events += seg.flush()
    assert isinstance(events, list)


def test_segmenter_does_not_carry_preroll_across_long_gap():
    # аудит B-02: кусочки пришли после длинного разрыва (тишина WASAPI, смена устройства):
    # preroll от до разрыва не должен сдвигать старт фразы назад и подмешиваться в её звук
    seg = Segmenter()
    assert seg.feed(silence(1.0), 0.0) == []
    events = seg.feed(tone(1.0), 100.0)
    events += seg.feed(silence(1.0), 101.0)
    finals = [e for e in events if e.kind == "final"]
    assert finals
    assert finals[0].start >= 99.9
    # и в самом звуке нет чужой тишины до разрыва (был баг: фраза начиналась с 0.3 с молчания)
    assert abs(finals[0].audio[:1600]).max() > 0.1


def test_segmenter_flushes_phrase_before_long_gap():
    # аудит B-02: фраза, оборванная долгим разрывом, закрывается до разрыва, а не склеивается с речью после
    seg = Segmenter()
    seg.feed(tone(1.0), 0.0)
    events = seg.feed(tone(1.0), 50.0)
    events += seg.feed(silence(1.0), 51.0)
    finals = [e for e in events if e.kind == "final"]
    assert len(finals) == 2
    assert abs(finals[1].start - 50.0) < 0.35
