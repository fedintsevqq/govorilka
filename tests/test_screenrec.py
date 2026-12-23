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


def test_list_screens_enumerates_platform_screens(qapp):
    # M1 шаг 4: пикер источника перечисляет экраны платформы; в offscreen есть хотя бы один
    from govorilka.screenrec import list_screens

    screens = list_screens()
    assert screens
    assert screens[0].size().width() > 0 and screens[0].size().height() > 0


def test_qt_source_without_application_is_russian_error():
    from PySide6.QtGui import QGuiApplication

    if QGuiApplication.instance() is not None:
        pytest.skip("приложение Qt уже запущено в этом процессе")
    with pytest.raises(ScreenError, match="Нет доступа к экрану"):
        QtScreenSource().start(lambda frame: None)


def _decoded_audio(path):
    """(частота, время первого сэмпла, моно-сэмплы) звуковой дорожки mp4; дорожки нет — (0, 0.0, пусто)."""
    import numpy as np

    av = pytest.importorskip("av")
    with av.open(str(path)) as container:
        streams = [stream for stream in container.streams if stream.type == "audio"]
        if not streams:
            return 0, 0.0, np.empty(0, dtype=np.float32)
        stream = streams[0]
        rate = stream.codec_context.sample_rate
        start_s = float(stream.start_time * stream.time_base) if stream.start_time is not None else 0.0
        parts = [frame.to_ndarray().astype("float32", copy=False).reshape(-1) for frame in container.decode(audio=0)]
    samples = np.concatenate(parts) if parts else np.empty(0, dtype=np.float32)
    return rate, start_s, samples


def _audio_chunks(start, stop, amp, base=1000.0, rate=16000, step=0.1):
    """[(samples, taken_at)] долей секунды от base+start до base+stop кусками по step секунд."""
    import numpy as np

    size = int(rate * step)
    out, moment = [], round(start, 6)
    while moment < stop - 1e-9:
        out.append((np.full(size, amp, dtype=np.float32), base + moment))
        moment = round(moment + step, 6)
    return out


def _feed(recorder, chunks):
    for samples, taken_at in chunks:
        recorder.feed_audio(samples, taken_at)


def test_recorder_muxes_audio_in_sync_with_video(tmp_path):
    # M1 шаг 1 (AC-6.1/AC-6.2): аудио и видео от одного нуля (session_t0), всплеск звука в файле
    # оказывается в том же месте шкалы, что и в момент записи, с расхождением не больше 0,5 с
    import numpy as np

    zero = 1000.0
    source = ManualSource()
    recorder = ScreenRecorder(source, tmp_path / "sync.mp4", session_t0=zero, fps=5, with_audio=True)
    recorder.start()
    _feed(recorder, _audio_chunks(0.0, 1.4, 0.0, base=zero))          # тишина до всплеска — ещё до первого кадра
    for i in range(16):                                                # кадры с zero+0.4 каждые 0.2 с
        source.push(solid_frame(taken_at=zero + 0.4 + i * 0.2))
    _feed(recorder, _audio_chunks(1.4, 1.6, 0.8, base=zero))          # всплеск на [1.4, 1.6] от нуля сессии
    _feed(recorder, _audio_chunks(1.6, 3.4, 0.0, base=zero))
    info = recorder.stop()

    assert info.has_audio
    rate, start_s, samples = _decoded_audio(info.path)
    assert rate == 16000 and len(samples) > 16000
    loud = np.flatnonzero(np.abs(samples) > 0.3)
    assert len(loud)
    onset = start_s + loud[0] / rate
    assert abs(onset - 1.4) <= 0.5  # AC-6.2: аудио/видео расходятся не больше чем на полсекунды


def test_recorder_mixes_audio_sources_and_keeps_single_source(tmp_path):
    # M1 шаг 1 (AC-6.1): микрофон + звук компьютера в одной дорожке суммируются (с клиппингом),
    # один источник — только он
    import numpy as np

    def record(feeds, name):
        source = ManualSource()
        recorder = ScreenRecorder(source, tmp_path / name, session_t0=1000.0, fps=5, with_audio=True)
        recorder.start()
        for chunk_set in feeds:
            _feed(recorder, chunk_set)
        for i in range(6):
            source.push(solid_frame(taken_at=1000.0 + i * 0.2))
        info = recorder.stop()
        _, _, samples = _decoded_audio(info.path)
        mid = samples[1600:16000]  # середина секунды после нуля: установившийся уровень
        return float(np.sqrt(np.mean(mid * mid))) if len(mid) else 0.0

    both = record([_audio_chunks(0.0, 1.0, 0.6), _audio_chunks(0.0, 1.0, 0.6)], "both.mp4")
    only = record([_audio_chunks(0.0, 1.0, 0.6)], "only.mp4")
    assert both > 0.85          # 0.6 + 0.6 с клиппингом у единицы — громче любого одного источника
    assert 0.4 < only < 0.8     # один источник — его уровень как есть (AAC-артефакты учтены запасом)


def test_recorder_without_audio_writes_valid_video_only(tmp_path):
    # M1 шаг 1 (AC-6.3): аудио не подавали — файл валиден и звуковой дорожки нет, а не битый AAC
    source = ManualSource()
    recorder = ScreenRecorder(source, tmp_path / "silent.mp4", session_t0=1000.0, fps=5)
    recorder.start()
    for i in range(4):
        source.push(solid_frame(taken_at=1000.0 + i * 0.2))
    info = recorder.stop()
    assert not info.has_audio
    _, _, samples = _decoded_audio(info.path)
    assert len(samples) == 0


def test_recorder_survives_garbage_audio(tmp_path):
    # M1 шаг 1: аудио мусором (None, строка, стерео, пусто, время мусором) — рекордер не падает,
    # видео пишется как раньше; громкие значения за пределами [-1, 1] режутся клиппингом
    import numpy as np

    source = ManualSource()
    recorder = ScreenRecorder(source, tmp_path / "garbage.mp4", session_t0=1000.0, fps=5, with_audio=True)
    recorder.start()
    source.push(solid_frame(taken_at=1000.0))
    recorder.feed_audio(None, None)
    recorder.feed_audio("шум", "когда-нибудь")
    recorder.feed_audio(np.zeros((2, 1600), dtype=np.float32), 1000.0)   # не моно — отброс
    recorder.feed_audio(np.empty(0, dtype=np.float32), 1000.0)
    recorder.feed_audio(np.full(16000, 5.0, dtype=np.float32), 1000.1)    # клиппинг в единицу
    source.push(solid_frame(taken_at=1000.2))
    info = recorder.stop()
    assert info.frames_written == 2
    _, _, samples = _decoded_audio(info.path)
    assert len(samples) > 8000 and float(np.max(np.abs(samples))) <= 1.05


def test_recorder_thins_frames_to_target_fps(tmp_path):
    # M1 шаг 2 (AC-5.1): источник шлёт кадры чаще заданного fps — рекордер прореживает до целевого,
    # по реальному числу записанных кадров это видно
    source = ManualSource()
    recorder = ScreenRecorder(source, tmp_path / "thin.mp4", session_t0=1000.0, fps=5)
    recorder.start()
    for i in range(20):  # 20 fps на входе в течение секунды
        source.push(solid_frame(taken_at=1000.0 + i * 0.05))
    info = recorder.stop()
    assert 4 <= info.frames_written <= 6  # ~5 кадров за секунду, а не все 20

    av = pytest.importorskip("av")
    with av.open(str(info.path)) as container:
        assert sum(1 for _ in container.decode(video=0)) == info.frames_written


def test_recorder_downscales_to_resolution_cap(tmp_path):
    # M1 шаг 2 (AC-5.1): потолок 720p — видео и метаданные честно 1280x720; native не трогает размер
    big = solid_frame(width=1920, height=1080, taken_at=1000.0)
    cap_source = ManualSource()
    capped = ScreenRecorder(cap_source, tmp_path / "cap.mp4", session_t0=1000.0, fps=5, resolution="720")
    capped.start()
    cap_source.push(big)
    capped_info = capped.stop()
    assert (capped_info.width, capped_info.height) == (1280, 720)

    full_source = ManualSource()
    full = ScreenRecorder(full_source, tmp_path / "full.mp4", session_t0=1000.0, fps=5, resolution="native")
    full.start()
    full_source.push(big)
    full_info = full.stop()
    assert (full_info.width, full_info.height) == (1920, 1080)


def test_quality_helpers_sanitize_and_preset():
    # M1 шаг 2 (AC-5.2): санитайзеры fps/разрешения и авто-пресет слабого железа на фейковых входах
    from govorilka.screenrec import auto_preset, sanitize_fps, sanitize_resolution, target_size

    assert sanitize_fps(30) == 30 and sanitize_fps(15) == 15 and sanitize_fps(5) == 5
    assert sanitize_fps("мусор") == 30 and sanitize_fps(None) == 30 and sanitize_fps(True) == 30
    assert sanitize_fps(7) == 5 and sanitize_fps(24) == 30 and sanitize_fps(0) == 30
    assert sanitize_resolution("720") == "720" and sanitize_resolution(1080) == "1080"
    assert sanitize_resolution("4k") == "native" and sanitize_resolution(None) == "native"

    assert target_size(1920, 1080, "720") == (1280, 720)
    assert target_size(1280, 720, "1080") == (1280, 720)  # вверх не растягиваем
    assert target_size(2560, 1440, "1080") == (1920, 1080)
    assert target_size(1919, 1079, "native") == (1918, 1078)  # h264: чётные стороны
    assert target_size("мусор", None, "720") == (2, 2)

    assert auto_preset(2, 4.0) == (15, "720")
    assert auto_preset(4, 32.0) == (15, "720")
    assert auto_preset(6, 8.0) == (30, "1080")
    assert auto_preset(16, 32.0) == (30, "native")
    assert auto_preset(None, None) == (30, "native")
    assert auto_preset("мусор", "x") == (30, "native")


def _wait_recorder_info(recorder, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if recorder._info is not None:
            return recorder._info
        time.sleep(0.01)
    return None


def test_recorder_stops_video_cleanly_when_disk_low_and_user_says_stop(tmp_path):
    # M1 шаг 7 (AC-9.1/9.2): ниже порога — вопрос человеку; «остановить» → валидный короткий mp4
    source = ManualSource()
    asked = []
    started = time.monotonic()

    def free_space(_path):
        return 10**12 if time.monotonic() - started < 0.35 else 0  # место кончилось через треть секунды

    def ask(free):
        asked.append(free)
        return False

    recorder = ScreenRecorder(source, tmp_path / "low.mp4", session_t0=1000.0, fps=5,
                              on_disk_low=ask, free_space=free_space, disk_check_s=0.05)
    recorder.start()
    for i in range(3):
        source.push(solid_frame(taken_at=1000.0 + i * 0.25))
    info = _wait_recorder_info(recorder)  # рекордер сам завершил файл — остановка записи уже не нужна диалогу
    assert info is not None and info.frames_written >= 1
    assert asked and asked[0] == 0
    assert recorder.stop().frames_written == info.frames_written  # повторный stop — тот же итог
    assert info.path.exists()
    av = pytest.importorskip("av")
    with av.open(str(info.path)) as container:
        assert sum(1 for _ in container.decode(video=0)) == info.frames_written


def test_recorder_continues_after_user_frees_space(tmp_path):
    # «Освободите место и продолжите»: после ответа кадр снова пишется, второй вопрос не нужен
    source = ManualSource()
    state = {"freed": False, "asked": 0}
    started = time.monotonic()

    def free_space(_path):
        return 10**12 if state["freed"] or time.monotonic() - started < 0.3 else 0

    def ask(_free):
        state["asked"] += 1
        state["freed"] = True
        return True

    recorder = ScreenRecorder(source, tmp_path / "again.mp4", session_t0=1000.0, fps=5,
                              on_disk_low=ask, free_space=free_space, disk_check_s=0.05)
    recorder.start()
    source.push(solid_frame(taken_at=1000.0))
    time.sleep(0.5)  # порог crossed, спросили и отпустили
    source.push(solid_frame(taken_at=1000.25))
    source.push(solid_frame(taken_at=1000.5))
    info = recorder.stop()
    assert info.frames_written >= 2
    assert state["asked"] == 1


def test_recorder_disk_garbage_probe_and_missing_dialog_stop_safely(tmp_path):
    # пробник места мусором — не мешаем писать; диалога нет (None) — видео останавливается само (AC-9.2)
    source = ManualSource()
    garbage = ScreenRecorder(source, tmp_path / "garbage.mp4", session_t0=1000.0, fps=5,
                             on_disk_low=lambda free: False, free_space=lambda _p: "мусор", disk_check_s=0.05)
    garbage.start()
    source.push(solid_frame(taken_at=1000.0))
    source.push(solid_frame(taken_at=1000.25))
    assert garbage.stop().frames_written >= 1

    source2 = ManualSource()
    nodialog = ScreenRecorder(source2, tmp_path / "nodialog.mp4", session_t0=1000.0, fps=5,
                              free_space=lambda _p: 0, disk_check_s=0.05)
    nodialog.start()
    source2.push(solid_frame(taken_at=1000.0))
    source2.push(solid_frame(taken_at=1000.25))
    info = _wait_recorder_info(nodialog)
    assert info is not None and info.frames_written >= 1 and info.path.exists()


def _crashed_part(tmp_path, stem="2026-12-19_10-00", folder=None, age_s=3600):
    # «краш» после записи кадров, но до переименования: настоящий mp4 лежит под именем .part.mp4
    import os

    source = ManualSource()
    directory = tmp_path if folder is None else tmp_path / folder
    final = directory / f"{stem}.mp4"
    recorder = ScreenRecorder(source, final, session_t0=1000.0, fps=5)
    recorder.start()
    for i in range(3):
        source.push(solid_frame(taken_at=1000.0 + i * 0.25))
    recorder.stop()
    part = directory / f"{stem}.part.mp4"
    final.replace(part)
    old = time.time() - age_s  # файл от краша не свежий: активную запись восстановление не трогает
    os.utime(part, (old, old))
    return part, final


def test_recovery_restores_crashed_part_video_and_sidecar(tmp_path):
    # M1 шаг 9 (FR-16/AC-16.2): осиротевший .part.mp4 при следующем запуске становится финальным
    # файлом с sidecar-пометкой восстановления и открывается плеером (декодируется)
    from govorilka.screenrec import recover_incomplete_videos, sidecar_path

    part, final = _crashed_part(tmp_path)
    assert recover_incomplete_videos(tmp_path) == 1
    assert final.exists() and not part.exists()
    info = read_sidecar(final.with_suffix(".md"))
    assert info is not None and info.recovered is True
    assert info.frames_written >= 1 and (info.width, info.height) == (64, 48)
    assert sidecar_path(final.with_suffix(".md")).exists()
    av = pytest.importorskip("av")
    with av.open(str(final)) as container:
        assert sum(1 for _ in container.decode(video=0)) >= 1

    # папка созвона: та же история внутри своей папки
    folder = tmp_path / "2026-12-18_11-00"
    folder.mkdir()
    part2, final2 = _crashed_part(tmp_path, stem="2026-12-18_11-00", folder=folder.name)
    assert recover_incomplete_videos(tmp_path) == 1
    assert final2.exists() and not part2.exists()


def test_recovery_leaves_garbage_foreign_fresh_and_finished_parts(tmp_path):
    # мусорный .part не восстановить — не трогаем и не падаем; чужой корень, свежий (идёт запись)
    # и уже существующий финальный файл — тоже мимо
    from govorilka.screenrec import recover_incomplete_videos

    garbage = tmp_path / "2026-12-19_10-00.part.mp4"
    garbage.write_bytes("это не видео".encode())
    foreign_part, foreign_final = _crashed_part(tmp_path, stem="чужой")
    fresh_part, fresh_final = _crashed_part(tmp_path, stem="2026-12-19_12-00", age_s=0)
    done_part, done_final = _crashed_part(tmp_path, stem="2026-12-19_13-00")
    done_final.write_bytes("уже финальный".encode())  # финал появился сам — восстановление его не перезаписывает

    assert recover_incomplete_videos(tmp_path) == 0
    assert garbage.exists() and not (tmp_path / "2026-12-19_10-00.mp4").exists()
    assert foreign_part.exists() and not foreign_final.exists()
    assert fresh_part.exists() and not fresh_final.exists()
    assert done_part.exists() and done_final.read_bytes() == "уже финальный".encode()
