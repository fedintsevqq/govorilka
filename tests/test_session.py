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
