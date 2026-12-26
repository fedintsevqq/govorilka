"""Стресс-тест записи: файл-замена микрофона реально кормит запись — без моделей и без звука."""

import importlib.util
import time
from pathlib import Path

import numpy as np

from govorilka import session as session_module
from govorilka.config import Settings

ROOT = Path(__file__).resolve().parents[1]


def _load_tool():
    spec = importlib.util.spec_from_file_location("stress_recording", ROOT / "tools" / "stress_recording.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _EnergyDetector:
    """Речь там, где есть звук: сегментация идёт по настоящим паузам файла."""

    frame_size = 480

    def is_speech(self, frame):
        return bool(np.abs(frame).max() > 0.01)


class _StubRecognizer:
    def transcribe(self, audio, skip_if_busy=False):
        return "стресс реплика"


def _engines():
    return type(
        "E",
        (),
        {
            "recognizer": _StubRecognizer(),
            "vad": type("V", (), {"detector": lambda self: _EnergyDetector()})(),
            "speakers": type("S", (), {"embed": lambda self, audio: audio})(),
        },
    )()


def test_loop_capture_feeds_chunks_in_order():
    import queue as queue_module

    tool = _load_tool()
    chunks = tool._load_chunks(ROOT / "tests" / "fixtures" / "speech_ru.wav")
    assert len(chunks) > 10
    assert chunks[0].shape == (int(16_000 * 0.1),)

    out = queue_module.Queue()
    tool._FakeAudioSystem.chunks = chunks
    tool._FakeAudioSystem.speed = 100.0
    tool._FakeAudioSystem.base_t = time.monotonic()
    audio = tool._FakeAudioSystem()
    capture = audio.open_capture(audio.default_mic(), out)
    try:
        first = out.get(timeout=2)
        second = out.get(timeout=2)
        assert second.t > first.t
        assert first.samples.dtype == np.float32 and first.samples.shape == (1600,)  # настоящий кусок из файла
    finally:
        capture.stop()
    assert not capture.is_alive()


def test_stress_session_records_text_from_the_fake_microphone(monkeypatch, tmp_path):
    tool = _load_tool()
    tool._FakeAudioSystem.chunks = tool._load_chunks(ROOT / "tests" / "fixtures" / "speech_ru.wav")
    tool._FakeAudioSystem.speed = 30.0
    tool._FakeAudioSystem.base_t = time.monotonic()
    monkeypatch.setattr(session_module, "AudioSystem", tool._FakeAudioSystem)
    monkeypatch.setattr(session_module, "WATCH_EVERY_S", 3600)  # сторож устройств проверяем вручную

    finals = []

    def on_text(event):
        if event.kind == "final" and event.text.strip():
            finals.append(event.text)

    settings = Settings(transcripts_dir=str(tmp_path), echo_filter=False, split_speakers=False)
    session = session_module.Session(settings, _engines(), "стресс", on_text, lambda *_: None)
    session.start()
    end = time.monotonic() + 15
    try:
        while time.monotonic() < end and len(finals) < 2:
            time.sleep(0.05)
    finally:
        path = session.stop()

    assert len(finals) >= 2, "запись из файла не дала ни двух реплик"
    assert path is not None and path.exists() and path.stat().st_size > 0
    assert "стресс реплика" in path.read_text(encoding="utf-8").lower()
