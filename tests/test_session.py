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
