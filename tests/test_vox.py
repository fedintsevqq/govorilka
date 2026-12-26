"""Волна 2 (Q5): голосовой ассистент Vox — разбор фраз и исполнение команд контроллером."""
from __future__ import annotations

import pytest

from govorilka import controller as controller_module
from govorilka import vox
from govorilka.controller import AppState, Controller
from govorilka.memory import MemoryAnswer
from govorilka.config import Settings
from govorilka.summary import SummaryError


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


class FakeHotkeys:
    def __init__(self):
        self.chord = "unset"

    def set_chord(self, chord):
        self.chord = chord

    def start(self):
        pass

    def stop(self):
        pass


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    listener = Listener()
    return Controller(listener, Settings(transcripts_dir=str(tmp_path)), hotkeys=FakeHotkeys()), listener


# ---------- разбор фраз ----------

@pytest.mark.parametrize("phrase,action", [
    ("Вокс, начни запись", "record_start"),
    ("начни запись", "record_start"),
    ("включи запись", "record_start"),
    ("start recording", "record_start"),
    ("begin recording", "record_start"),
    ("останови запись", "record_stop"),
    ("остановить запись", "record_stop"),
    ("закончи запись", "record_stop"),
    ("stop recording", "record_stop"),
    ("Vox, stop recording", "record_stop"),
    ("сделай итоги", "summary"),
    ("подведи итоги", "summary"),
    ("эй, вокс, сделай итоги", "summary"),
    ("make a summary", "summary"),
    ("summarize this call", "summary"),
    ("отметка", "mark"),
    ("отметь момент", "mark"),
    ("mark this", "mark"),
    ("пауза", "pause"),
    ("поставь запись на паузу", "pause"),
    ("pause", "pause"),
    ("что ты умеешь", "help"),
    ("help", "help"),
])
def test_parse_obvious_commands(phrase, action):
    assert vox.parse(phrase).action == action


@pytest.mark.parametrize("phrase", [
    "что мы решили про бюджет?",
    "найди, что решили про отпуска",
    "find what we decided about the budget",
    "что договорились с клиентом про сроки?",
])
def test_parse_memory_questions(phrase):
    cmd = vox.parse(phrase)
    assert cmd.action == "memory"
    assert cmd.arg  # вопрос целиком уходит в память — тема внутри есть


def test_parse_memory_keeps_the_topic():
    assert "бюджет" in vox.parse("что мы решили про бюджет?").arg


@pytest.mark.parametrize("garbage", ["", "   ", None, 123, 4.5, [], "абракадабра квакум"])
def test_parse_survives_garbage(garbage):
    assert vox.parse(garbage).action == "unknown"


# ---------- исполнение в контроллере ----------

def test_vox_help_and_unknown(app):
    c, _listener = app
    help_text = c.vox_command("что ты умеешь", lambda _t: None)
    assert "запись" in help_text.lower()
    assert "итог" in help_text.lower()
    unknown = c.vox_command("абракадабра", lambda _t: None)
    assert "Не понял" in unknown
    assert "умеешь" in unknown


def test_vox_survives_garbage(app):
    c, _listener = app
    for garbage in (None, 123, "", "   "):
        assert "Не понял" in c.vox_command(garbage, lambda _t: None)


def test_vox_record_start_stop(app):
    c, _listener = app
    started = []
    c.start_recording = lambda title="": started.append(title) or True  # type: ignore[method-assign]
    assert c.vox_command("вокс, начни запись", lambda _t: None) == "Записываю."
    assert started == [""]

    assert c.vox_command("останови запись", lambda _t: None) == "Запись не идёт."

    c._set_state(AppState.RECORDING)
    assert c.vox_command("начни запись", lambda _t: None) == "Запись уже идёт."
    stopped = []
    c.stop_recording = lambda: stopped.append(True)  # type: ignore[method-assign]
    assert c.vox_command("останови запись", lambda _t: None) == "Запись остановлена, сохраняю."
    assert stopped == [True]


def test_vox_mark_needs_recording(app):
    c, _listener = app
    assert "во время записи" in c.vox_command("отметка", lambda _t: None)


def test_vox_summary(app):
    c, _listener = app
    c.make_summary = lambda on_status, cancelled=lambda: False: "Итоги: бюджет утверждён"  # type: ignore[method-assign]
    assert c.vox_command("сделай итоги", lambda _t: None) == "Итоги готовы."

    def failing(on_status, cancelled=lambda: False):
        raise SummaryError("Пока не о чем подводить итоги")

    c.make_summary = failing  # type: ignore[method-assign]
    assert c.vox_command("сделай итоги", lambda _t: None) == "Пока не о чем подводить итоги"


def test_vox_memory_answer(app):
    c, _listener = app
    seen = []

    def fake_ask(question, on_status, cancelled=lambda: False):
        seen.append(question)
        return MemoryAnswer("Бюджет утвердили в марте [10.03.2026 · 1:00].", ())

    c.memory_ask = fake_ask  # type: ignore[method-assign]
    answer = c.vox_command("вокс, что мы решили про бюджет?", lambda _t: None)
    assert answer.startswith("Бюджет утвердили")
    assert seen and "бюджет" in seen[0].lower()
