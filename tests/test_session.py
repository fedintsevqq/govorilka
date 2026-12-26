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
    started_at = time.monotonic()
    for i in range(3):  # кадры во времени: рекордер прореживает до целевого fps (M1 шаг 2)
        source.push(Frame(rgb=bytes([90]) * (32 * 24 * 3), width=32, height=24, taken_at=started_at + i * 0.25))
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


def test_session_screen_source_false_means_audio_only_without_notice(tmp_path):
    # M1 шаг 4 (AC-1.3): пикер сказал «только звук» — рекордера нет и уведомления об ошибке нет
    session, notices = _screen_session(tmp_path, True, False)
    session._start_screen()
    assert session._recorder is None and session.video_info is None
    assert not any("Запись экрана" in text for text in notices)
    session._finish_screen()


def test_session_screen_toggle_off_mid_recording_finalizes_video(tmp_path):
    # M1 шаг 6 (AC-13.2): выключение на лету штатно завершает видео сейчас;
    # включение в этой же записи ничего не запускает (действует со следующей)
    import time

    from govorilka.screenrec import Frame, read_sidecar

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

        def push(self, frame):
            self._on_frame(frame)

    source = Source()
    session, notices = _screen_session(tmp_path, True, source)
    session._start_screen()
    assert session._recorder is not None
    started_at = time.monotonic()
    for i in range(3):
        source.push(Frame(rgb=bytes([90]) * (32 * 24 * 3), width=32, height=24, taken_at=started_at + i * 0.25))
    session.set_screen_enabled(None)  # мусор — не выключение: видео продолжает писаться
    assert session._recorder is not None
    session.set_screen_enabled(False)
    assert session._recorder is None
    assert session.video_info is not None and session.video_info.frames_written == 3
    assert read_sidecar(session.path) is not None and read_sidecar(session.path).frames_written == 3
    assert any("остановлена" in text.lower() for text in notices)
    session.set_screen_enabled(True)  # включение посреди этой записи видео не возвращает
    assert session._recorder is None
    session._finish_screen()  # штатная остановка после уже завершённого видео — без вреда
    assert session.video_info.frames_written == 3


def test_session_taps_capture_audio_into_screen_recording(tmp_path):
    # M1 шаг 1: отвод от очереди захвата (тот же приём, что ReferenceTee у эхоподавления):
    # кусок сначала уходит в распознавание, одновременно — в звуковую дорожку видео;
    # мусорный кусок не роняет поток захвата
    import queue
    import time

    import numpy as np

    from govorilka.audio_base import AudioChunk
    from govorilka.screenrec import Frame

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

        def push(self, frame):
            self._on_frame(frame)

    source = Source()
    session, _ = _screen_session(tmp_path, True, source)
    session._start_screen()
    assert session._recorder is not None
    inner: queue.Queue = queue.Queue()
    tap = session._screen_tap(inner)
    chunk = AudioChunk(np.full(1600, 0.5, dtype=np.float32), session._t0 + 0.1)
    tap.put_nowait(chunk)
    assert inner.get_nowait() is chunk  # распознавание получило кусок как раньше
    tap.put_nowait(object())          # мусор: ни подъёма, ни падения потока захвата
    assert inner.get_nowait() is not None
    for _ in range(3):
        source.push(Frame(rgb=bytes([90]) * (32 * 24 * 3), width=32, height=24, taken_at=time.monotonic()))
    session._finish_screen()
    assert session.video_info is not None and session.video_info.has_audio

    import av

    with av.open(str(session.video_info.path)) as container:
        assert [s.type for s in container.streams].count("audio") == 1


def test_session_applies_screen_quality_settings_and_weak_preset(tmp_path, monkeypatch):
    # M1 шаг 2: fps/разрешение из настроек уходят в рекордер; мусором — умолчания;
    # на слабом железе авто-пресет понижает умолчания и один раз за запуск предупреждает
    from types import SimpleNamespace

    import govorilka.session as session_module
    from govorilka.session import Session

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

    def make(record_fps, record_resolution):
        notices = []
        settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                                   transcripts_path=tmp_path, echo_filter=False, record_screen=True,
                                   record_fps=record_fps, record_resolution=record_resolution)
        session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                          on_notice=notices.append, screen_source=Source())
        return session, notices

    monkeypatch.setattr(session_module, "auto_preset", lambda cores, ram: (30, "native"))
    monkeypatch.setitem(session_module._SCREEN_PRESET_HINTED, "done", False)
    session, _ = make(15, "720")
    session._start_screen()
    assert session._recorder is not None and session._recorder._fps == 15 and session._recorder._resolution == "720"
    session._finish_screen()

    session, _ = make("мусор", "4k")  # мусором — умолчания 30/native, рекордер не падает
    session._start_screen()
    assert session._recorder is not None and session._recorder._fps == 30 and session._recorder._resolution == "native"
    session._finish_screen()

    monkeypatch.setattr(session_module, "auto_preset", lambda cores, ram: (15, "720"))
    session, notices = make(30, "native")  # умолчания на слабом железе понижаются под авто-пресет
    session._start_screen()
    assert session._recorder._fps == 15 and session._recorder._resolution == "720"
    assert session_module._SCREEN_PRESET_HINTED["done"] is True
    assert any("качество" in text for text in notices)
    session._finish_screen()


class _MappingTranslator:
    """Фейковый движок перевода: словарь фраз без учёта регистра, журнал увиденного."""

    def __init__(self, mapping):
        self._mapping = {k.casefold(): v for k, v in mapping.items()}
        self.seen = []

    def translate(self, text):
        self.seen.append(text)
        return self._mapping.get(text.strip().casefold(), "")


class _GatedTranslator:
    """Медленный движок: блокируется на gate — для проверки неблокирующей очереди."""

    def __init__(self):
        import threading

        self.gate = threading.Event()
        self.started = threading.Event()

    def translate(self, text):
        self.started.set()
        self.gate.wait(timeout=10)
        return "EN: " + text


def _translate_session(tmp_path, translator, enabled=True, factory=None, direction="ru-en"):
    from types import SimpleNamespace

    from govorilka.session import Session

    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False, record_screen=False,
                               translate_enabled=enabled, translate_direction=direction)
    notices, translated = [], []
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                      on_notice=notices.append, translator=translator, translator_factory=factory,
                      on_translation=translated.append)
    return session, notices, translated


def _wait_for(predicate, timeout=2.0):
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_session_translation_arrives_for_final_utterance(tmp_path):
    # LT-1 шаг 3 (AC-T2/AC-T3): финальная реплика получает перевод в фоне, UI зовётся с готовой репликой
    from govorilka.pipeline import TextEvent

    translator = _MappingTranslator({"бюджет принят": "The budget was approved"})
    session, _, translated = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "final", "бюджет принят", 1.0, 2.0))
    # Ждём именно колбэк, а не только текст в реплике: воркер сначала ставит перевод и сохраняет
    # файл, слушателя зовёт последним — на загруженных раннерах тест успевал проверить список
    # раньше колбэка (плавающий assert (0 == 1), ubuntu+windows в прогоне 51790727216).
    # Таймаут 10 с — на случай медленного пробуждения потока перевода на CI.
    assert _wait_for(lambda: len(translated) == 1
                     and session.transcript.utterances[0].translation == "The budget was approved", timeout=10.0)
    assert translated[0].translation == "The budget was approved"
    session.stop()


def test_session_translation_skips_partials_and_notes(tmp_path):
    # partials и служебные строки не переводятся (FR-T2): движок их даже не видит
    import time

    from govorilka.pipeline import TextEvent

    translator = _MappingTranslator({"бюджет принят": "The budget was approved"})
    session, _, _ = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "partial", "бюджет принят", 1.0, 2.0))
    session.add_mark("тут обсуждали бюджет")
    time.sleep(0.3)
    assert translator.seen == []
    assert all(u.translation == "" for u in session.transcript.utterances)
    session.stop()


def test_session_slow_translation_does_not_block_and_keeps_order(tmp_path):
    # AC-T3.1: зависший перевод не держит распознавание, порядок реплик и соответствий не плывёт
    import time

    from govorilka.pipeline import TextEvent

    translator = _GatedTranslator()
    session, _, _ = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "final", "первая фраза", 1.0, 2.0))
    assert translator.started.wait(timeout=2.0)
    began = time.monotonic()
    session._handle_text(TextEvent("system", "Аня", "final", "вторая фраза", 3.0, 4.0))
    assert time.monotonic() - began < 0.5
    translator.gate.set()
    # регистр не важен: чистка текста капитализирует начало фразы до перевода
    assert _wait_for(lambda: [u.translation.casefold() for u in session.transcript.utterances] == ["en: первая фраза", "en: вторая фраза"])
    session.stop()


def test_session_stop_marks_undrained_translations_failed(tmp_path):
    # AC-T3.2: остановка не висит на переводе дольше ~2 с; недопереведённое помечено как failed, файл сохранён
    import time

    from govorilka.pipeline import TextEvent

    translator = _GatedTranslator()
    session, _, _ = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "final", "зависшая фраза", 1.0, 2.0))
    assert translator.started.wait(timeout=2.0)
    session._handle_text(TextEvent("mic", "Я", "final", "вторая фраза", 3.0, 4.0))
    began = time.monotonic()
    saved = session.stop()
    assert time.monotonic() - began < 5.0
    assert saved is not None and saved.exists()
    assert session.translation_failures()
    translator.gate.set()


def test_session_retry_translation_after_failure(tmp_path):
    # AC-T5.2 (данные): повтор после сбоя переводит ту же реплику и снимает метку
    from govorilka.pipeline import TextEvent

    calls = {"n": 0}

    class Flaky:
        def translate(self, text):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("движок упал")
            return "EN: " + text

    session, _, _ = _translate_session(tmp_path, Flaky())
    session._handle_text(TextEvent("mic", "Я", "final", "бюджет принят", 1.0, 2.0))
    assert _wait_for(lambda: bool(session.translation_failures()))
    assert session.retry_translation(session.translation_failures()[0]) is True
    assert _wait_for(lambda: session.transcript.utterances[0].translation.casefold() == "en: бюджет принят")
    assert session.translation_failures() == []
    session.stop()


def test_session_translation_disabled_and_garbage_translator(tmp_path):
    # выключено в настройках — движок не зовём; движок мусором — реплики целы, сбой только в списке failed
    import time

    from govorilka.pipeline import TextEvent

    translator = _MappingTranslator({"бюджет принят": "The budget was approved"})
    session, _, _ = _translate_session(tmp_path, translator, enabled=False)
    session._handle_text(TextEvent("mic", "Я", "final", "бюджет принят", 1.0, 2.0))
    time.sleep(0.3)
    assert translator.seen == [] and session.transcript.utterances[0].translation == ""
    session.stop()

    session, _, _ = _translate_session(tmp_path, object(), enabled=True)
    session._handle_text(TextEvent("mic", "Я", "final", "бюджет принят", 1.0, 2.0))
    assert _wait_for(lambda: bool(session.translation_failures()))
    assert session.save() is not None
    session.stop()


def test_session_pending_translation_ids_track_queue(tmp_path):
    # LT-1 шаг 5 (данные для ленты): занятый движок + очередь видны как pending, после перевода — пусто
    from govorilka.pipeline import TextEvent

    translator = _GatedTranslator()
    session, _, _ = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "final", "первая фраза", 1.0, 2.0))
    assert translator.started.wait(timeout=2.0)
    session._handle_text(TextEvent("mic", "Я", "final", "вторая фраза", 3.0, 4.0))
    assert len(session.pending_translation_ids()) == 2
    translator.gate.set()
    assert _wait_for(lambda: session.pending_translation_ids() == set())
    session.stop()


def test_session_finalizes_video_when_recorder_stops_it_for_disk(tmp_path, monkeypatch):
    # M1 шаг 7 (AC-9.2): рекордер сам остановился из-за места — сессия штатно завершает видео,
    # звук и транскрипт продолжаются; диалог человека пробрасывается в рекордер как есть
    from types import SimpleNamespace

    import govorilka.session as session_module
    from govorilka.screenrec import RecordingInfo
    from govorilka.session import Session

    seen = {}

    class AutoStopRecorder:
        def __init__(self, source, path, **kwargs):
            self.path = path
            self.kwargs = kwargs
            seen["kwargs"] = kwargs

        def start(self):
            self.kwargs["on_disk_stop"]()  # как рекордер из своего потока после финализации

        def stop(self):
            return RecordingInfo(path=self.path, width=32, height=24, fps=30.0, frames_written=3,
                                 frames_dropped=0, started_at=0.0)

        def set_paused(self, paused):
            pass

    monkeypatch.setattr(session_module, "ScreenRecorder", AutoStopRecorder)

    def make(dialog):
        notices = []
        settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                                   transcripts_path=tmp_path, echo_filter=False, record_screen=True)
        session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                          on_notice=notices.append, screen_source=object(), disk_low_dialog=dialog)
        return session, notices

    session, notices = make(None)
    session._start_screen()
    assert session._recorder is None  # видео уже завершено, рекордер не висит
    assert session.video_info is not None and session.video_info.frames_written == 3
    assert any("мест" in text for text in notices)
    assert seen["kwargs"]["on_disk_low"] is not None  # обёртка диалога всегда передаётся

    session, _ = make(lambda free: True)
    session._start_screen()
    assert seen["kwargs"]["on_disk_low"](0) is True  # человек освободил место — пишем дальше
    session._finish_screen()

    session, _ = make(lambda free: "да")  # мусорный ответ — не «продолжить»
    session._start_screen()
    assert seen["kwargs"]["on_disk_low"](0) is False
    session._finish_screen()


def test_session_warns_participants_when_screen_video_starts(tmp_path):
    # M1 шаг 8 (FR-12/AC-12.1): старт с видео — подсказка «Предупредите участников»; без видео её нет
    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

    session, notices = _screen_session(tmp_path, True, Source())
    session._start_screen()
    assert session._recorder is not None
    assert any("Предупредите участников" in text for text in notices)
    session._finish_screen()

    session, notices = _screen_session(tmp_path, False, Source())
    session._start_screen()
    assert not any("Предупредите участников" in text for text in notices)

    session, notices = _screen_session(tmp_path, True, False)  # «только звук» из пикера — видео нет, подсказки нет
    session._start_screen()
    assert not any("Предупредите участников" in text for text in notices)


def test_session_without_screen_permission_keeps_audio_recording(tmp_path):
    # M1 шаг 8 (FR-11): нет разрешения — видео не стартует, уведомление по-русски про доступ, сессия жива
    from govorilka.screenrec import ScreenError

    class DeniedSource:
        def start(self, on_frame):
            raise ScreenError("Нет доступа к записи экрана — разрешите запись экрана в настройках системы")

        def stop(self):
            pass

    session, notices = _screen_session(tmp_path, True, DeniedSource())
    session._start_screen()  # не бросает: звук и транскрипт продолжаются без видео
    assert session._recorder is None and session.video_info is None
    assert any("Запись экрана не началась" in text and "разрешите" in text for text in notices)
    session._finish_screen()  # повторная финализация без рекордера — тихий no-op


def test_session_survives_encoder_failure_and_saves_transcript(tmp_path, monkeypatch):
    # M1 шаг 9 (AC-16.1): кодер умер на финализации — сессия не падает, транскрипт сохранён штатно
    from types import SimpleNamespace

    import govorilka.session as session_module
    from govorilka.screenrec import ScreenError
    from govorilka.session import Session

    class FailingRecorder:
        def __init__(self, source, path, **kwargs):
            self.path = path

        def start(self):
            pass

        def stop(self):
            raise ScreenError("Не получилось записать видео экрана")

        def set_paused(self, paused):
            pass

    monkeypatch.setattr(session_module, "ScreenRecorder", FailingRecorder)
    notices = []
    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False, record_screen=True)
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                      on_notice=notices.append, screen_source=object())
    session._start_screen()
    session._finish_screen()  # сбой кодера — только в журнал: видео нет, запись звука жива
    assert session.video_info is None and session._recorder is None
    saved = session.saver.save()
    assert saved is not None and saved.exists()
    assert "тест" in saved.read_text(encoding="utf-8").lower()


# ---------- LT-2 шаг 2: облачный движок через фабрику ----------


def test_session_cloud_factory_failure_notifies_once_and_recording_lives(tmp_path):
    # LT-2 шаг 2 (AC-T1.2): облако без ключа — одно понятное уведомление, запись идёт без перевода
    import time

    from govorilka.pipeline import TextEvent
    from govorilka.translate import TranslateError

    def bad_factory():
        raise TranslateError("Введите ключ API в настройках, раздел «Подсказки в звонке»")

    session, notices, _ = _translate_session(tmp_path, None, factory=bad_factory)
    session._handle_text(TextEvent("mic", "Я", "final", "бюджет принят", 1.0, 2.0))
    session._handle_text(TextEvent("mic", "Я", "final", "ещё фраза", 3.0, 4.0))
    time.sleep(0.3)
    assert sum("Живой перевод недоступен" in n for n in notices) == 1
    assert any("ключ" in n for n in notices)
    assert all(u.translation == "" for u in session.transcript.utterances)
    session.stop()


def test_session_cloud_en_ru_translation_carries_ru_lang(tmp_path):
    # LT-2 шаг 2: EN→RU через облако — перевод ложится с языком «ru» (подпись RU: в файле и ленте)
    from govorilka.pipeline import TextEvent
    from govorilka.translate import FakeTranslator

    def factory():
        return FakeTranslator({"The budget was approved": "бюджет принят"}, lang="ru")  # tidy() поднял первую букву

    session, _, _ = _translate_session(tmp_path, None, factory=factory, direction="en-ru")
    session._handle_text(TextEvent("system", "Собеседник", "final", "the budget was approved", 1.0, 2.0))
    assert _wait_for(lambda: session.transcript.utterances[0].translation == "бюджет принят")
    assert session.transcript.utterances[0].translation_lang == "ru"
    session.stop()


def test_session_local_en_ru_without_bundle_notifies_not_crashes(tmp_path):
    # LT-2 шаг 2: локальной EN→RU модели пока нет — тот же понятный отказ, что у отсутствующей RU→EN
    from govorilka.pipeline import TextEvent

    session, notices, _ = _translate_session(tmp_path, None, direction="en-ru")
    session._handle_text(TextEvent("system", "Собеседник", "final", "the budget was approved", 1.0, 2.0))
    assert _wait_for(lambda: any("Живой перевод недоступен" in n for n in notices))
    assert all(u.translation == "" for u in session.transcript.utterances)
    session.stop()


def test_session_noise_suppression_prepare_and_live_toggle(tmp_path):
    # волна 1: prepare конвейера чистит звук при включённом шумодаве и не трогает при выключенном;
    # переключение на лету без перезапуска записи; мусор тумблер не двигает
    import numpy as np

    from govorilka.audio_base import AudioChunk
    from govorilka.session import Session

    engines = SimpleNamespace(recognizer=object(), vad=SimpleNamespace(detector=lambda: object()),
                              speakers=SimpleNamespace(embed=None))
    settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                               transcripts_path=tmp_path, echo_filter=False, record_screen=False,
                               translate_enabled=False)
    session = Session(settings, engines, "тест", lambda e: None, lambda *a: None)
    session._add_source("mic", "Я", "default_mic", session._t0, False)
    pipeline = session._sources[-1].pipeline
    prepare = pipeline._prepare
    assert prepare is not None
    rng = np.random.default_rng(7)
    noise = (0.1 * rng.standard_normal(1600)).astype(np.float32)
    chunk = AudioChunk(noise, 100.0)
    assert prepare(chunk).samples is chunk.samples  # выключен — звук как есть
    session.set_noise_suppression(True)
    cleaned = chunk
    for index in range(20):  # прогреваем оценку шума
        cleaned = prepare(AudioChunk(noise, 100.0 + index))
    rms = lambda data: float(np.sqrt(np.mean(np.square(data))))  # noqa: E731
    assert rms(cleaned.samples) < rms(noise) * 0.7
    session.set_noise_suppression("да")  # мусор — не переключение
    assert session._noise_on.is_set()
    session.set_noise_suppression(False)
    assert not session._noise_on.is_set()
    assert prepare(chunk).samples is chunk.samples
    pipeline.stop()


def test_translation_queue_is_bounded_and_drops_oldest_to_failed(tmp_path):
    # аудит A-06: безразмерная очередь перевода на длинном звонке росла памятью и отдавала
    # переводы сильно запоздавшими; теперь предел, самая старая ожидающая — в failed
    from govorilka.pipeline import TextEvent
    from govorilka.session import TRANSLATION_QUEUE_LIMIT

    translator = _GatedTranslator()
    session, _, _translated = _translate_session(tmp_path, translator)
    total = 150
    for i in range(total):
        session._handle_text(TextEvent("mic", "Я", "final", f"фраза номер {i}", i * 2.0, i * 2.0 + 1.0))
    assert translator.started.wait(5)
    assert session._translation_queue.qsize() <= TRANSLATION_QUEUE_LIMIT
    assert len(session.translation_failures()) >= total - 1 - TRANSLATION_QUEUE_LIMIT
    translator.gate.set()
    session.stop()
    utterances = session.transcript.utterances
    assert len(utterances) == total
    assert sum(1 for u in utterances if u.translation) + len(session.translation_failures()) == total


def test_session_late_translation_after_stop_is_discarded(tmp_path, monkeypatch):
    # аудит C-01: перевод, не дождавшийся дожима на остановке, не применяется и не переписывает файл задним числом
    import time

    from govorilka import session as session_module
    from govorilka.pipeline import TextEvent

    monkeypatch.setattr(session_module, "TRANSLATION_DRAIN_S", 0.2)
    translator = _GatedTranslator()
    session, _, translated = _translate_session(tmp_path, translator)
    session._handle_text(TextEvent("mic", "Я", "final", "зависшая фраза", 1.0, 2.0))
    assert translator.started.wait(timeout=2.0)
    saved = session.stop()
    assert saved is not None and saved.exists()
    translator.gate.set()  # движок «ответил» уже после остановки
    time.sleep(0.6)
    assert session.transcript.utterances[0].translation == ""
    assert translated == []
    assert session.translation_failures()
