"""Запись экрана: кадры → mp4 рекордером, синхронизация с транскриптом, Qt-источник (фаза 1)."""

import threading
import time

import pytest

from govorilka.screenrec import (
    Frame,
    QtScreenSource,
    RecordingInfo,
    ScreenError,
    ScreenRecorder,
    read_sidecar,
    sidecar_path,
    video_path_for,
    write_sidecar,
)


def solid_frame(width=64, height=48, value=120, taken_at=1000.0):
    rgb = bytes([value]) * (width * height * 3)
    return Frame(rgb=rgb, width=width, height=height, taken_at=taken_at)


class FakeSource:
    """Источник кадров из списка: толкает в рекордер из своего потока, как настоящий."""

    def __init__(self, frames, delay=0.0):
        self._frames = list(frames)
        self._delay = delay
        self._thread = None

    def start(self, on_frame):
        def push():
            for frame in self._frames:
                on_frame(frame)
                if self._delay:
                    time.sleep(self._delay)

        self._thread = threading.Thread(target=push, daemon=True)
        self._thread.start()

    def stop(self):
        if self._thread is not None:
            self._thread.join(timeout=5)


def test_recorder_writes_mp4_readable_by_av_and_counts_sync_offset(tmp_path):
    base = 1000.0
    frames = [solid_frame(value=40 + i * 20, taken_at=base + i * 0.2) for i in range(8)]
    recorder = ScreenRecorder(FakeSource(frames), tmp_path / "call.mp4", session_t0=base - 1.5, fps=5)
    recorder.start()
    info = recorder.stop()
    assert info.frames_written == 8
    assert info.width == 64 and info.height == 48
    assert info.offset_s == pytest.approx(1.5)  # видео началось на 1.5 с позже звука
    assert info.video_time(10.0) == pytest.approx(11.5)
    assert info.utterance_time(11.5) == pytest.approx(10.0)
    assert info.video_time("мусор") == pytest.approx(1.5)  # мусор → время 0, видео-время = offset

    av = pytest.importorskip("av")
    with av.open(str(info.path)) as container:
        stream = container.streams.video[0]
        assert stream.codec_context.name == "h264"
        decoded = sum(1 for _ in container.decode(video=0))
    assert decoded == 8


def test_recorder_drops_garbage_frames_and_crops_odd_sizes(tmp_path):
    good = solid_frame(width=63, height=47, taken_at=1000.0)
    bad = Frame(rgb=b"x", width=64, height=48, taken_at=1000.1)  # длина не сходится с размером
    source = FakeSource([bad, good, solid_frame(width=63, height=47, value=200, taken_at=1000.2)])
    recorder = ScreenRecorder(source, tmp_path / "odd.mp4", fps=5)
    recorder.start()
    info = recorder.stop()
    assert info.frames_dropped >= 1
    assert info.frames_written == 2
    assert (info.width, info.height) == (62, 46)  # h264 хочет чётные стороны


def test_recorder_errors_are_russian_screen_errors(tmp_path):
    empty = ScreenRecorder(FakeSource([]), tmp_path / "none.mp4")
    empty.start()
    with pytest.raises(ScreenError, match="ни одного кадра"):
        empty.stop()
    with pytest.raises(ScreenError, match="не начата"):
        ScreenRecorder(FakeSource([]), tmp_path / "x.mp4").stop()
    with pytest.raises(ScreenError, match="файл"):
        ScreenRecorder(FakeSource([]), 123)
    with pytest.raises(ScreenError, match="источник"):
        ScreenRecorder(object(), tmp_path / "x.mp4")


def test_recorder_second_start_is_ignored(tmp_path):
    frames = [solid_frame(taken_at=2000.0 + i * 0.2) for i in range(3)]
    recorder = ScreenRecorder(FakeSource(frames), tmp_path / "twice.mp4", fps=5)
    recorder.start()
    recorder.start()  # не RuntimeError и не вторая запись поверх: поток кодирования один
    info = recorder.stop()
    assert info.frames_written == 3


def test_sidecar_roundtrip_and_garbage(tmp_path):
    transcript = tmp_path / "2026-12-19_10-00.md"
    info = RecordingInfo(
        path=tmp_path / "2026-12-19_10-00.mp4", width=1920, height=1080, fps=5,
        frames_written=120, frames_dropped=2, started_at=1766131200.0, offset_s=0.42,
    )
    written = write_sidecar(transcript, info)
    assert written == sidecar_path(transcript)
    assert video_path_for(transcript) == tmp_path / "2026-12-19_10-00.mp4"
    back = read_sidecar(transcript)
    assert back is not None
    assert back.path == info.path and back.offset_s == pytest.approx(0.42)
    assert back.width == 1920 and back.frames_written == 120

    assert read_sidecar(tmp_path / "нет-такого.md") is None
    broken = tmp_path / "битый.md"
    broken.write_text("{не json", encoding="utf-8")
    sidecar_path(broken).write_text("{не json", encoding="utf-8")
    assert read_sidecar(broken) is None
    evil = tmp_path / "evil.md"
    sidecar_path(evil).write_text('{"video": "../evil.mp4", "offset_s": 1}', encoding="utf-8")
    assert read_sidecar(evil) is None  # имя с папками наружу — не наш файл


def test_qt_source_grabs_frames_from_fake_screen(qapp):
    from PySide6.QtGui import QColor, QImage

    class FakeScreen:
        def grabWindow(self, _window):  # noqa: N802 — повторяет API QScreen
            image = QImage(32, 24, QImage.Format.Format_RGB888)
            image.fill(QColor("#336699"))
            return image

    frames = []
    source = QtScreenSource(fps=50, screen=FakeScreen())
    source.start(frames.append)
    try:
        end = time.monotonic() + 2.0
        while time.monotonic() < end and len(frames) < 3:
            qapp.processEvents()
            time.sleep(0.01)
    finally:
        source.stop()
        qapp.processEvents()
    assert len(frames) >= 2
    first = frames[0]
    assert (first.width, first.height) == (32, 24)
    assert len(first.rgb) == 32 * 24 * 3


class ManualSource:
    """Источник, который толкает кадры по команде теста: пауза проверяется детерминированно."""

    def __init__(self):
        self._on_frame = None

    def start(self, on_frame):
        self._on_frame = on_frame

    def stop(self):
        pass

    def push(self, frame):
        self._on_frame(frame)


def test_recorder_pause_drops_frames_but_keeps_timeline(tmp_path):
    source = ManualSource()
    recorder = ScreenRecorder(source, tmp_path / "pause.mp4", fps=5)
    recorder.start()
    source.push(solid_frame(taken_at=1000.0))
    recorder.set_paused(True)
    source.push(solid_frame(taken_at=1005.0))  # в паузе кадр не пишется и не считается потерянным
    recorder.set_paused(False)
    source.push(solid_frame(taken_at=1010.0))
    info = recorder.stop()
    assert info.frames_written == 2
    assert info.frames_dropped == 0


def test_qt_source_without_application_is_russian_error():
    from PySide6.QtGui import QGuiApplication

    if QGuiApplication.instance() is not None:
        pytest.skip("приложение Qt уже запущено в этом процессе")
    with pytest.raises(ScreenError, match="Нет доступа к экрану"):
        QtScreenSource().start(lambda frame: None)
