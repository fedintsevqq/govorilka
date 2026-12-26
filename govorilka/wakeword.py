"""Wake-word «Вокс»: фоновая прослушка в простое (волна 2).

WakeCapture держит микрофон открытым, пока Говорилка в простое и тумблер включён:
partial-тексты распознавания сканируются WakeSpotter'ом; после срабатывания
следующая полная фраза считается командой Vox и уходит контроллеру — захват
один на весь цикл, паузы на переоткрытие микрофона между «вокс» и командой нет.
Молчание в простое почти ничего не стоит: partials рождаются только при
обнаруженной речи, а распознаёт их уже загруженная модель диктовки.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable
from contextlib import suppress

import numpy as np

from govorilka.audio import AudioChunk, AudioSystem, Capture
from govorilka.dictation import QUEUE_LIMIT
from govorilka.engines import Engines
from govorilka.search import words
from govorilka.segmenter import SegmentEvent, Segmenter

log = logging.getLogger(__name__)

WAKE_TOKENS = frozenset({"вокс", "vox"})
_LEAD_INS = frozenset({"эй", "ок", "okay", "ok"})  # ведущие паразиты — как у парсера Vox: «эй вокс», «ok vox»
_HEAD_WORDS = WAKE_TOKENS | _LEAD_INS
COMMAND_TIMEOUT_S = 20.0  # после «вокс» ждём команду не дольше этого — потом снова тишина скана
EVENTS_LIMIT = 16  # очередь событий ридер→процессор: при отставании распознавания свежее важнее полного разбора


def _head_wake_index(toks: list[str]) -> int | None:
    """Индекс wake-токена в начале фразы (перед ним могут быть только слова-паразиты) или None."""
    index = 0
    while index < len(toks) and toks[index] in _LEAD_INS:
        index += 1
    return index if index < len(toks) and toks[index] in WAKE_TOKENS else None


def after_wake(text: object) -> list[str]:
    """Слова после ведущих wake-токенов и паразитов перед ними: пустой список — фраза была одним «вокс» (или мусором)."""
    toks = words(text) if isinstance(text, str) else []
    index = 0
    while index < len(toks) and toks[index] in _HEAD_WORDS:
        index += 1
    return toks[index:]


def is_wake_only(text: object) -> bool:
    """Фраза целиком — одно wake-слово («Вокс.», «эй, вокс»): команда в ней ещё не названа."""
    toks = words(text) if isinstance(text, str) else []
    return _head_wake_index(toks) is not None and not after_wake(text)


class WakeSpotter:
    """Срабатывает на wake-слово только после подтверждения partials подряд.

    Одиночный ошибочный partial («бокс» послышался как «вокс») будить приложение
    не должен: нужно `confirmations` partials кряду с wake-токеном первым словом.
    Похожие слова («бокс», «фокс», «воск») токенами не совпадают и не срабатывают.
    """

    def __init__(self, confirmations: int = 2) -> None:
        try:
            self._need = max(1, int(confirmations))
        except (TypeError, ValueError, OverflowError):
            self._need = 2
        self._seen = 0
        self._triggered = False

    def feed(self, text: object) -> bool:
        """True — ровно в тот partial, когда wake подтвердился; дальше молчит до reset()."""
        if self._triggered:
            return False
        toks = words(text) if isinstance(text, str) else []
        if _head_wake_index(toks) is not None:
            self._seen += 1
            if self._seen >= self._need:
                self._triggered = True
                return True
        else:
            self._seen = 0
        return False

    def reset(self) -> None:
        self._seen = 0
        self._triggered = False


class WakeCapture:
    """Одна прослушка: скан partials → wake → команда следующей фразой → снова скан."""

    def __init__(
        self,
        engines: Engines,
        audio: AudioSystem | None = None,
        on_wake: Callable[[], None] = lambda: None,
        on_command: Callable[[str], None] = lambda _text: None,
        on_expire: Callable[[], None] = lambda: None,
        clock: Callable[[], float] = time.monotonic,
        command_timeout_s: float = COMMAND_TIMEOUT_S,
    ) -> None:
        make_detector = getattr(getattr(engines, "vad", None), "detector", None)
        if not callable(make_detector):
            raise ValueError("Модели не загружены: wake-word недоступен")
        self._engines = engines
        self._audio_arg = audio
        self._owns_audio = audio is None
        self._on_wake = on_wake if callable(on_wake) else (lambda: None)
        self._on_command = on_command if callable(on_command) else (lambda _text: None)
        self._on_expire = on_expire if callable(on_expire) else (lambda: None)
        self._clock = clock if callable(clock) else time.monotonic
        try:
            timeout = float(command_timeout_s)
            self._timeout = timeout if timeout > 0 else COMMAND_TIMEOUT_S
        except (TypeError, ValueError, OverflowError):
            self._timeout = COMMAND_TIMEOUT_S
        self._audio: AudioSystem | None = None
        self._capture: Capture | None = None
        self._queue: queue.Queue[AudioChunk] = queue.Queue(maxsize=QUEUE_LIMIT)
        self._events: queue.Queue[SegmentEvent] = queue.Queue(maxsize=EVENTS_LIMIT)
        self._make_detector = make_detector
        self._segmenter = Segmenter(detector=make_detector())
        self._spotter = WakeSpotter()
        self._phase = "scan"  # scan | command
        self._deadline = 0.0
        self._stop = threading.Event()
        self._started = False
        self._reader: threading.Thread | None = None  # создаются в start(): поток нельзя запустить дважды
        self._processor: threading.Thread | None = None

    def start(self) -> None:
        """Открывает микрофон и оба потока. Повторный старт — тихо мимо, как у диктовки.

        После stop() тот же экземпляр поднимается заново: потоки и сегментер свежие,
        фаза — снова скан (стартовавший поток дважды не запускается).
        """
        if self._started:
            return
        audio = self._audio_arg or AudioSystem()
        self._audio = audio
        self._owns_audio = self._audio_arg is None
        self._capture = audio.open_capture(audio.default_mic(), self._queue)
        self._stop.clear()
        self._drain_events()
        self._segmenter = Segmenter(detector=self._make_detector())
        self._spotter.reset()
        self._phase = "scan"
        self._reader = threading.Thread(target=self._read, name="wake-reader", daemon=True)
        self._processor = threading.Thread(target=self._process, name="wake-processor", daemon=True)
        self._started = True
        self._reader.start()
        self._processor.start()

    def stop(self) -> None:
        """Закрывает микрофон и глушит потоки; повторный останов безопасен."""
        self._stop.set()
        if self._capture is not None:
            with suppress(Exception):
                self._capture.stop()
            self._capture = None
        if self._owns_audio and self._audio is not None:
            with suppress(Exception):
                self._audio.close()
        for thread in (self._reader, self._processor):
            if thread is not None and thread.is_alive() and thread is not threading.current_thread():
                thread.join(timeout=2)
        self._started = False

    # ---------- внутри ----------

    def _push_event(self, event: SegmentEvent) -> None:
        """Очередь полна — вытесняем самое старое событие: болтовню процессор всё равно
        не разберёт вовремя, а протухший partial ещё и будит от давно сказанного.
        Финалы при этом не теряются чаще partials: вытесняется голова очереди."""
        try:
            self._events.put_nowait(event)
        except queue.Full:
            try:
                self._events.get_nowait()
            except queue.Empty:
                pass
            try:
                self._events.put_nowait(event)
            except queue.Full:
                pass  # процессор успел подложить ещё: это событие уже не свежее

    def _drain_events(self) -> None:
        """События прошлой жизни захвата не относятся к новому старту."""
        while True:
            try:
                self._events.get_nowait()
            except queue.Empty:
                return

    def _read(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            if not isinstance(chunk, AudioChunk):
                continue  # кусок мусором: как у диктовки, тихо пропускаем
            for event in self._segmenter.feed(chunk.samples, chunk.t):
                self._push_event(event)

    def _process(self) -> None:
        while not self._stop.is_set():
            try:
                event = self._events.get(timeout=0.05)
            except queue.Empty:
                self._expire_if_overdue()
                continue
            try:
                self._handle(event)
            except Exception:  # noqa: BLE001 — одна фраза или падающий колбэк не глушат прослушку целиком
                log.exception("Wake-прослушка: событие не обработано")
            self._expire_if_overdue()

    def _handle(self, event: SegmentEvent) -> None:
        if self._stop.is_set():
            return  # захват остановлен: события в очереди процессора команду уже не выполнят (аудит D-02)
        if event.kind == "partial":
            if self._phase != "scan":
                return  # команду ждём финалом: partials её не прерывают
            text = self._transcribe(event.audio)
            if text and self._spotter.feed(text):
                self._enter_command()
            return
        text = self._transcribe(event.audio)
        if self._phase == "command":
            if after_wake(text):
                # первая фраза с содержанием после wake — команда (у самой trigger-фразы
                # остаток пуст, она сюда не попадает). Wake-токен снимет сам парсер Vox.
                self._phase = "scan"
                self._spotter.reset()
                self._on_command(text)
            return
        toks = words(text)
        if _head_wake_index(toks) is not None:
            if after_wake(text):
                # «вокс, останови запись» одной фразой без partials: wake и команда уже названы
                self._on_wake()
                self._on_command(text)
                self._spotter.reset()
            else:
                self._enter_command()  # короткое «вокс» финалом: partials подтвердить не успели
        else:
            self._spotter.reset()

    def _enter_command(self) -> None:
        self._phase = "command"
        self._deadline = self._clock() + self._timeout
        self._on_wake()

    def _expire_if_overdue(self) -> None:
        """Команда не пришла вовремя — назад в скан, карточку гасит владелец через on_expire."""
        if self._stop.is_set():
            return  # остановлен: карточку гасит владелец сам при остановке скана (аудит D-02)
        if self._phase == "command" and self._clock() >= self._deadline:
            self._phase = "scan"
            self._spotter.reset()
            try:
                self._on_expire()
            except Exception:  # noqa: BLE001 — падающий колбэк не глушит поток процессора
                log.exception("Wake-прослушка: колбэк истечения срока упал")

    def _transcribe(self, audio: np.ndarray) -> str:
        try:
            return self._engines.recognizer.transcribe(audio) or ""
        except Exception:  # noqa: BLE001 — одна фраза уронилась: скан живёт дальше
            log.exception("Wake-прослушка: фраза не распозналась")
            return ""
