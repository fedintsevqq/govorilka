"""Диктовка в любое поле: горячая клавиша, запись по фразам, контроллер и вставка у курсора."""

import threading
import time

import numpy as np
import pytest

from govorilka.audio_base import AudioChunk, DeviceInfo
from govorilka.dictation import Dictation, join_phrases
from govorilka.hotkeys import HotkeyWatcher, KeySnapshot, parse_chord
from govorilka.vad import EnergyDetector


def snap(mods="", keys=""):
    return KeySnapshot(frozenset(m for m in mods.split("+") if m), frozenset(k for k in keys.split("+") if k))


class ScriptedKeyboard:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)

    def snapshot(self):
        return self._snapshots.pop(0) if len(self._snapshots) > 1 else self._snapshots[0]


def wait_for(condition, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


def run_watcher(snapshots):
    events = []
    clock = iter(x * 0.2 for x in range(10_000))
    watcher = HotkeyWatcher(
        lambda: events.append("menu"),
        keyboard=ScriptedKeyboard(snapshots),
        clock=lambda: next(clock),
        on_dictate_start=lambda: events.append("start"),
        on_dictate_stop=lambda cancelled: events.append("cancel" if cancelled else "stop"),
    )
    watcher.set_dictation_chord(parse_chord("ctrl+alt"))
    watcher.start()
    wait_for(lambda: len(events) >= 2, timeout=1.5)
    time.sleep(0.2)
    watcher.stop()
    return events


# ---------- горячая клавиша ----------


def test_dictation_starts_after_a_short_hold_and_stops_when_one_key_is_released():
    events = run_watcher([snap("ctrl+alt")] * 3 + [snap("ctrl")] * 3 + [snap()])
    assert events == ["start", "stop"]  # отпустили одну клавишу — диктовка кончилась, не дожидаясь второй


def test_typing_while_holding_the_chord_cancels_dictation():
    events = run_watcher([snap("ctrl+alt")] * 3 + [snap("ctrl+alt", "c")] * 2 + [snap()])
    assert events == ["start", "cancel"]  # Ctrl+Alt+C — это сочетание, а не диктовка: текст не вставляем


@pytest.mark.parametrize("interrupt", ["pause", "turn_off"])
def test_dictation_is_cancelled_when_the_watcher_pauses_or_dictation_is_turned_off(interrupt):
    # раньше микрофон писал до предела в 2 минуты и вставлял текст туда, где окажется курсор
    events = []
    clock = iter(x * 0.2 for x in range(10_000))
    watcher = HotkeyWatcher(
        lambda: None, keyboard=ScriptedKeyboard([snap("ctrl+alt")]), clock=lambda: next(clock),
        on_dictate_start=lambda: events.append("start"),
        on_dictate_stop=lambda cancelled: events.append("cancel" if cancelled else "stop"),
        external_ticks=True,
    )
    watcher.set_dictation_chord(parse_chord("ctrl+alt"))
    for _ in range(4):
        watcher.tick()
    assert events == ["start"]
    watcher.pause() if interrupt == "pause" else watcher.set_dictation_chord(None)
    assert events == ["start", "cancel"]


def test_a_quick_tap_does_not_start_dictation():
    events = run_watcher([snap("ctrl+alt"), snap()] * 3)
    assert events == []


# ---------- запись по фразам ----------


class FakeRecognizer:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, skip_if_busy=False):
        self.calls.append(len(audio))
        return f"фраза {len(self.calls)}."


class FakeVad:
    def detector(self):
        return EnergyDetector()


class FakeEngines:
    def __init__(self):
        self.recognizer = FakeRecognizer()
        self.vad = FakeVad()


class FakeCapture:
    def __init__(self, out, script):
        self.stopped = threading.Event()
        self._thread = threading.Thread(target=self._play, args=(out, script), daemon=True)
        self._thread.start()

    def _play(self, out, script):
        t = 0.0
        for chunk in script:
            if self.stopped.is_set():
                return
            out.put(AudioChunk(chunk, t))
            t += len(chunk) / 16_000

    def stop(self):
        self.stopped.set()

    def is_alive(self):
        return not self.stopped.is_set()


class FakeAudio:
    def __init__(self, script):
        self.script = script
        self.capture = None

    def default_mic(self):
        return DeviceInfo(0, "mic", 16_000, 1)

    def open_capture(self, device, out):
        self.capture = FakeCapture(out, self.script)
        return self.capture


def speech_script(*parts):
    """Куски по 0.1 с: «говорим» громким шумом, «молчим» тишиной."""
    rng = np.random.default_rng(1)
    chunks = []
    for kind, seconds in parts:
        for _ in range(int(seconds * 10)):
            if kind == "speech":
                chunks.append((rng.standard_normal(1600) * 0.2).astype(np.float32))
            else:
                chunks.append(np.zeros(1600, dtype=np.float32))
    return chunks


def test_phrases_are_recognised_while_speaking_and_the_last_one_after_release():
    engines = FakeEngines()
    audio = FakeAudio(speech_script(("silence", 0.5), ("speech", 1.5), ("silence", 1.2), ("speech", 1.0)))
    levels = []
    dictation = Dictation(engines, audio, on_level=levels.append)
    dictation.start()
    assert wait_for(lambda: len(engines.recognizer.calls) == 1)  # первая фраза распознана, пока ещё говорим
    time.sleep(0.4)
    text = dictation.finish()  # вторая фраза оборвана отпусканием: её дораспознаём
    assert text == "фраза 1. фраза 2."
    assert max(levels) > 0.1 and audio.capture.stopped.is_set()


def test_one_failed_phrase_does_not_lose_the_rest_of_the_dictation():
    # последняя фраза оборвалась на отпускании клавиши и модель на ней упала:
    # уже распознанный текст всё равно должен дойти до вставки
    class FlakyRecognizer(FakeRecognizer):
        def transcribe(self, audio, skip_if_busy=False):
            self.calls.append(len(audio))
            if len(self.calls) == 2:
                raise RuntimeError("модель споткнулась")
            return f"фраза {len(self.calls)}."

    engines = FakeEngines()
    engines.recognizer = FlakyRecognizer()
    audio = FakeAudio(speech_script(("silence", 0.5), ("speech", 1.5), ("silence", 1.2), ("speech", 1.0)))
    dictation = Dictation(engines, audio)
    dictation.start()
    assert wait_for(lambda: len(engines.recognizer.calls) == 1)
    time.sleep(0.4)
    assert dictation.finish() == "фраза 1."
    assert len(engines.recognizer.calls) == 2


def test_silence_gives_empty_text():
    dictation = Dictation(FakeEngines(), FakeAudio(speech_script(("silence", 1.0))))
    dictation.start()
    time.sleep(0.3)
    assert dictation.finish() == ""


def test_dictation_stops_itself_at_the_limit():
    limited = threading.Event()
    dictation = Dictation(FakeEngines(), FakeAudio(speech_script(("speech", 3.0))), max_s=0.5, on_limit=limited.set)
    dictation.start()
    assert limited.wait(3)
    dictation.cancel()


def test_join_phrases_skips_empty_pieces():
    assert join_phrases(["Привет.", "", "  ", "Как дела?"]) == "Привет. Как дела?"


# ---------- контроллер ----------


class Listener:
    def __init__(self):
        self.phases, self.texts, self.errors = [], [], []

    def __getattr__(self, name):
        return lambda *a, **k: None

    def on_dictation(self, phase):
        self.phases.append(phase)

    def on_dictation_text(self, text):
        self.texts.append(text)

    def on_error(self, text):
        self.errors.append(text)


class NoHotkeys:
    def set_chord(self, chord): ...
    def start(self): ...
    def stop(self): ...


class StubGate:
    """Гейт в тестах всегда считает, что человек заговорил."""

    def __init__(self, audio=None, on_level=None):
        self.preroll = []

    def wait(self, released):
        return True


class StubDictation:
    created = []

    def __init__(self, engines, on_level=None, on_limit=None, preroll=None):
        self.finished = self.cancelled = False
        self.preroll = preroll
        StubDictation.created.append(self)

    def start(self):
        time.sleep(0.05)

    def finish(self):
        self.finished = True
        return "Купить хлеб."

    def cancel(self):
        self.cancelled = True


@pytest.fixture
def controller(tmp_path, monkeypatch):
    from govorilka import controller as controller_module
    from govorilka.config import Settings

    StubDictation.created = []
    monkeypatch.setattr(controller_module, "Dictation", StubDictation)
    monkeypatch.setattr(controller_module, "SpeechGate", StubGate)
    listener = Listener()
    c = controller_module.Controller(listener, Settings(transcripts_dir=str(tmp_path)), hotkeys=NoHotkeys())
    monkeypatch.setattr(c, "_ensure_engines", lambda: object())
    return c, listener


def test_controller_hands_the_text_over_after_release(controller):
    c, listener = controller
    c.start_dictation()
    assert wait_for(lambda: "listening" in listener.phases)
    c.stop_dictation()
    assert wait_for(lambda: listener.texts == ["Купить хлеб."])
    assert wait_for(lambda: listener.phases[-1] == "")
    assert "recognizing" in listener.phases and c._dictation_run is None


def test_dictation_never_enters_loading_when_models_preloaded(controller):
    # волна 0: предзагрузка при старте-app сделала модели — пилюля диктовки не показывает «Загружаю модель…»
    c, listener = controller
    c.engines = object()  # результат предзагрузки (Controller.start, волна 0 шаг 1)
    c.start_dictation()
    assert wait_for(lambda: "listening" in listener.phases)
    c.stop_dictation()
    assert wait_for(lambda: listener.texts == ["Купить хлеб."])
    assert wait_for(lambda: listener.phases[-1] == "")
    assert "loading" not in listener.phases


def test_dictation_enters_loading_until_models_ready(controller):
    # обратная сторона: пока моделей нет, фаза loading честно показывается (диктовка дождётся)
    c, listener = controller
    assert c.engines is None
    c.start_dictation()
    assert wait_for(lambda: "loading" in listener.phases)
    c.stop_dictation()
    assert wait_for(lambda: listener.phases[-1] == "")


def test_release_before_the_microphone_opened_still_gives_text(controller):
    c, listener = controller
    c.start_dictation()
    c.stop_dictation()  # отпустили сразу, микрофон ещё открывался
    assert wait_for(lambda: listener.texts == ["Купить хлеб."])


def test_typing_cancels_without_pasting(controller):
    c, listener = controller
    c.start_dictation()
    assert wait_for(lambda: "listening" in listener.phases)
    c.stop_dictation(cancelled=True)
    assert wait_for(lambda: listener.phases[-1] == "")
    assert listener.texts == [] and StubDictation.created[0].cancelled


def test_models_are_not_unloaded_while_dictating(controller):
    c, listener = controller
    c.engines = object()
    c.start_dictation()
    assert wait_for(lambda: "listening" in listener.phases)
    assert c.unload_models() is False
    c.stop_dictation()
    assert wait_for(lambda: listener.phases[-1] == "")


def test_dictation_with_the_same_chord_as_recording_is_refused(tmp_path):
    from govorilka.config import Settings
    from govorilka.controller import Controller

    class Hotkeys(NoHotkeys):
        dictation = "unset"

        def set_dictation_chord(self, chord):
            Hotkeys.dictation = chord

    listener = Listener()
    statuses = []
    listener.on_status = statuses.append
    Controller(listener, Settings(transcripts_dir=str(tmp_path), hotkey="ctrl+alt", dictation_hotkey="alt+ctrl"), hotkeys=Hotkeys())
    assert Hotkeys.dictation is None and "та же комбинация" in statuses[-1]
    Controller(listener, Settings(transcripts_dir=str(tmp_path), hotkey="ctrl+shift", dictation_hotkey="ctrl+alt"), hotkeys=Hotkeys())
    assert Hotkeys.dictation == parse_chord("ctrl+alt")



# ---------- речь грузит модели, тишина — нет ----------

def test_the_gate_starts_on_speech_and_keeps_the_sound():
    from govorilka.dictation import SpeechGate

    audio = FakeAudio(speech_script(("silence", 0.3), ("speech", 0.5)))
    gate = SpeechGate(audio)
    assert gate.wait(lambda: False) is True
    assert gate.preroll  # накопленный звук достаётся диктовке и не теряется, пока грузились модели


def test_the_gate_cancels_when_the_chord_is_released_silently():
    from govorilka.dictation import SpeechGate

    gate = SpeechGate(FakeAudio(speech_script(("silence", 1.0))))
    assert gate.wait(lambda: True) is False  # отпустили сразу и молча — случайное нажатие


def test_the_gate_survives_garbage_audio_level_and_released():
    # звук мусором — своя система звука при старте; проверка отпускания мусором — молча «нет»
    from govorilka.dictation import SpeechGate

    gate = SpeechGate(audio=object(), on_level=123)
    assert gate._audio is None
    gate._on_level(0.5)  # обработчик мусором заменён тихим, а не TypeError в ожидании
    assert gate.wait(123) is False


def test_dictation_second_start_is_ignored_and_finish_before_start_is_empty():
    # повторный старт: поток чтения запускается один раз, а не RuntimeError «threads can only be started once»;
    # завершение до старта — пустой текст, а не падение
    fresh = Dictation(FakeEngines(), FakeAudio([]))
    assert fresh.finish() == ""
    dictation = Dictation(FakeEngines(), FakeAudio(speech_script(("silence", 0.2))))
    dictation.start()
    try:
        dictation.start()
    finally:
        dictation.finish()


def test_the_gate_starts_dictation_without_words_after_a_long_hold(monkeypatch):
    from govorilka import dictation as dictation_module

    monkeypatch.setattr(dictation_module, "GATE_CANCEL_S", 0.0)  # держали долго — диктовку ждут
    gate = dictation_module.SpeechGate(FakeAudio(speech_script(("silence", 0.5))))
    assert gate.wait(lambda: True) is True


def test_the_sound_captured_while_models_loaded_is_not_lost():
    engines = FakeEngines()
    sound = speech_script(("speech", 0.5))  # сказали первые слова, пока грузились модели
    preroll = [AudioChunk(chunk, i / 10) for i, chunk in enumerate(sound)]
    dictation = Dictation(engines, FakeAudio(speech_script(("silence", 1.0))), preroll=preroll)
    dictation.start()
    time.sleep(0.3)
    assert dictation.finish() == "фраза 1."  # первые слова достались диктовке без потерь


def test_an_accidental_press_does_not_load_models_and_pastes_nothing(monkeypatch, controller):
    from govorilka import controller as controller_module

    class SilentGate(StubGate):
        def wait(self, released):
            return False  # речи не было: диктовку не начинаем

    monkeypatch.setattr(controller_module, "SpeechGate", SilentGate)
    c, listener = controller
    loaded = []
    monkeypatch.setattr(c, "_ensure_engines", lambda: loaded.append(True))
    c.start_dictation()
    assert wait_for(lambda: listener.phases[-1] == "")
    assert listener.texts == [] and loaded == [] and c._dictation_run is None  # модели не тронуты


def test_energy_detector_survives_empty_and_broken_frames():
    import numpy as np

    detector = EnergyDetector()
    assert detector.is_speech(np.zeros(0, dtype=np.float32)) is False  # без RuntimeWarning в журнал
    assert detector.is_speech(np.full(1600, np.nan, dtype=np.float32)) is False
    assert detector.is_speech(np.full(1600, np.inf, dtype=np.float32)) is False
    # шум не отравлен: после битого куска детектор по-прежнему слышит речь и тишину различает
    assert detector.is_speech(np.full(1600, 0.5, dtype=np.float32)) is True
    assert detector.is_speech(np.zeros(1600, dtype=np.float32)) is False


def test_the_sound_before_the_models_loaded_reaches_dictation(monkeypatch, controller):
    from govorilka import controller as controller_module

    sound = AudioChunk(np.zeros(1600, dtype=np.float32), 0.0)

    class GateWithSound(StubGate):
        def __init__(self, audio=None, on_level=None):
            self.preroll = [sound]

    monkeypatch.setattr(controller_module, "SpeechGate", GateWithSound)
    c, listener = controller
    c.start_dictation()
    c.stop_dictation()
    assert wait_for(lambda: listener.texts == ["Купить хлеб."])
    assert StubDictation.created[0].preroll == [sound]  # звук до загрузки моделей ушёл в диктовку


def test_join_phrases_treats_single_string_as_one_phrase():
    # одна строка вместо списка фраз раньше резалась по буквам («с т р о к а»)
    assert join_phrases("готовая фраза") == "готовая фраза"
    assert join_phrases(None) == ""
    assert join_phrases([None, 123, "текст"]) == "текст"


def test_energy_detector_survives_garbage_frames():
    # None/список вместо кадра звука — «тишина», а не AttributeError на size
    detector = EnergyDetector()
    assert detector.is_speech(None) is False
    assert detector.is_speech([0.0] * 480) is False


def test_energy_detector_survives_garbage_params():
    # пороги мусором: умолчания, а не ZeroDivision/TypeError в конструкторе детектора речи
    import numpy as np

    from govorilka.vad import EnergyDetector

    for kwargs in ({"factor": 0}, {"factor": None}, {"min_threshold": "x"}, {"adapt": None}):
        detector = EnergyDetector(**kwargs)
        assert detector.is_speech(np.zeros(480, dtype=np.float32)) is False


def test_silero_detector_survives_garbage_threshold_and_frame():
    from types import SimpleNamespace

    from govorilka.vad import SileroDetector

    quiet_model = SimpleNamespace(run=lambda window, state: (0.0, state))
    # порог мусором: умолчание, а не TypeError при сравнении с вероятностью; кадр мусором — тишина
    detector = SileroDetector(quiet_model, threshold="мусор", neg_threshold=None)
    assert detector.is_speech(np.zeros(512, dtype=np.float32)) is False
    assert detector.is_speech(None) is False


def test_join_phrases_survives_garbage_list():
    # список мусором: пустая строка, а не TypeError на переборе
    assert join_phrases(123) == ""
    assert join_phrases([None, 123, " текст "]) == "текст"


def test_dictation_ctor_rejects_garbage_engines():
    # движки мусором: понятный русский отказ в конструкторе, а не AttributeError на engines.vad
    from govorilka.dictation import Dictation

    with pytest.raises(ValueError, match="Модели не загружены"):
        Dictation(None)
    with pytest.raises(ValueError, match="Модели не загружены"):
        Dictation(object())


def test_dictation_feed_survives_garbage_chunks():
    # кусок мусором: тихо пропущен, а не AttributeError в потоке чтения; finish без запуска — пустая строка
    from types import SimpleNamespace

    from govorilka.dictation import Dictation
    from govorilka.vad import EnergyDetector

    engines = SimpleNamespace(vad=SimpleNamespace(detector=lambda: EnergyDetector()))
    dictation = Dictation(engines, on_level=123, on_limit="x", max_s="bad", preroll=123)
    dictation._feed(None)
    dictation._feed("строка")
    assert dictation.finish() == ""
