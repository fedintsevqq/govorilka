"""Этап 3: экспорт субтитров .srt/.vtt из реплик записи."""
from __future__ import annotations

import re

from govorilka import exporters
from govorilka.config import SOURCE_MIC, SOURCE_SYSTEM
from govorilka.transcript import SOURCE_MARK, Utterance


def utt(speaker, start, text, end, source=SOURCE_SYSTEM):
    return Utterance(speaker, start, text, end, source)


def test_srt_structure():
    srt = exporters.to_srt([
        utt("Анна", 0.0, "Привет всем", 2.5),
        utt("Я", 3.0, "Добрый день", 5.25, SOURCE_MIC),
    ])
    assert srt.startswith("1\n00:00:00,000 --> 00:00:02,500\n[Анна]: Привет всем\n")
    assert "\n2\n00:00:03,000 --> 00:00:05,250\n[Я]: Добрый день\n" in srt
    assert srt.endswith("\n")


def test_vtt_structure():
    vtt = exporters.to_vtt([utt("Анна", 61.5, "Минута спустя", 63.0)])
    assert vtt.startswith("WEBVTT\n\n")
    assert "00:01:01.500 --> 00:01:03.000" in vtt
    assert "[Анна]: Минута спустя" in vtt


def test_timestamp_hours():
    srt = exporters.to_srt([utt("Я", 3723.25, "Час спустя", 3725.0)])
    assert "01:02:03,250 --> 01:02:05,000" in srt


def test_long_utterance_split_with_proportional_times():
    long_text = " ".join(["слово"] * 60)  # ~360 символов
    srt = exporters.to_srt([utt("Анна", 10.0, long_text, 22.0)])
    blocks = [b for b in srt.strip().split("\n\n") if b.strip()]
    assert len(blocks) >= 3
    times = []
    for block in blocks:
        lines = block.splitlines()
        assert lines[0].isdigit()
        m = re.match(r"(\d{2}):(\d{2}):(\d{2}),(\d{3}) --> (\d{2}):(\d{2}):(\d{2}),(\d{3})", lines[1])
        assert m, lines[1]
        start = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3)) + int(m.group(4)) / 1000
        end = int(m.group(5)) * 3600 + int(m.group(6)) * 60 + int(m.group(7)) + int(m.group(8)) / 1000
        times.append((start, end))
        assert len(lines[2]) <= 110  # префикс спикера + кусок текста не длиннее с запасом
    assert times[0][0] == 10.0 and times[-1][1] == 22.0  # границы реплики сохранены
    assert all(times[i][1] <= times[i + 1][0] + 1e-9 for i in range(len(times) - 1))  # монотонно
    joined = " ".join(" ".join(b.splitlines()[2:]).replace("[Анна]: ", "") for b in blocks)
    assert joined == long_text  # весь текст на месте, ничего не потерялось


def test_marks_and_notes_skipped():
    srt = exporters.to_srt([
        utt("Анна", 0.0, "Реплика", 1.0),
        Utterance("", 2.0, "Отметка про баг", 2.0, SOURCE_MARK),
        utt("Я", 3.0, "Ещё реплика", 4.0, SOURCE_MIC),
    ])
    assert "Отметка про баг" not in srt
    assert srt.count("-->") == 2


def test_garbage_and_empty():
    assert exporters.to_srt([]) == ""
    assert exporters.to_vtt(None) == "WEBVTT\n"
    assert exporters.to_srt([None, "строка"]) == ""
    # конец раньше начала / неизвестен — блок всё равно на разумное время
    srt = exporters.to_srt([utt("Я", 5.0, "Фраза", -1.0)])
    assert "00:00:05,000 -->" in srt


def test_no_speaker_no_prefix():
    srt = exporters.to_srt([utt("", 0.0, "Без имени", 1.0)])
    assert "Без имени" in srt and "[]:" not in srt
