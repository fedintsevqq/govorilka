"""Сессия записи: стоп/сохранение до старта не падают и идемпотентны."""

from types import SimpleNamespace


def test_session_stop_and_save_before_start(tmp_path):
    # запуск не состоялся (нет микрофона): сохранить/остановить всё равно можно, второй стоп — тот же путь
    from govorilka.session import Session

    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path)
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None)
    saved = session.save()
    assert saved is not None and saved.exists()
    first = session.stop()
    assert first == saved
    assert session.stop() == first


def test_session_ctor_rejects_garbage_settings():
    # настройки мусором: русский AudioError про источник, а не AttributeError на capture_mic
    import pytest

    from govorilka.audio_base import AudioError
    from govorilka.session import Session

    with pytest.raises(AudioError, match="Включите хотя бы один источник"):
        Session(object(), object(), "тест", lambda e: None, lambda *a: None)
    with pytest.raises(AudioError, match="Включите хотя бы один источник"):
        Session(None, object(), "тест", lambda e: None, lambda *a: None)


def test_session_garbage_callbacks_and_events(tmp_path):
    # колбэки/события мусором: тихие заглушки и пропуск, а не TypeError/AttributeError в записи
    from types import SimpleNamespace

    from govorilka.pipeline import TextEvent
    from govorilka.session import Session

    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False)
    session = Session(settings, object(), "тест", 123, 123, on_notice=123)
    session._notify("привет")
    session._handle_text(None)
    session._handle_text(object())
    session._handle_text(TextEvent("mic", "Я", "partial", "текст", 0.0, 1.0))
    session._handle_text(TextEvent("mic", 123, "final", 456, "x", None, marks="мусор"))
    assert session._drop_echo(None) == (False, [])


def test_session_start_rejects_garbage_engines(tmp_path):
    # движки мусором: русский AudioError про модели, а не AttributeError на engines.recognizer
    from types import SimpleNamespace

    import pytest

    from govorilka.audio_base import AudioError
    from govorilka.session import Session

    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False, split_speakers=False)
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None)
    with pytest.raises(AudioError, match="Модели не загружены"):
        session.start()


def _screen_session(tmp_path, record_screen, source):
    from types import SimpleNamespace

    from govorilka.session import Session

    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False, record_screen=record_screen)
    notices = []
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                      on_notice=notices.append, screen_source=source)
    return session, notices


def test_session_writes_video_and_sidecar_when_screen_recording_on(tmp_path):
    # запись экрана включена: после остановки рядом с транскриптом лежат mp4 и .video.json
    import time

    from govorilka.screenrec import Frame, read_sidecar, video_path_for

    pushed = []

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

        def push(self, frame):
            pushed.append(frame)
            self._on_frame(frame)

    source = Source()
    session, _ = _screen_session(tmp_path, True, source)
    session._start_screen()
    assert session._recorder is not None
    for i in range(3):
        source.push(Frame(rgb=bytes([90]) * (32 * 24 * 3), width=32, height=24, taken_at=time.monotonic()))
    session._finish_screen()
    assert session.video_info is not None and session.video_info.frames_written == 3
    assert video_path_for(session.path).exists()
    sidecar = read_sidecar(session.path)
    assert sidecar is not None and sidecar.frames_written == 3


def test_session_screen_recording_off_by_default_and_garbage_source_only_notices(tmp_path):
    # флаг выключен — рекордера нет; источник мусором — русское уведомление, а не падение записи
    session, notices = _screen_session(tmp_path, False, object())
    session._start_screen()
    assert session._recorder is None and session.video_info is None
    session._finish_screen()

    session, notices = _screen_session(tmp_path, True, object())
    session._start_screen()  # не бросает: звуковая запись продолжается без видео
    assert session._recorder is None
    assert any("Запись экрана не началась" in text for text in notices)
    session._finish_screen()
