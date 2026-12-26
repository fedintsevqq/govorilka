"""Wake-word «Вокс»: детектор, прослушка и гейтинг контроллера — без железа и микрофона."""

import threading
import time

import numpy as np

from govorilka import controller as controller_module
from govorilka.audio_base import AudioChunk, DeviceInfo
from govorilka.config import Settings
from govorilka.controller import AppState, Controller, Listener
from govorilka.vad import EnergyDetector
from govorilka.wakeword import WakeCapture, WakeSpotter, after_wake, is_wake_only


def wait_for(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


# ---------- чистый детектор ----------

def test_wake_phrasing_helpers():
    assert is_wake_only("Вокс.")
    assert is_wake_only("вокс")
    assert is_wake_only("вокс вокс")
    assert not is_wake_only("вокс, останови запись")
    assert not is_wake_only("бокс")
    assert not is_wake_only("")
    assert not is_wake_only(None)
    assert after_wake("вокс останови запись") == ["останови", "запись"]
    assert after_wake("вокс вокс стоп") == ["стоп"]
    assert after_wake("бокс останови") == ["бокс", "останови"]
    assert after_wake(None) == []
    assert Settings().vox_wake_enabled is False  # микрофон в фоне — только по явному согласию


def test_spotter_needs_two_wake_partials_in_a_row():
    spotter = WakeSpotter()
    assert spotter.feed("вокс") is False
    assert spotter.feed("вокс") is True  # второй partial подряд подтверждает
    assert spotter.feed("вокс") is False  # дальше молчит до сброса
    spotter.reset()
    assert spotter.feed("вокс") is False
    assert spotter.feed("бокс") is False  # не-wake partial сбрасывает счётчик
    assert spotter.feed("вокс") is False
    assert spotter.feed("вокс") is True


def test_wake_phrasing_allows_leading_fillers():
    # аудит D-05: «эй вокс» / «ok vox» естественны так же, как у кнопочного Vox
    # (его парсер паразитов срезает) — wake-детект обязан их принимать; одного паразита мало
    assert is_wake_only("эй вокс")
    assert is_wake_only("ок, вокс.")
    assert is_wake_only("ok vox")
    assert not is_wake_only("эй")
    assert not is_wake_only("эй, бокс")
    assert after_wake("эй вокс стоп") == ["стоп"]
    assert after_wake("ok vox stop now") == ["stop", "now"]
    assert after_wake("эй стоп") == ["стоп"]


def test_spotter_counts_wake_after_filler_words():
    spotter = WakeSpotter()
    assert spotter.feed("эй вокс") is False
    assert spotter.feed("ок вокс, слу…") is True
    spotter.reset()
    assert spotter.feed("эй") is False  # одно «эй» подтверждением не считается
    assert spotter.feed("эй вокс") is False  # счётчик с нуля
    assert spotter.feed("эй бокс") is False


def test_spotter_ignores_lookalike_words_and_garbage():
    spotter = WakeSpotter()
    for text in ("бокс", "фокс", "воск", "боксёр", "вокруг"):
        assert spotter.feed(text) is False
        assert spotter.feed(text) is False
    for junk in (None, 42, object(), ["вокс"]):
        assert spotter.feed(junk) is False
    clamped = WakeSpotter(0)
    assert clamped.feed("вокс") is True  # confirmations клампятся минимум в 1


# ---------- фейки звука (как в test_dictation) ----------

class FakeRecognizer:
    """Текст зависит от длины аудио: короткие partials — одно, длинный финал — другое."""

    def __init__(self, text_for):
        self._text_for = text_for
        self.calls = []

    def transcribe(self, audio, skip_if_busy=False):
        self.calls.append(len(audio))
        return self._text_for(len(audio))


class FakeVad:
    def detector(self):
        return EnergyDetector()


class FakeEngines:
    def __init__(self, recognizer):
        self.recognizer = recognizer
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


class Collector:
    def __init__(self):
        self.wakes = []
        self.commands = []
        self.expires = []
        self.lock = threading.Lock()

    def wake(self):
        with self.lock:
            self.wakes.append(1)

    def command(self, text):
        with self.lock:
            self.commands.append(text)

    def expire(self):
        with self.lock:
            self.expires.append(1)


def test_wake_capture_confirms_on_partials_and_takes_the_final_as_command():
    # длинная фраза: partials говорят «вокс» (два подряд будят), финал — «останови запись»
    collector = Collector()
    recognizer = FakeRecognizer(lambda n: "вокс" if n < 40_000 else "останови запись")
    script = speech_script(("silence", 0.4), ("speech", 2.0), ("silence", 1.2))
    capture = WakeCapture(FakeEngines(recognizer), audio=FakeAudio(script),
                          on_wake=collector.wake, on_command=collector.command,
                          on_expire=collector.expire)
    capture.start()
    capture.start()  # повторный старт — тихо мимо
    try:
        assert wait_for(lambda: collector.commands == ["останови запись"])
        time.sleep(0.3)
        assert collector.wakes == [1]  # ровно один wake на фразу
        assert collector.expires == []
    finally:
        capture.stop()
        capture.stop()  # повторный останов безопасен


def test_wake_capture_waits_for_the_command_after_a_bare_wake_word():
    # короткое «вокс» финалом (partials подтвердить не успели), следующей фразой — команда
    collector = Collector()
    recognizer = FakeRecognizer(lambda n: "вокс" if n < 35_200 else "останови запись")
    script = speech_script(("silence", 0.3), ("speech", 0.6), ("silence", 1.4),
                           ("speech", 2.2), ("silence", 1.3))
    capture = WakeCapture(FakeEngines(recognizer), audio=FakeAudio(script),
                          on_wake=collector.wake, on_command=collector.command,
                          on_expire=collector.expire)
    capture.start()
    try:
        assert wait_for(lambda: collector.commands == ["останови запись"])
        time.sleep(0.3)
        assert collector.wakes == [1]
        assert collector.expires == []
    finally:
        capture.stop()


def test_wake_capture_fires_no_callbacks_after_stop():
    # аудит D-02: остановленный захват не зовёт колбэки — события, уже стоящие в очереди
    # процессора, не должны поднимать карточку/выполнять команду после stop()
    from govorilka.segmenter import SegmentEvent

    now = [1000.0]
    collector = Collector()
    capture = WakeCapture(FakeEngines(FakeRecognizer(lambda n: "вокс останови запись")),
                          audio=FakeAudio([]), on_wake=collector.wake,
                          on_command=collector.command, on_expire=collector.expire,
                          clock=lambda: now[0])
    capture._enter_command()  # фаза command началась до остановки
    collector.wakes.clear()
    capture._stop.set()  # stop() ставит этот флаг первым делом
    now[0] += 60.0  # срок команды давно истёк
    capture._expire_if_overdue()
    capture._handle(SegmentEvent("final", np.zeros(16_000, dtype=np.float32), 0.0))
    assert collector.wakes == [] and collector.commands == [] and collector.expires == []


def test_wake_command_expires_back_to_scan():
    # детерминированно, без потоков: срок из поддельных часов
    now = [1000.0]
    collector = Collector()
    capture = WakeCapture(FakeEngines(FakeRecognizer(lambda n: "вокс")), audio=FakeAudio([]),
                          on_wake=collector.wake, on_command=collector.command,
                          on_expire=collector.expire, clock=lambda: now[0])
    capture._enter_command()
    assert collector.wakes == [1]
    capture._expire_if_overdue()  # ещё не срок
    assert collector.expires == [] and capture._phase == "command"
    now[0] += 21.0
    capture._expire_if_overdue()
    assert collector.expires == [1] and capture._phase == "scan"
    capture._expire_if_overdue()  # повторно не срабатывает
    assert collector.expires == [1]
    assert collector.commands == []


def test_wake_capture_hears_wake_word_after_a_filler():
    # аудит D-05: «эй, вокс, останови запись» одной фразой — wake после паразита срабатывает
    collector = Collector()
    recognizer = FakeRecognizer(lambda n: "эй вокс, останови запись")
    script = speech_script(("silence", 0.4), ("speech", 1.6), ("silence", 1.2))
    capture = WakeCapture(FakeEngines(recognizer), audio=FakeAudio(script),
                          on_wake=collector.wake, on_command=collector.command,
                          on_expire=collector.expire)
    capture.start()
    try:
        assert wait_for(lambda: collector.commands == ["эй вокс, останови запись"])
        assert collector.wakes == [1]
    finally:
        capture.stop()


def test_wake_capture_survives_a_raising_command_callback():
    # падающий колбэк команды не глушит поток процессора: вторая фраза обязана дойти до него снова
    collector = Collector()
    attempts = []

    def broken_command(text):
        attempts.append(text)
        raise RuntimeError("колбэк упал")

    recognizer = FakeRecognizer(lambda n: "вокс останови запись")
    script = speech_script(("silence", 0.4), ("speech", 1.6), ("silence", 1.2),
                           ("speech", 1.6), ("silence", 1.2))
    capture = WakeCapture(FakeEngines(recognizer), audio=FakeAudio(script),
                          on_wake=collector.wake, on_command=broken_command,
                          on_expire=collector.expire)
    capture.start()
    try:
        assert wait_for(lambda: len(attempts) == 2)
        assert collector.wakes == [1, 1]
    finally:
        capture.stop()


def test_wake_capture_restarts_after_stop():
    # тот же экземпляр после stop() поднимается заново: потоки не стартуют дважды, сегментер свежий
    collector = Collector()
    recognizer = FakeRecognizer(lambda n: "вокс" if n < 40_000 else "останови запись")
    script = speech_script(("silence", 0.4), ("speech", 2.0), ("silence", 1.2))
    capture = WakeCapture(FakeEngines(recognizer), audio=FakeAudio(script),
                          on_wake=collector.wake, on_command=collector.command,
                          on_expire=collector.expire)
    capture.start()
    try:
        assert wait_for(lambda: collector.commands == ["останови запись"])
    finally:
        capture.stop()
    capture.start()  # FakeAudio проиграет тот же скрипт новым захватом
    try:
        assert wait_for(lambda: collector.commands == ["останови запись", "останови запись"])
        assert collector.wakes == [1, 1]
    finally:
        capture.stop()


def test_wake_capture_events_queue_is_bounded():
    # очередь событий — как очередь перевода (аудит A-06): ридер сегментирует речь быстрее,
    # чем процессор распознаёт; без границы события с аудио копятся в памяти, а wake
    # срабатывает от давно сказанного
    capture = WakeCapture(FakeEngines(FakeRecognizer(lambda n: "болтовня")), audio=FakeAudio([]))
    parts = []
    for _ in range(30):
        parts += [("speech", 0.5), ("silence", 0.6)]
    script = speech_script(*parts)
    t = 0.0
    for chunk in script:
        capture._queue.put(AudioChunk(chunk, t))
        t += len(chunk) / 16_000
    reader = threading.Thread(target=capture._read, daemon=True)
    reader.start()
    try:
        assert wait_for(lambda: capture._queue.empty())
        assert wait_for(lambda: capture._events.qsize() > 0)
    finally:
        capture._stop.set()
        reader.join(timeout=2)
    assert capture._events.maxsize == 16
    assert capture._events.qsize() <= 16


# ---------- контроллер: гейтинг по состоянию ----------

class FakeWake:
    instances: list = []

    def __init__(self, engines, **kwargs):
        self.started = False
        self.stopped = False
        FakeWake.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


class FakeHotkeys:
    def __init__(self):
        self.chord = None

    def set_chord(self, chord):
        self.chord = chord

    def start(self):
        pass

    def stop(self):
        pass


def _controller_with_fake_wake(monkeypatch, tmp_path, **settings_kwargs):
    FakeWake.instances = []
    monkeypatch.setattr(controller_module, "WakeCapture", FakeWake)
    monkeypatch.setattr(controller_module, "load_engines", lambda *a, **k: object())
    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    return Controller(Listener(), Settings(transcripts_dir=str(tmp_path), **settings_kwargs),
                      hotkeys=FakeHotkeys())


def test_wake_listener_lives_only_in_idle_when_enabled(monkeypatch, tmp_path):
    controller = _controller_with_fake_wake(monkeypatch, tmp_path, vox_wake_enabled=True)
    assert wait_for(lambda: FakeWake.instances and FakeWake.instances[0].started)

    controller._set_state(AppState.RECORDING)
    assert wait_for(lambda: FakeWake.instances[0].stopped)
    controller._sync_wake_listener()
    time.sleep(0.3)
    assert len(FakeWake.instances) == 1  # во время записи прослушка не возвращается

    controller._set_state(AppState.IDLE)
    assert wait_for(lambda: len(FakeWake.instances) == 2 and FakeWake.instances[1].started)

    controller.settings = Settings(transcripts_dir=str(tmp_path))  # тумблер выключен
    controller.apply_hotkey()
    assert wait_for(lambda: FakeWake.instances[1].stopped)
    controller.shutdown()


def test_wake_sync_survives_thread_start_failure(monkeypatch, tmp_path):
    # аудит D-04: поток запустить не вышло (интерпретатор завершается) — синхронизация
    # прослушки не падает (иначе _set_state/shutdown умирают на этом месте), а флаг
    # старта сброшен: следующая синхронизация попробует снова
    import threading as threading_module

    real_thread = threading_module.Thread

    class BrokenThread:
        def __init__(self, *args, **kwargs):
            pass

        def start(self):
            raise RuntimeError("не могу запустить поток")

    monkeypatch.setattr(controller_module.threading, "Thread", BrokenThread)
    controller = _controller_with_fake_wake(monkeypatch, tmp_path, vox_wake_enabled=True)
    assert FakeWake.instances == []  # старт не удался — но конструктор и синхронизация живы
    monkeypatch.setattr(controller_module.threading, "Thread", real_thread)
    controller._sync_wake_listener()
    assert wait_for(lambda: FakeWake.instances and FakeWake.instances[0].started)
    controller.shutdown()


def test_wake_listener_stays_off_by_default(monkeypatch, tmp_path):
    _controller_with_fake_wake(monkeypatch, tmp_path)
    time.sleep(0.3)
    assert FakeWake.instances == []  # по умолчанию поле выключено — микрофон не открывается
