"""Контроллер приложения: состояния, запись, пауза, отметки — без интерфейса и без звука."""

import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

from govorilka import controller as controller_module
from govorilka.audio_base import PermissionDeniedError
from govorilka.config import Settings
from govorilka.controller import AppState, Controller, Listener
from govorilka.transcript import Transcript


class Recorder(Listener):
    def __init__(self):
        self.states, self.errors, self.statuses, self.finished, self.permissions = [], [], [], [], []
        self.latencies = []
        self.disk_answers, self.disk_frees = [False], []

    def on_disk_low(self, free_bytes):
        self.disk_frees.append(free_bytes)
        return self.disk_answers.pop(0) if self.disk_answers else False

    def on_state(self, state):
        self.states.append(state)

    def on_error(self, text):
        self.errors.append(text)

    def on_status(self, text):
        self.statuses.append(text)

    def on_finished(self, path, message):
        self.finished.append((path, message))

    def on_permission(self, error):
        self.permissions.append(error)

    def on_recognition_latency(self, seconds):
        self.latencies.append(seconds)


class FakeHotkeys:
    def __init__(self):
        self.chord = "unset"

    def set_chord(self, chord):
        self.chord = chord

    def start(self):
        pass

    def stop(self):
        pass


class FakeSession:
    created: list = []
    fail_with: Exception | None = None
    gate = threading.Event()  # пока не открыт, запись «ещё стартует»

    def __init__(self, settings, engines, title, on_text, on_level, on_notice, on_translation=None,
                 screen_source=None, disk_low_dialog=None, translator_factory=None, on_voice_command=None):
        self.translator_factory = translator_factory  # LT-2 шаг 2: фабрика движка перевода от контроллера
        self.on_voice_command = on_voice_command  # этап 1: команды «Вокс» из микрофона
        self.screen_source = screen_source
        self.disk_low_dialog = disk_low_dialog
        self.transcript = Transcript(datetime(2026, 1, 1), title)
        self.path = Path(settings.transcripts_dir) / "call.md"
        self.paused = False
        self.marks = 0
        self.screen_calls = []
        self.noise_calls = []  # волна 1: вызовы set_noise_suppression (живой тумблер шумоподавления)
        self.voice_calls = []  # этап 1: вызовы set_voice_commands (живой тумблер команд «Вокс»)
        self.notes: list[str] = []
        self.stopped = threading.Event()
        FakeSession.created.append(self)

    def start(self):
        FakeSession.gate.wait(2)
        if FakeSession.fail_with:
            raise FakeSession.fail_with

    def stop(self):
        time.sleep(0.05)  # дописывание последних фраз
        self.stopped.set()
        return self.path

    def set_screen_enabled(self, enabled):
        self.screen_calls.append(enabled)

    def set_noise_suppression(self, enabled):
        self.noise_calls.append(enabled)

    def set_voice_commands(self, enabled):
        self.voice_calls.append(enabled)

    def add_note(self, text):
        self.notes.append(text)

    def pause(self):
        self.paused = True

    def resume(self):
        self.paused = False

    def add_mark(self):
        self.marks += 1

    def elapsed(self):
        return 12.0

    def diarizers(self):
        return {}

    saver = type("Saver", (), {"save": staticmethod(lambda: None)})()

    def save(self):
        return self.path


def wait_for(condition, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def app(monkeypatch, tmp_path):
    FakeSession.created, FakeSession.fail_with = [], None
    FakeSession.gate.set()
    monkeypatch.setattr(controller_module, "Session", FakeSession)
    monkeypatch.setattr(controller_module, "load_engines", lambda *a, **k: object())
    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    listener = Recorder()
    return Controller(listener, Settings(transcripts_dir=str(tmp_path)), hotkeys=FakeHotkeys()), listener


def test_first_start_organizes_flat_transcripts_into_folders(app, tmp_path):
    # M1 шаг 3 (AC-7.3): первый запуск новой версии сам раскладывает старые плоские записи по папкам
    c, _events = app
    (tmp_path / "2026-12-19_10-00_Бюджет.md").write_text("# Бюджет\n", encoding="utf-8")
    (tmp_path / "чулое.md").write_text("не трогать", encoding="utf-8")
    c.start()
    assert wait_for(lambda: c.settings.folders_migrated)
    assert (tmp_path / "2026-12-19_10-00_Бюджет" / "2026-12-19_10-00_Бюджет.md").exists()
    assert (tmp_path / "чулое.md").exists()


def test_full_recording_cycle(app):
    c, events = app
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.toggle_pause()
    assert c.state == AppState.PAUSED and FakeSession.created[0].paused
    c.toggle_pause()
    assert c.state == AppState.RECORDING and not FakeSession.created[0].paused
    assert c.add_mark() and FakeSession.created[0].marks == 1
    c.stop_recording()
    assert c.state == AppState.STOPPING
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert events.states == [AppState.STARTING, AppState.RECORDING, AppState.PAUSED, AppState.RECORDING, AppState.STOPPING, AppState.IDLE]
    assert events.finished and events.finished[0][0].name == "call.md"


def _full_disk(monkeypatch):
    disk = type("Disk", (), {"total": 1, "used": 1, "free": 100 * 1024**2})()
    monkeypatch.setattr(controller_module.shutil, "disk_usage", lambda folder: disk)


def test_recording_does_not_start_when_disk_is_full(app, monkeypatch):
    c, events = app
    _full_disk(monkeypatch)
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert not FakeSession.created
    assert events.errors and events.errors[0].startswith("Не хватает места на диске")


def test_file_transcription_does_not_start_when_disk_is_full(app, monkeypatch):
    c, events = app
    _full_disk(monkeypatch)
    assert c.open_file(Path("в-файле.mp3"))
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert events.errors and events.errors[0].startswith("Не хватает места на диске")


def test_disk_check_stays_quiet_when_disk_could_not_be_read(app, monkeypatch):
    def boom(folder):
        raise OSError("диск не ответил")

    monkeypatch.setattr(controller_module.shutil, "disk_usage", boom)
    assert controller_module._disk_room_error(Path("куда-нибудь")) is None


def test_double_start_and_toggle_during_start_are_ignored(app):
    c, _ = app
    FakeSession.gate.clear()
    assert c.start_recording()
    assert c.state == AppState.STARTING
    assert not c.start_recording()  # второй запуск, пока первый ещё стартует
    c.toggle_recording()  # горячая клавиша во время запуска не должна останавливать и не должна запускать вторую
    FakeSession.gate.set()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    assert len(FakeSession.created) == 1


def test_toggle_recording_starts_and_stops(app):
    c, _ = app
    c.toggle_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.toggle_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


def test_toggle_recording_during_file_transcription_explains(app):
    # горячая клавиша во время расшифровки файла раньше молчала: человек не понимал, почему запись не идёт
    c, events = app
    before = len(FakeSession.created)
    c._set_state(AppState.FILE)
    c.toggle_recording()
    assert c.state == AppState.FILE
    assert len(FakeSession.created) == before
    assert any("расшифровк" in text for text in events.statuses)


def test_edit_utterance_reports_whether_the_file_was_saved(app, tmp_path, monkeypatch):
    from govorilka.transcript import Utterance

    c, events = app
    c.transcript = Transcript(datetime(2026, 1, 1), "Тема")
    c.transcript.add(Utterance("Я", 0, "старый текст", 2, "mic", "Я"))
    c.last_file = tmp_path / "call.md"
    monkeypatch.setattr(c, "save_now", lambda: False)
    assert c.edit_utterance(c.transcript.utterances[0], "новый текст") == (True, False)
    assert any("файл сохранить не получилось" in text for text in events.errors)
    monkeypatch.setattr(c, "save_now", lambda: True)
    assert c.edit_utterance(c.transcript.utterances[0], "ещё новее") == (True, True)


def test_editing_a_replaced_replica_says_so(app):
    # реплику уже заменили (уточнение распознавания): правка по старому объекту не применяется молча
    from govorilka.transcript import Utterance

    c, events = app
    c.transcript = Transcript(datetime(2026, 1, 1), "Тема")
    c.transcript.add(Utterance("Я", 0, "старый текст", 2, "mic", "Я"))
    gone = c.transcript.utterances[0]
    c.transcript.edit_utterance(gone, "уточнённый распознаванием")
    assert c.edit_utterance(gone, "ещё правка") == (False, False)
    assert any("уже изменилась" in text for text in events.errors)


def test_set_summary_rolls_back_when_the_file_cannot_be_written(app, tmp_path, monkeypatch):
    # память не должна расходиться с файлом: не записалось — прежние итоги на месте
    c, _ = app
    c.transcript = Transcript(datetime(2026, 1, 1), "Тема")
    c.transcript.summary = "прежние итоги"
    c.last_file = tmp_path / "call.md"

    def broken(path, text):
        raise OSError("диск полон")

    monkeypatch.setattr(controller_module, "write_atomic", broken)
    assert c.set_summary("новые итоги") is False
    assert c.transcript.summary == "прежние итоги"


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="на Windows открытие файла идёт через os.startfile")
def test_open_transcript_reports_a_missing_opener(app, tmp_path, monkeypatch):
    c, _ = app
    path = tmp_path / "call.md"
    path.write_text("# Тема\n", encoding="utf-8")
    c.last_file = path

    def no_opener(*args, **kwargs):
        raise FileNotFoundError("нет такой программы")

    monkeypatch.setattr(controller_module.subprocess, "run", no_opener)
    with pytest.raises(OSError, match="программа"):
        c.open_transcript()


@pytest.mark.skipif(__import__("sys").platform == "win32", reason="на Windows открытие файла идёт через os.startfile")
def test_open_transcript_reports_a_refusing_opener(app, tmp_path, monkeypatch):
    import subprocess

    c, _ = app
    path = tmp_path / "call.md"
    path.write_text("# Тема\n", encoding="utf-8")
    c.last_file = path
    monkeypatch.setattr(controller_module.subprocess, "run",
                        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 1))
    with pytest.raises(OSError, match="не открыла"):
        c.open_transcript()


def test_pause_and_mark_without_recording_do_nothing(app):
    c, _ = app
    c.toggle_pause()
    assert c.state == AppState.IDLE
    assert c.add_mark() is False


def test_permission_denial_goes_to_its_own_event(app):
    c, events = app
    FakeSession.fail_with = PermissionDeniedError("ScreenCapture", "Нет доступа")
    c.start_recording()
    assert wait_for(lambda: events.permissions)
    assert c.state == AppState.IDLE and events.permissions[0].service == "ScreenCapture"
    assert events.errors == []


def test_other_start_errors_are_reported(app):
    from govorilka.audio import AudioError

    c, events = app
    FakeSession.fail_with = AudioError("Микрофон не найден")
    c.start_recording()
    assert wait_for(lambda: events.errors)
    assert events.errors == ["Микрофон не найден"] and c.state == AppState.IDLE


def test_send_to_claude_without_transcript_explains_why(app):
    c, _ = app
    result = c.send_to_claude()
    assert not result.ok and "Сначала запишите" in result.message


def test_send_to_claude_without_cli_offers_the_prompt(app, tmp_path, monkeypatch):
    c, _ = app
    c.last_file = tmp_path / "call.md"
    c.last_file.write_text("# Созвон", encoding="utf-8")

    def missing(*a, **k):
        raise controller_module.ClaudeNotFoundError("Claude Code не найден")

    monkeypatch.setattr(controller_module, "open_in_claude", missing)
    result = c.send_to_claude()
    assert not result.ok and str(c.last_file) in result.clipboard


def test_save_as_word_makes_a_readable_document(app, tmp_path):
    import zipfile
    from xml.etree import ElementTree

    from govorilka.transcript import Utterance

    c, _ = app
    c.transcript = Transcript(datetime(2026, 1, 1), "Планёрка")
    c.transcript.add(Utterance("Я", 1.0, "Начинаем.", 2.0, "mic", "Я"))
    target = tmp_path / "разговор.docx"
    assert c.save_as(target).startswith("Сохранено")
    with zipfile.ZipFile(target) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    text = "".join(root.itertext())
    assert "Планёрка" in text and "Начинаем." in text
    assert not (tmp_path / "разговор.docx.part").exists()  # временный файл после записи убран


def test_save_as_word_keeps_control_characters_out_of_the_xml(app, tmp_path):
    # управляющий символ в тексте реплики невалиден в XML: без чистки Word откажется открывать файл
    import zipfile
    from dataclasses import replace
    from xml.etree import ElementTree

    from govorilka.transcript import Utterance

    c, _ = app
    c.transcript = Transcript(datetime(2026, 1, 1), "Планёрка")
    c.transcript.add(Utterance("Я", 1.0, "Начинаем.", 2.0, "mic", "Я"))
    c.transcript._items[0] = replace(c.transcript.utterances[0], text="слово\x01слово и\x0bещё")
    target = tmp_path / "разговор.docx"
    c.save_as(target)
    with zipfile.ZipFile(target) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))  # разбирается строго — как в Word
    assert "слово" in "".join(root.itertext())


def test_save_as_without_text_refuses(app, tmp_path):
    c, _ = app
    with pytest.raises(ValueError):
        c.save_as(tmp_path / "x.md")


def test_hotkey_follows_settings(app):
    c, _ = app
    c.update_settings(c.settings.__class__(hotkey_enabled=False))
    assert c.hotkeys.chord is None
    c.update_settings(c.settings.__class__(hotkey="ctrl+alt+r"))
    assert c.hotkeys.chord.key == "r"


def test_autostart_failure_is_explained_without_english(app, monkeypatch):
    # «Не получилось изменить автозапуск: [Errno 13] Permission denied» в настройках — не объяснение
    import errno

    from govorilka import autostart

    c, _ = app
    monkeypatch.setattr(autostart, "is_enabled", lambda *a, **k: False)

    def denied(enabled):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(autostart, "set_enabled", denied)
    problems = c.update_settings(c.settings, autostart_on=True)
    assert any("автозапуск" in p and "Permission denied" not in p for p in problems)


def test_claude_launch_failure_is_explained_without_english(app, tmp_path, monkeypatch):
    c, _ = app
    c.last_file = tmp_path / "call.md"
    c.last_file.write_text("# Созвон", encoding="utf-8")

    def denied(*a, **k):
        raise PermissionError("Permission denied")

    monkeypatch.setattr(controller_module, "open_in_claude", denied)
    result = c.send_to_claude()
    assert not result.ok and "Permission denied" not in result.message
    assert "Claude Code" in result.message


def test_shutdown_waits_for_the_tail_of_the_recording(app):
    c, _ = app
    c.start_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    session = FakeSession.created[0]
    c.shutdown()
    assert session.stopped.is_set()


def test_a_failing_after_hook_never_leaves_the_app_stuck_in_stopping(app, monkeypatch):
    c, events = app
    monkeypatch.setattr(c, "_after_recording", lambda session: (_ for _ in ()).throw(RuntimeError("упало")))
    c.start_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert wait_for(lambda: events.errors)  # пользователь узнаёт об ошибке, а не видит вечное «Сохраняю…»


def test_name_given_after_the_call_reaches_the_file(app, tmp_path):
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    c, _ = app
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 1", 1.0, "привет", 2.0, "system", "Собеседник 1"))
    c.transcript, c.last_file = transcript, tmp_path / "call.md"
    assert c.rename_speaker("Собеседник 1", "Аня") == (1, True)
    assert "Аня" in c.last_file.read_text(encoding="utf-8")


def test_missing_speaker_and_failed_mark_edit_are_explained(app):
    from govorilka.transcript import SOURCE_MARK, Utterance

    c, events = app
    c.transcript = Transcript(datetime(2026, 1, 1), "т")
    c.transcript.add(Utterance("Собеседник 1", 1.0, "привет", 2.0, "system", "Собеседник 1"))
    c.transcript.add(Utterance("", 3.0, "о чём", 4.0, SOURCE_MARK))
    assert c.rename_speaker("Собеседник 7", "Аня") == (0, True)
    assert any("уже нет" in error for error in events.errors)
    mark = next(item for item in c.transcript.utterances if item.source == SOURCE_MARK)
    # отметка уже ушла из транскрипта: правка должна быть честно отклонена, а не молча пропущена
    c.transcript.edit_note(mark, None)
    changed, saved = c.edit_mark(mark, "новое о чём")
    assert changed is False
    assert any("отметку изменить не удалось" in error.lower() for error in events.errors)


def test_renaming_a_label_that_no_longer_exists_changes_nothing():
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 1", 1.0, "привет", 2.0, "system", "Собеседник 1"))
    assert transcript.rename_voice("Собеседник 7", "Аня") == 0
    assert transcript.aliases == {} and transcript.user_named == set()


def test_models_are_unloaded_when_idle_and_loaded_again_on_demand(app, monkeypatch):
    from govorilka import controller as controller_module

    c, _ = app
    c.engines = object()
    assert c.unload_models() is True and c.engines is None  # простой: выгрузили
    c.engines = object()
    c.state = AppState.RECORDING
    assert c.unload_models() is False and c.engines is not None  # во время записи модели трогать нельзя
    c.state = AppState.IDLE


def test_unload_is_scheduled_after_a_recording_and_cancelled_by_the_next_one(app):
    c, _ = app
    c.engines = object()
    c.settings = c.settings.__class__(unload_after_min=10)
    c._schedule_unload()
    assert c._unload_timer is not None and c._unload_timer.interval == 600
    c._cancel_unload()
    assert c._unload_timer is None
    c.settings = c.settings.__class__(unload_after_min=0)  # «никогда»
    c._schedule_unload()
    assert c._unload_timer is None


# ---------- волна 0, шаг 1: предзагрузка моделей при старте ----------


def _preload_thread_alive():
    return any(t.name == "model-preload" and t.is_alive() for t in threading.enumerate())


def _stub_downloaded(monkeypatch, downloaded):
    """is_downloaded в контроллере: или всё скачано, или ничего (по списку kind)."""
    seen = []

    def fake(kind, name):
        seen.append(kind)
        return downloaded(kind) if callable(downloaded) else downloaded

    monkeypatch.setattr(controller_module.models, "is_downloaded", fake)
    return seen


def test_start_preloads_downloaded_models_in_background(app, monkeypatch):
    # OQ-P4: после запуска модели уже в памяти — диктовка по хоткею не ждёт загрузки;
    # старт при этом не блокируется: загрузка в фоновом потоке
    c, _ = app
    _stub_downloaded(monkeypatch, True)
    gate = threading.Event()
    calls = []

    def fake_load(model_name, on_status, previous=None):
        calls.append(model_name)
        gate.wait(5)
        return object()

    monkeypatch.setattr(controller_module, "load_engines", fake_load)
    c.start()
    assert wait_for(lambda: bool(calls)), "предзагрузка не началась в фоне"
    assert _preload_thread_alive(), "start дождался загрузки, хотя должен вернуться сразу"
    gate.set()
    assert wait_for(lambda: c.engines is not None)
    assert wait_for(lambda: not _preload_thread_alive())
    # простой после предзагрузки — как после сессии: выгрузка запланирована штатно
    assert c._unload_timer is not None


def test_start_does_not_download_anything_for_preload(app, monkeypatch):
    # модели нет на диске — старт её не качает: скачает первая запись/диктовка с прогрессом
    c, _ = app
    seen = _stub_downloaded(monkeypatch, False)
    calls = []
    monkeypatch.setattr(controller_module, "load_engines", lambda *a, **k: calls.append(a) or object())
    c.start()
    assert _preload_thread_alive() or wait_for(lambda: not _preload_thread_alive())
    assert calls == [] and c.engines is None
    assert seen  # наличие проверялось именно перед решением «грузить»


def test_start_skips_preload_when_setting_disabled(app, monkeypatch):
    c, _ = app
    c.settings = c.settings.__class__(preload_models=False, transcripts_dir=c.settings.transcripts_dir)
    _stub_downloaded(monkeypatch, True)
    calls = []
    monkeypatch.setattr(controller_module, "load_engines", lambda *a, **k: calls.append(a) or object())
    c.start()
    assert wait_for(lambda: not _preload_thread_alive())
    assert calls == [] and c.engines is None


def test_preload_failure_does_not_harm_start(app, monkeypatch):
    # битая загрузка в фоне — только журнал: старт и запись не страдают, модели подгрузятся позже
    from govorilka.recognizer import RecognizerError

    c, _ = app
    _stub_downloaded(monkeypatch, True)

    def boom(*a, **k):
        raise RecognizerError("нет модели")

    monkeypatch.setattr(controller_module, "load_engines", boom)
    c.start()  # не бросает, даже если фоновая загрузка упадёт сразу
    assert wait_for(lambda: not _preload_thread_alive())
    assert c.engines is None and c._unload_timer is None


# ---------- волна 0, шаг 2: авто-пресет железа при первом запуске ----------


def _stub_hardware(monkeypatch, cores, ram):
    monkeypatch.setattr(controller_module.hwpreset, "probe_hardware", lambda: (cores, ram))
    # и «моделей на диске нет»: с настоящими скачанными моделями (release-окружение)
    # фоновый поток предзагрузки дёргал бы load_engines уже в следующем тесте — потоки
    # через модульную заглушку тесты друг другу портят вызовы. Нужна предзагрузка —
    # тест ставит _stub_downloaded(True) поверх.
    _stub_downloaded(monkeypatch, False)


def test_first_start_on_weak_machine_picks_light_int8_model(app, monkeypatch):
    c, _ = app
    _stub_hardware(monkeypatch, 2, 4.0)
    c.start()
    assert c.settings.model == "gigaam-v3-e2e-rnnt@int8"
    assert c.settings.hw_preset_done is True  # решение одноразовое: второй старт его не переделывает
    assert c._hw_preset_light == "gigaam-v3-e2e-rnnt@int8"  # из этого startup_notices покажет подсказку
    assert wait_for(lambda: not _preload_thread_alive())  # поток не должен уезжать в следующий тест


def test_first_start_on_strong_machine_keeps_full_model(app, monkeypatch):
    c, _ = app
    _stub_hardware(monkeypatch, 16, 32.0)
    c.start()
    assert c.settings.model == "gigaam-v3-e2e-rnnt"
    assert c.settings.hw_preset_done is True
    assert c._hw_preset_light is None
    assert wait_for(lambda: not _preload_thread_alive())


def test_hw_preset_applies_only_once(app, monkeypatch):
    from dataclasses import replace

    c, _ = app
    _stub_hardware(monkeypatch, 2, 4.0)
    c.settings = replace(c.settings, hw_preset_done=True)  # пресет уже был (например, на другом железе)
    c.start()
    assert c.settings.model == "gigaam-v3-e2e-rnnt"  # выбор пользователя не перебиваем
    assert c._hw_preset_light is None
    assert wait_for(lambda: not _preload_thread_alive())


def test_unknown_hardware_keeps_model_and_marks_preset_done(app, monkeypatch):
    c, _ = app
    _stub_hardware(monkeypatch, None, 0.0)  # не узнали железо — умолчания, но флаг ставим
    c.start()
    assert c.settings.model == "gigaam-v3-e2e-rnnt"
    assert c.settings.hw_preset_done is True
    assert c._hw_preset_light is None
    assert wait_for(lambda: not _preload_thread_alive())


def test_preload_after_preset_loads_the_light_model(app, monkeypatch):
    # шаги 1+2 вместе: на слабом ПК предзагрузка поднимает уже int8-модель, а не полную
    c, _ = app
    _stub_hardware(monkeypatch, 2, 4.0)
    _stub_downloaded(monkeypatch, True)
    loaded = []
    monkeypatch.setattr(controller_module, "load_engines",
                        lambda model_name, on_status, previous=None: loaded.append(model_name) or object())
    c.start()
    assert wait_for(lambda: c.engines is not None)
    assert wait_for(lambda: not _preload_thread_alive())
    assert loaded == ["gigaam-v3-e2e-rnnt@int8"]


def test_unloading_asks_the_interface_for_garbage_collection_instead_of_doing_it_in_a_timer_thread(app):
    c, events = app
    calls = []
    events.on_models_unloaded = lambda: calls.append(1)
    c.engines = object()
    assert c.unload_models() and calls == [1]


# ---------- QA: остановка, сохранение, подсказки, итоги ----------


def test_stop_reports_when_the_final_save_failed(app, monkeypatch):
    c, events = app
    monkeypatch.setattr(FakeSession, "stop", lambda self: None)  # диск полон: сохранить не удалось
    assert c.start_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert not events.finished and any("не сохранился" in e for e in events.errors)


def test_hints_are_not_left_running_when_the_recording_stops_while_starting(app, monkeypatch):
    c, _ = app
    started = []
    monkeypatch.setattr(Controller, "_start_assistant", lambda self: started.append(self.session))
    c.settings = Settings(transcripts_dir=c.settings.transcripts_dir, assistant_enabled=True)
    FakeSession.gate.clear()
    assert c.start_recording()
    original_set_state = c._set_state

    def stop_right_after_recording(state):
        original_set_state(state)
        if state == AppState.RECORDING:
            c.stop_recording()  # остановили ровно между «запись идёт» и запуском подсказок

    c._set_state = stop_right_after_recording
    FakeSession.gate.set()
    assert wait_for(lambda: c.state == AppState.IDLE)
    assert started == []


def test_same_chord_is_found_whatever_the_spelling():
    from govorilka.controller import _same_chord
    from govorilka.hotkeys import parse_chord

    assert _same_chord("Shift+Ctrl", parse_chord("ctrl + shift"))
    assert not _same_chord("ctrl+alt", parse_chord("ctrl+shift"))
    assert not _same_chord("бред", parse_chord("ctrl+shift"))


def test_summary_goes_into_its_own_file_even_if_a_new_recording_started(app, monkeypatch, tmp_path):
    from govorilka import summary
    from govorilka.transcript import Transcript, Utterance

    c, _ = app
    old = Transcript(datetime_now(), "Старый")
    old.add(Utterance("Я", 1.0, "Релиз в пятницу", 2.0, "mic"))
    c.transcript, c.last_file = old, tmp_path / "old.md"

    class Server:
        url, api_key = "http://127.0.0.1:1", "k"

        def __init__(self, *a):
            pass

        def wait_ready(self, **k):
            c.transcript, c.last_file = object(), tmp_path / "new.md"  # пока считали, началась новая запись

        def stop(self):
            pass

    monkeypatch.setattr(summary, "ensure_engine", lambda *a, **k: tmp_path)
    monkeypatch.setattr(summary, "ensure_model", lambda *a, **k: tmp_path)
    monkeypatch.setattr(summary, "LlamaServer", Server)
    monkeypatch.setattr(summary, "fit", lambda *a: ("ok", ""))
    monkeypatch.setattr(summary, "summarize", lambda *a, **k: "### Кратко\nРелиз в пятницу.")
    c.make_summary(lambda _s: None)
    assert "Релиз в пятницу." in (tmp_path / "old.md").read_text(encoding="utf-8")
    assert not (tmp_path / "new.md").exists()


def test_cancelled_summary_is_not_saved(app, monkeypatch, tmp_path):
    from govorilka import summary
    from govorilka.transcript import Transcript, Utterance

    c, _ = app
    talk = Transcript(datetime_now(), "")
    talk.add(Utterance("Я", 1.0, "Текст", 2.0, "mic"))
    c.transcript, c.last_file = talk, tmp_path / "t.md"
    cancel = threading.Event()

    class Server:
        def __init__(self, *a):
            pass

        def wait_ready(self, **k):
            pass

        def stop(self):
            pass

    def summarize(*a, **k):
        cancel.set()  # нажали «Отменить», пока модель отвечала
        return "### Кратко\nНе должно сохраниться."

    monkeypatch.setattr(summary, "ensure_engine", lambda *a, **k: tmp_path)
    monkeypatch.setattr(summary, "ensure_model", lambda *a, **k: tmp_path)
    monkeypatch.setattr(summary, "LlamaServer", Server)
    monkeypatch.setattr(summary, "fit", lambda *a: ("ok", ""))
    monkeypatch.setattr(summary, "summarize", summarize)
    with pytest.raises(summary.SummaryError, match="Отменено"):
        c.make_summary(lambda _s: None, cancel.is_set)
    assert not (tmp_path / "t.md").exists() and not talk.summary


def datetime_now():
    from datetime import datetime

    return datetime.now()


def test_open_path_times_out_in_russian(monkeypatch, tmp_path):
    # зависшая программа открытия раньше висела в потоке навсегда: теперь таймаут и русская ошибка
    import subprocess

    from govorilka.controller import open_path

    def hanging(*args, **kwargs):
        assert kwargs.get("timeout")  # без таймаута не вызываем
        raise subprocess.TimeoutExpired(args[0] if args else "xdg-open", 15)

    monkeypatch.setattr(controller_module.sys, "platform", "linux")  # на Windows ветка через os.startfile, subprocess не при делах
    monkeypatch.setattr(controller_module.subprocess, "run", hanging)
    with pytest.raises(OSError, match="не ответила"):
        open_path(tmp_path / "f.md")


def test_disk_room_error_survives_garbage_folder():
    # папка None от вызывающего: «диск не узнали» — не мешаем начинать, а не TypeError из statvfs
    assert controller_module._disk_room_error(None) is None
    assert controller_module._disk_room_error(123) is None
    assert controller_module._disk_room_error("нет-такой-папки") is None


def test_same_chord_survives_garbage_inputs():
    # комбинация/текст мусором — просто «не та», а не исключение из разбора
    from govorilka.controller import _same_chord

    assert _same_chord(None, None) is False
    assert _same_chord(123, None) is False
    assert _same_chord("ctrl+a", None) is False


def test_save_as_and_set_summary_survive_garbage(app):
    from govorilka.transcript import Utterance

    ctrl, _listener = app
    ctrl.transcript = Transcript(datetime(2026, 12, 19), "тест")
    ctrl.transcript.add(Utterance("Собеседник 1", 0, "текст", 2, "system", voice_id="v1"))
    # цель сохранения мусором: русская ValueError, а не AttributeError на suffix
    with pytest.raises(ValueError, match="Не указан файл"):
        ctrl.save_as(123)
    # итоги мусором: прежние не заменены, а не записаны числом в транскрипт
    assert ctrl.set_summary(123) is False
    assert ctrl.transcript.summary == ""


def test_screen_toggle_applies_live_only_when_changed_during_recording(app):
    # M1 шаг 6 (AC-13.1/13.2): чип/трей/настройки — один record_screen; смена во время записи
    # уходит в живую сессию один раз, прочие правки настроек экран не трогают
    from dataclasses import replace

    c, _listener = app
    assert c.start_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    session = FakeSession.created[-1]
    c.update_settings(replace(c.settings, participants="Аня"))  # экран не менялся — сессию не дёргаем
    assert session.screen_calls == []
    c.update_settings(replace(c.settings, record_screen=True))
    c.update_settings(replace(c.settings, record_screen=False))
    assert session.screen_calls == [True, False]


def _old_video(tmp_path):
    folder = tmp_path / "2025-01-01_10-00"
    folder.mkdir(exist_ok=True)
    (folder / "2025-01-01_10-00.mp4").write_bytes(b"video")
    (folder / "2025-01-01_10-00.md").write_text("# Старый", encoding="utf-8")
    return folder


def test_video_cleanup_at_app_start_once_a_day(app, tmp_path, monkeypatch):
    # M1 шаг 7 (FR-8/AC-8.2): при запуске видео старше срока удаляется один раз в сутки, транскрипт остаётся
    c, _events = app
    folder = _old_video(tmp_path)
    calls = []
    real_prune = controller_module.prune_old_videos

    def spy(root, days):
        calls.append(days)
        return real_prune(root, days)

    monkeypatch.setattr(controller_module, "prune_old_videos", spy)
    c.start()
    assert wait_for(lambda: not (folder / "2025-01-01_10-00.mp4").exists())
    assert (folder / "2025-01-01_10-00.md").exists()
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: c.state == AppState.RECORDING)
    assert len(calls) == 1  # в тот же день повторно не чистим
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


def test_video_cleanup_at_recording_start_and_never_setting(app, tmp_path):
    # проверка срабатывает и при старте записи; «никогда» (0 дней) чистку отключает полностью
    from dataclasses import replace

    c, _events = app
    folder = _old_video(tmp_path)
    c.update_settings(replace(c.settings, record_keep_days=0))
    c.start()
    time.sleep(0.2)
    assert (folder / "2025-01-01_10-00.mp4").exists()
    c.update_settings(replace(c.settings, record_keep_days=365, video_cleanup_on=""))
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: not (folder / "2025-01-01_10-00.mp4").exists())
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


def test_disk_low_dialog_goes_to_listener_and_garbage_means_stop(app):
    # M1 шаг 7 (AC-9.1/9.2): свободное место пробрасывается слушателю; только явное True — «продолжить»
    c, events = app
    events.disk_answers = [True, False, "да"]
    assert c._disk_low_dialog(123) is True
    assert c._disk_low_dialog(456) is False
    assert c._disk_low_dialog(789) is False
    assert events.disk_frees == [123, 456, 789]


def test_video_recovery_at_app_start_restores_crashed_part(app, tmp_path):
    # M1 шаг 9 (AC-16.2): следующий запуск находит осиротевший .part.mp4, восстанавливает видео
    # рядом с транскриптом и говорит об этом человеку
    import os
    import time as time_module

    import av
    import numpy as np

    c, events = app
    part = tmp_path / "2026-12-19_10-00.part.mp4"
    with av.open(str(part), mode="w") as container:
        stream = container.add_stream("libx264", rate=5)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        from fractions import Fraction

        stream.time_base = Fraction(1, 5)
        frame = av.VideoFrame.from_ndarray(np.full((48, 64, 3), 90, dtype=np.uint8), format="rgb24")
        frame.pts, frame.time_base = 0, stream.time_base
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    old = time_module.time() - 3600
    os.utime(part, (old, old))

    c.start()
    final = tmp_path / "2026-12-19_10-00.mp4"
    # ждём именно статусное событие, а не файл: поток восстановления сначала переименовывает
    # файл и пишет sidecar, и только потом зовёт listener.on_status. Проверка статуса сразу
    # после появления файла — гонка: на Windows-раннерах CI она месяцами роняла этот тест
    # (в summary оба assert'а выглядят одинаково — «assert False»), хотя восстановление
    # отрабатывало. Диагностика ниже — на случай, если восстановление не случится вовсе.
    if not wait_for(lambda: any("Восстановил" in text for text in events.statuses), timeout=10):
        import threading

        files = sorted(p.name for p in tmp_path.iterdir())
        threads = sorted(t.name for t in threading.enumerate())
        try:
            with av.open(str(part)) as container:
                vstream = next((s for s in container.streams if s.type == "video"), None)
                packets = sum(1 for packet in container.demux(vstream) if packet.size) if vstream else -1
                container.seek(0)
                first_frame = next(container.decode(vstream), None) is not None if vstream else None
            probe_report = f"packets={packets} first_frame={first_frame}"
        except Exception as exc:  # noqa: BLE001 — диагностика обязана доложить, а не упасть самой
            probe_report = f"probe_error={exc!r}"
        raise AssertionError(f"files={files} threads={threads} {probe_report}")
    assert final.exists()
    assert not part.exists()


# ---------- волна 0, шаг 3: задержка «сказал → текст» ----------


def test_recognition_delay_math_and_garbage():
    from govorilka.controller import recognition_delay_s

    assert recognition_delay_s(10.5, 9.5) == 1.0
    assert recognition_delay_s(10.0, 10.0) == 0.0
    assert recognition_delay_s(10.0, 10.4) == 0.0  # мелкое расхождение меток — ноль, а не минус
    assert recognition_delay_s(10.0, 20.0) == -1.0  # метки разошлись сильно — не верим
    assert recognition_delay_s(10000.0, 0.0) == -1.0  # абсурд — неизвестно
    assert recognition_delay_s(None, 1.0) == -1.0
    assert recognition_delay_s("x", 1.0) == -1.0
    assert recognition_delay_s(True, 0.0) == -1.0  # bool — не число здесь
    assert recognition_delay_s(float("nan"), 1.0) == -1.0
    assert recognition_delay_s(float("inf"), 1.0) == -1.0
    assert recognition_delay_s([], {}) == -1.0


def test_final_speech_reports_recognition_latency(app):
    from types import SimpleNamespace

    from govorilka.pipeline import TextEvent

    c, events = app
    final = TextEvent("mic", "Я", "final", "привет", 9.0, 9.5)
    c._on_session_text(final)  # сессии ещё нет — молчим и не падаем
    assert events.latencies == []
    c.session = SimpleNamespace(elapsed=lambda: 10.5)
    c._on_session_text(final)
    assert c.recognition_latency_s == 1.0 and events.latencies == [1.0]
    c._on_session_text(TextEvent("system", "Собеседник", "partial", "при", 10.0, 10.2))
    assert events.latencies == [1.0]  # незаконченные фразы не считаем
    c._on_session_text(TextEvent("note", "", "final", "Отметка", 10.5, 10.5))
    assert events.latencies == [1.0]  # служебные строки — не речь
    c.session = SimpleNamespace(elapsed=lambda: float("nan"))
    c._on_session_text(final)
    assert events.latencies == [1.0] and c.recognition_latency_s == 1.0  # мусор — прежнее значение цело


def test_recognition_latency_shows_median_of_recent_samples(app):
    # LT-1 шаг 0: критерий — медиана замеров, а не последнее случайное значение:
    # подпись обязана показывать медиану окна, а не «сколько вышло у этой фразы»
    from types import SimpleNamespace

    from govorilka.pipeline import TextEvent

    c, events = app
    now = [0.0]
    c.session = SimpleNamespace(elapsed=lambda: now[0])

    def final(end: float) -> None:
        c._on_session_text(TextEvent("mic", "Я", "final", "фраза", end, end))

    now[0] = 10.0
    final(9.0)  # задержка 1 с
    assert c.recognition_latency_s == 1.0 and events.latencies == [1.0]
    now[0] = 20.0
    final(10.0)  # задержка 10 с: медиана [1, 10] = 5.5, а не 10
    assert c.recognition_latency_s == 5.5
    now[0] = 12.0
    final(10.0)  # задержка 2 с: медиана [1, 10, 2] = 2 — выброс 10 опустил хвост в одиночку
    assert c.recognition_latency_s == 2.0 and events.latencies == [1.0, 5.5, 2.0]
    # окно скользящее (20): серия ровных замеров вытесняет старые — медиана следует за свежими
    for _ in range(25):
        now[0] += 10.0
        final(now[0] - 1.0)  # задержка 1 с
    assert c.recognition_latency_s == 1.0
    assert events.latencies[-1] == 1.0
    assert len(c._latency_samples) == 20
    # новая запись начинается с чистого окна: медиана прошлого созвона сюда не течёт
    assert c.start_recording("Планёрка")
    assert c._latency_samples == [] and c.recognition_latency_s == -1.0
    assert wait_for(lambda: c.state == AppState.RECORDING)
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


def test_recording_start_resets_recognition_latency(app):
    c, events = app
    c.recognition_latency_s = 2.5  # остаток прошлой записи
    assert c.start_recording("Планёрка")
    assert c.recognition_latency_s == -1.0 and events.latencies == [-1.0]
    assert wait_for(lambda: c.state == AppState.RECORDING)  # стартовый поток успел открыть сессию
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


# ---------- LT-2 шаг 2: облачный движок перевода ----------


def test_cloud_translator_uses_assistant_endpoint_and_direction(app, monkeypatch):
    # LT-2: облачный переводчик берёт адрес/модель/ключ из того же места, что подсказки (assistant_endpoint)
    from dataclasses import replace

    from govorilka.assistant import ChatEndpoint
    from govorilka.translate import CloudTranslator

    c, _events = app
    monkeypatch.setattr(c, "assistant_endpoint", lambda: ChatEndpoint("https://example.com/v1", "модель", "ключ"))
    translator = c._cloud_translator()
    assert isinstance(translator, CloudTranslator) and translator.lang == "en"
    c.settings = replace(c.settings, translate_direction="en-ru")
    assert c._cloud_translator().lang == "ru"


def test_cloud_translator_without_key_is_a_clean_russian_error(app, monkeypatch):
    # AC-T1.2: облако включено, ключа нет — понятная ошибка фабрики, никакого похода в сеть
    from govorilka.translate import TranslateError

    c, _events = app
    monkeypatch.setattr(controller_module.secrets_store, "get_secret", lambda name: "")
    with pytest.raises(TranslateError, match="ключ"):
        c._cloud_translator()


def test_recording_passes_cloud_factory_only_for_cloud_engine(app):
    # LT-2 шаг 2: локальный движок — штатный путь сессии (фабрики нет); облачный — фабрика контроллера
    from dataclasses import replace

    c, _events = app
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: c.state == AppState.RECORDING)
    assert FakeSession.created[-1].translator_factory is None
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE and not c.busy)
    c.settings = replace(c.settings, translate_engine="cloud")
    assert c.start_recording("Планёрка")
    assert wait_for(lambda: c.state == AppState.RECORDING)
    assert callable(FakeSession.created[-1].translator_factory)
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE)


def test_noise_suppression_toggle_applies_live_only_when_changed_during_recording(app):
    # волна 1: шумоподавление переключается на лету (как экран); без изменения настройки сессию не дёргаем
    from dataclasses import replace

    c, _listener = app
    assert c.start_recording()
    assert wait_for(lambda: c.state == AppState.RECORDING)
    session = FakeSession.created[-1]
    c.update_settings(replace(c.settings, participants="Аня"))  # шумодав не менялся — сессию не дёргаем
    assert session.noise_calls == []
    c.update_settings(replace(c.settings, noise_suppression=True))
    c.update_settings(replace(c.settings, noise_suppression=True))  # без изменения — повторно не зовём
    c.update_settings(replace(c.settings, noise_suppression=False))
    assert session.noise_calls == [True, False]
    c.stop_recording()
    assert wait_for(lambda: c.state == AppState.IDLE and not c.busy)


def test_save_as_obsidian_writes_frontmatter_and_wikilinks(app, tmp_path):
    # волна 3 (Q6): вариант .md для Obsidian/Notion — тот же файл, параметром
    from govorilka.transcript import Utterance

    c, _ = app
    c.transcript = Transcript(datetime(2026, 12, 19, 12, 30), "Планёрка")
    c.transcript.add(Utterance("Анна", 1.0, "Привет.", 2.0, "system", "Анна"))
    target = tmp_path / "разговор.md"
    assert c.save_as(target, obsidian=True).startswith("Сохранено")
    text = target.read_text(encoding="utf-8")
    assert text.startswith("---\n") and "[[Анна]]" in text
    plain = tmp_path / "обычный.md"
    c.save_as(plain)  # без параметра — прежний обычный markdown, как всегда
    assert not plain.read_text(encoding="utf-8").startswith("---")


def test_markdown_for_export_guards_empty_transcript(app):
    # волна 3 (Q6): текст для PDF берёт контроллер; пусто — та же ошибка, что у save_as
    c, _ = app
    with pytest.raises(ValueError, match="Пока нечего сохранять"):
        c.markdown_for_export()


def test_save_as_package_zip_includes_sidecar_video(app, tmp_path):
    # волна 3 (Q5): пакет созвона — видео подхватывается по sidecar рядом с файлом транскрипта
    import zipfile

    from govorilka.screenrec import RecordingInfo, write_sidecar
    from govorilka.transcript import Utterance

    c, _ = app
    c.transcript = Transcript(datetime(2026, 12, 19, 12, 30), "Планёрка")
    c.transcript.add(Utterance("Я", 1.0, "Начинаем.", 2.0, "mic", "Я"))
    md = tmp_path / "2026-12-19_12-30.md"
    md.write_text("# Планёрка\n", encoding="utf-8")
    mp4 = tmp_path / "2026-12-19_12-30.mp4"
    mp4.write_bytes(b"\x00\x00\x00\x18ftypmp42fake")
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=10,
                                    frames_dropped=0, started_at=0.0))
    c.last_file = md
    target = tmp_path / "пакет.zip"
    assert c.save_as(target).startswith("Сохранено")
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
    assert mp4.name in names and any(name.endswith(".docx") for name in names) and any(name.endswith(".md") for name in names)


def test_save_as_package_without_sidecar_video_has_no_mp4(app, tmp_path):
    # волна 3 (Q5): без sidecar/видео пакет собирается из транскрипта и Word — без падений
    import zipfile

    from govorilka.transcript import Utterance

    c, _ = app
    c.transcript = Transcript(datetime(2026, 12, 19, 12, 30), "Планёрка")
    c.transcript.add(Utterance("Я", 1.0, "Начинаем.", 2.0, "mic", "Я"))
    target = tmp_path / "пакет.zip"
    assert c.save_as(target).startswith("Сохранено")
    with zipfile.ZipFile(target) as archive:
        assert all(not name.endswith(".mp4") for name in archive.namelist())
