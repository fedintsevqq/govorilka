"""Этап 1: голосовые команды «Вокс» из микрофона «Я» во время созвона.

Строгий разбор (только начало фразы), исполнение контроллером (отметка/задача/подсказка)
и перехват в сессии: служебная фраза не попадает ни в транскрипт, ни в ленту.
"""
from __future__ import annotations

import pytest

from govorilka import controller as controller_module
from govorilka import voice_commands
from govorilka.config import SOURCE_MARK, SOURCE_NOTE, SOURCE_SYSTEM, Settings
from govorilka.controller import Controller
from govorilka.transcript import Transcript, Utterance


# ---------- разбор: строгое начало фразы ----------

@pytest.mark.parametrize("phrase", [
    "Вокс, отметка",
    "вокс отметка",
    "Вокс, поставь отметку",
    "Вокс, закладка",
    "Бокс, отметка",
    "Воск, поставь отметку",
    "Эй Вокс, отметка",
    "эй вокс отметка",
    "Вокс: отметка",
])
def test_mark_command(phrase):
    cmd = voice_commands.detect(phrase)
    assert cmd is not None and cmd.action == "mark"


def test_mark_with_note_text():
    cmd = voice_commands.detect("Вокс, отметка про бюджет")
    assert cmd is not None and cmd.action == "mark" and cmd.arg == "про бюджет"


@pytest.mark.parametrize("phrase,arg", [
    ("Вокс, запиши задачу: отправить отчёт", "отправить отчёт"),
    ("Вокс, запиши задачу отправить отчёт", "отправить отчёт"),
    ("вокс задача: позвонить Анне", "позвонить Анне"),
    ("Эй Вокс, запиши задачу: проверить билд к 15:00", "проверить билд к 15:00"),
])
def test_task_command(phrase, arg):
    cmd = voice_commands.detect(phrase)
    assert cmd is not None and cmd.action == "task" and cmd.arg == arg


@pytest.mark.parametrize("phrase", [
    "Вокс, что решили?",
    "Вокс, что решили",
    "Вокс, подскажи",
    "Вокс, подсказка",
    "Бокс, подскажи, что решили",
])
def test_hint_command(phrase):
    cmd = voice_commands.detect(phrase)
    assert cmd is not None and cmd.action == "hint"


def test_bare_wake_and_unknown():
    bare = voice_commands.detect("Вокс")
    assert bare is not None and bare.action == "wake"
    unknown = voice_commands.detect("Вокс, сделай кофе")
    assert unknown is not None and unknown.action == "unknown" and unknown.arg == "сделай кофе"


@pytest.mark.parametrize("phrase", [
    "я сказал вокс и отметка",
    "мы обсуждали бокс на тренировке",
    "скажите «вокс, отметка» погромче",
    "отметка в журнале",
    "запиши задачу на завтра",
    "что решили по бюджету?",
    "подскажи мне",
    "",
    "   ",
])
def test_not_commands(phrase):
    assert voice_commands.detect(phrase) is None


@pytest.mark.parametrize("junk", [None, 42, object(), ["Вокс, отметка"]])
def test_detect_garbage(junk):
    assert voice_commands.detect(junk) is None


def test_parse_rest_for_button_flow():
    task = voice_commands.parse_rest("запиши задачу: купить молоко")
    assert task is not None and task.action == "task" and task.arg == "купить молоко"
    hint = voice_commands.parse_rest("что решили?")
    assert hint is not None and hint.action == "hint"
    assert voice_commands.parse_rest("сделай итоги") is None  # не наша команда — пусть Vox разберёт сам
    assert voice_commands.parse_rest("") is None
    assert voice_commands.parse_rest(None) is None


# ---------- контроллер: исполнение ----------

class Listener:
    def __init__(self):
        self.statuses: list[str] = []

    def on_state(self, state):
        pass

    def on_status(self, text):
        self.statuses.append(text)

    def on_text(self, event):
        pass

    def on_translation(self, utterance):
        pass

    def on_recognition_latency(self, seconds):
        pass

    def on_level(self, source, level):
        pass

    def on_transcript(self, transcript, path):
        pass

    def on_file_progress(self, value):
        pass

    def on_error(self, text):
        pass

    def on_permission(self, error):
        pass

    def on_hotkey(self):
        pass

    def on_hotkey_release(self):
        pass

    def on_finished(self, path, message):
        pass

    def on_update(self, info=None, error=None):
        pass

    def on_models_unloaded(self):
        pass

    def on_dictation(self, phase):
        pass

    def on_dictation_text(self, text):
        pass

    def on_assistant(self, kind, text):
        pass

    def on_disk_low(self, free_bytes):
        return True


class FakeSession:
    def __init__(self):
        self.marks: list[str] = []
        self.notes: list[str] = []
        self.transcript = None

    def add_mark(self, text="Отметка"):
        self.marks.append(text)
        if self.transcript is not None:
            self.transcript.add(Utterance("", 900.0, text, 900.0, SOURCE_MARK))

    def add_note(self, text):
        self.notes.append(text)
        if self.transcript is not None:
            self.transcript.add(Utterance("", 900.0, text, 900.0, SOURCE_NOTE))

    def elapsed(self):
        return 900.0


class FakeAssistant:
    def __init__(self):
        self.calls: list[tuple[str, list[str]]] = []

    def ask_context(self, question, context):
        self.calls.append((question, list(context)))


class FakeHotkeys:
    def set_chord(self, chord):
        pass

    def start(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    listener = Listener()
    ctl = Controller(listener, Settings(transcripts_dir=str(tmp_path)), hotkeys=FakeHotkeys())
    ctl.session = FakeSession()
    ctl.transcript = None
    return ctl, listener


@pytest.fixture
def live(app):
    ctl, listener = app
    from datetime import datetime

    ctl.transcript = Transcript(datetime(2026, 1, 12, 10, 0))
    ctl.session.transcript = ctl.transcript
    ctl.transcript.add(Utterance("Анна", 100.0, "Старая тема про отпуска", 130.0, SOURCE_SYSTEM))
    ctl.transcript.add(Utterance("Я", 800.0, "Решили поднять ценник", 830.0, SOURCE_SYSTEM))
    ctl.transcript.add(Utterance("Борис", 850.0, "Договорились созвониться в пятницу", 880.0, SOURCE_SYSTEM))
    return ctl, listener


def test_mark_executes(live):
    ctl, _ = live
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, отметка"))
    assert ctl.session.marks == ["Отметка"]
    assert "★" in answer


def test_mark_with_text_executes(live):
    ctl, _ = live
    ctl.handle_voice_command(voice_commands.detect("Вокс, отметка про бюджет"))
    assert ctl.session.marks == ["про бюджет"]


def test_task_recorded_and_marked_voice(live):
    ctl, _ = live
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, запиши задачу: отправить отчёт"))
    assert ctl.voice_tasks == ["отправить отчёт"]
    assert ctl.session.notes == ["Задача голосом: отправить отчёт"]
    assert "Записал" in answer


def test_task_without_text_asks_again(live):
    ctl, _ = live
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, запиши задачу:"))
    assert ctl.voice_tasks == []
    assert ctl.session.notes == []
    assert "задачу" in answer.lower()


def test_voice_tasks_land_in_summary(live):
    ctl, _ = live
    ctl.handle_voice_command(voice_commands.detect("Вокс, запиши задачу: отправить отчёт"))
    ctl.handle_voice_command(voice_commands.detect("Вокс, запиши задачу: позвонить Анне"))
    merged = ctl.with_voice_tasks("## Кратко\n\nВсё обсудили.")
    assert "отправить отчёт" in merged and "позвонить Анне" in merged
    assert "создано голосом" in merged
    # второй проход не дублирует раздел
    assert ctl.with_voice_tasks(merged) == merged


def test_hint_uses_last_two_minutes(live):
    ctl, _ = live
    fake = FakeAssistant()
    ctl._assistant = fake
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, что решили?"))
    assert fake.calls, "подсказка должна уйти в движок подсказок"
    _question, context = fake.calls[0]
    joined = "\n".join(context)
    assert "ценник" in joined and "пятницу" in joined
    assert "отпуска" not in joined  # реплика старше двух минут в контекст не идёт
    assert "Подсказка" in answer


def test_hint_without_assistant_explains(live):
    ctl, _ = live
    ctl._assistant = None
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, подскажи"))
    assert "подсказ" in answer.lower()


def test_unknown_command_shows_help(live):
    ctl, _ = live
    answer = ctl.handle_voice_command(voice_commands.detect("Вокс, сделай кофе"))
    assert "Вокс" in answer and ctl.session.marks == [] and ctl.session.notes == []


def test_button_flow_reaches_new_commands(live):
    ctl, _ = live
    spoken = ctl.vox_command("запиши задачу: купить молоко", lambda _t: None)
    assert ctl.voice_tasks == ["купить молоко"]
    assert "Записал" in spoken


# ---------- сессия: перехват до транскрипта ----------

def test_session_intercepts_mic_command_before_transcript():
    from govorilka.config import SOURCE_MIC
    from govorilka.pipeline import TextEvent
    from govorilka.session import Session

    seen: list = []
    events: list = []
    session = object.__new__(Session)
    session.transcript = Transcript(__import__("datetime").datetime(2026, 1, 12, 10, 0))
    settings = Settings(capture_mic=True, echo_filter=False)
    session._settings = settings
    import threading

    session._voice_on = threading.Event()
    session._voice_on.set()
    session._on_voice_command = lambda cmd, ev: seen.append((cmd, ev))
    session._on_text = lambda ev: events.append(ev)
    session._diarizers = {}
    session._lock = threading.Lock()

    class Saver:
        def save(self):
            pass

    session.saver = Saver()
    session._enqueue_translation = lambda u: None  # noqa: SLF001
    session._assign_participants = lambda: None  # noqa: SLF001

    session._handle_text(TextEvent(SOURCE_MIC, "Я", "final", "Вокс, отметка", 10.0, 12.0))
    assert seen and seen[0][0].action == "mark"
    assert session.transcript.utterances == []  # служебная фраза в транскрипт не попала
    # в ленту репликой не ушла: единственный сигнал наружу — discard, сбрасывающий partial-превью
    assert len(events) == 1 and events[0].kind == "discard" and events[0].text == ""

    # собеседник не перехватывается: слушаем только свой микрофон
    seen.clear()
    session._handle_text(TextEvent(SOURCE_SYSTEM, "Анна", "final", "Вокс, отметка", 20.0, 22.0))
    assert seen == []
    assert len(session.transcript.utterances) == 1

    # выключенный тумблер — обычная реплика, как раньше
    seen.clear()
    session._voice_on.clear()
    session._handle_text(TextEvent(SOURCE_MIC, "Я", "final", "Вокс, отметка", 30.0, 32.0))
    assert seen == []
    assert len(session.transcript.utterances) == 2


def test_note_source_tasks_visible_in_transcript(live):
    ctl, _ = live
    ctl.handle_voice_command(voice_commands.detect("Вокс, запиши задачу: отправить отчёт"))
    notes = [u for u in ctl.transcript.utterances if u.source == SOURCE_NOTE]
    assert notes and "отправить отчёт" in notes[0].text
    marks = [u for u in ctl.transcript.utterances if u.source == SOURCE_MARK]
    assert marks == []  # FakeSession отметку в транскрипт не пишет — это дело настоящей сессии
