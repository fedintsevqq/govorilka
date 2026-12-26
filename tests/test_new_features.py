from types import SimpleNamespace

import numpy as np
import pytest

from govorilka.models import format_progress
from govorilka.segmenter import Segmenter, SegmenterParams
from govorilka.speakers import Diarizer
from govorilka.transcript import Utterance

SR = 16_000


def tone(seconds: float, amp: float = 0.2) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32)


# ---------- разрез длинной фразы ----------


def test_long_phrase_is_cut_at_quiet_dip_not_at_hard_limit():
    params = SegmenterParams(max_segment_s=5.0, cut_search_s=2.0, partial_every_s=100)
    # 4 с речи, провал громкости 0.1 с (но ещё «речь» для детектора), потом снова речь
    audio = np.concatenate([tone(4.0), tone(0.1, amp=0.03), tone(3.0), np.zeros(SR, dtype=np.float32)])
    events = [e for e in _feed(Segmenter(params), audio) if e.kind == "final"]
    first_len = len(events[0].audio) / SR
    assert 4.0 <= first_len <= 4.15  # разрез в провале, а не на 5-й секунде
    assert abs(events[1].start - first_len) < 0.05


def _feed(seg, audio):
    out = []
    for i in range(0, len(audio), 1600):
        out.extend(seg.feed(audio[i : i + 1600], i / SR))
    return out


# ---------- голоса ----------


def test_diarizer_groups_similar_voices_and_opens_new_ones():
    a, b = np.zeros(4, dtype=np.float32), np.zeros(4, dtype=np.float32)
    a[0], b[1] = 1, 1
    voices = iter([a, a + 0.1, b, a])
    diarizer = Diarizer(embed=lambda _: next(voices))
    long = np.zeros(SR * 2, dtype=np.float32)
    assert [diarizer.assign(long) for _ in range(4)] == [1, 1, 2, 1]


def test_short_phrase_keeps_previous_speaker_without_embedding():
    diarizer = Diarizer(embed=lambda _: pytest.fail("короткую фразу не надо сравнивать"))
    diarizer.last = 3
    assert diarizer.assign(np.zeros(SR // 2, dtype=np.float32)) == 3


# ---------- прогресс скачивания ----------


def test_download_progress_text():
    mb = 1024 * 1024
    assert format_progress("модель", 425 * mb, 850 * mb) == "Скачиваю модель: 425 из 850 МБ (50%)"
    assert format_progress("модель", 12 * mb, None) == "Скачиваю модель: 12 МБ…"


def test_partials_get_rarer_on_long_phrases():
    """Черновик распознаёт фразу целиком, поэтому на длинной фразе его частота падает: работы в 2 с лишним раза меньше."""

    def partial_seconds(params):
        events = _feed(Segmenter(params), np.concatenate([tone(20.0), np.zeros(SR, dtype=np.float32)]))
        return sum(len(e.audio) for e in events if e.kind == "partial") / SR

    before = partial_seconds(SegmenterParams(partial_growth=0.0))  # как было: черновик каждую секунду
    after = partial_seconds(SegmenterParams())
    print(f"черновики на 20 с речи: было {before:.0f} с звука, стало {after:.0f} с")
    assert after < before / 2
    events = _feed(Segmenter(), tone(3.0))
    assert sum(e.kind == "partial" for e in events) >= 2  # короткие фразы по-прежнему обновляются каждую секунду


def test_new_lines_of_a_named_speaker_come_with_the_name():
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 1", 1.0, "привет", 2.0, "system", "Собеседник 1"))
    transcript.rename_voice("Собеседник 1", "Аня")
    transcript.add(Utterance("Собеседник 1", 5.0, "как дела", 6.0, "system", "Собеседник 1"))
    transcript.add(Utterance("Собеседник 2", 7.0, "норм", 8.0, "system", "Собеседник 2"))
    assert [u.speaker for u in transcript.utterances] == ["Аня", "Аня", "Собеседник 2"]
    assert all(u.voice_id for u in transcript.utterances)  # ярлык голоса не теряется: по нему работает уточнение
    assert transcript.display_name("Собеседник 1") == "Аня"
    assert transcript.display_name("Собеседник 2") == "Собеседник 2"


def test_unfinished_phrase_of_a_named_speaker_shows_the_name():
    from govorilka.pipeline import TextEvent
    from govorilka.qt.models import SpeakerColors, build_rows

    partial = TextEvent("system", "Собеседник 1", "partial", "давайте", 3, 4)
    rows = build_rows([], [partial], SpeakerColors(), {"Собеседник 1": "Аня"}.get)
    assert rows[0].speaker == "Аня" and rows[0].voice_id == "Собеседник 1"


def test_row_line_survives_garbage_row():
    # строка ленты мусором: пустой текст (или заданный текст), а не AttributeError на kind/text
    from govorilka.qt.models import row_line

    assert row_line(123) == ""
    assert row_line(None, "текст") == "текст"


def test_features_render_and_platform_survive_garbage():
    # возможность мусором: пустой словарь/список, а не AttributeError/TypeError всего окна новинок
    from govorilka import features

    empty = {"key": "", "since": "", "icon": "", "title": "", "body": ""}
    assert features.render(None, "h", "d", True) == empty
    assert features.render("мусор", "h", "d", True) == empty
    assert features.for_platform(None, True) == []
    assert features.for_platform(123, True) == []
    assert features.for_platform([object()], True) == []
    assert features.new_since(None)  # версия не числом — все возможности, без падения
