"""Диктовка в любое поле: пока зажата комбинация, пишется микрофон, после отпускания текст вставляется у курсора.

Фразы распознаются по ходу (нарезка по паузам, как в живой записи), поэтому после отпускания остаётся
распознать только последнюю: текст появляется почти сразу, даже если говорили минуту.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from math import isfinite
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor

import numpy as np

from govorilka.audio import AudioChunk, AudioSystem, Capture
from govorilka.engines import Engines
from govorilka.segmenter import Segmenter
from govorilka.vad import EnergyDetector

log = logging.getLogger(__name__)

MAX_S = 120.0  # дольше диктовка останавливается сама: зажатую по ошибке клавишу не пишем вечно
QUEUE_LIMIT = 600  # минута звука в очереди, если распознавание не успевает
GATE_CANCEL_S = 3.0  # молча и меньше трёх секунд — случайное нажатие, диктовку не начинаем
GATE_MAX_S = 30.0  # дольше держат только нарочно: модели грузим и без слов


class SpeechGate:
    """Микрофон уже открыт, но модели ещё не грузим: копим звук и слушаем речь простым детектором.

    Случайное удержание комбинации диктовки не должно перезагружать модели, а сказанное
    в первые секунды не должно теряться, пока модели грузятся: накопленный звук уходит в диктовку.
    """

    def __init__(self, audio: AudioSystem | None = None, on_level: Callable[[float], None] = lambda _: None) -> None:
        # звук мусором: своя система при старте ожидания, а не AttributeError на open_capture
        self._audio = audio if audio is None or (
            callable(getattr(audio, "open_capture", None)) and callable(getattr(audio, "default_mic", None))
        ) else None
        self._on_level = on_level if callable(on_level) else (lambda _level: None)
        self.preroll: list[AudioChunk] = []  # звук до решения: он же достаётся диктовке без потерь

    def wait(self, released: Callable[[], bool]) -> bool:
        """True — пора начинать диктовку; False — комбинацию отпустили молча и быстро."""
        if not callable(released):  # проверка отпускания мусором: молча «нет», а не TypeError в цикле ожидания
            return False
        audio = self._audio or AudioSystem()
        chunks: queue.Queue[AudioChunk] = queue.Queue(maxsize=QUEUE_LIMIT)
        capture = audio.open_capture(audio.default_mic(), chunks)
        detector = EnergyDetector()
        started = time.monotonic()
        try:
            while True:
                if released():
                    return time.monotonic() - started >= GATE_CANCEL_S  # держали долго: диктовку ждут
                try:
                    chunk = chunks.get(timeout=0.1)
                except queue.Empty:
                    continue
                self.preroll.append(chunk)
                if len(chunk.samples):
                    self._on_level(float(np.sqrt(np.mean(chunk.samples * chunk.samples))))
                if detector.is_speech(chunk.samples):
                    return True
                if time.monotonic() - started >= GATE_MAX_S:
                    return True
        finally:
            capture.stop()
            if self._audio is None:
                audio.close()  # свою систему звука закрываем: иначе держит устройства и течёт


class Dictation:
    """Одна диктовка: start() открывает микрофон, finish() закрывает его и возвращает распознанный текст."""

    def __init__(
        self,
        engines: Engines,
        audio: AudioSystem | None = None,
        on_level: Callable[[float], None] = lambda _: None,
        max_s: float = MAX_S,
        on_limit: Callable[[], None] = lambda: None,
        preroll: list[AudioChunk] | None = None,
    ) -> None:
        # движки мусором: понятный отказ сразу, а не AttributeError на engines.vad в конструкторе
        make_detector = getattr(getattr(engines, "vad", None), "detector", None)
        if not callable(make_detector):
            raise ValueError("Модели не загружены: диктовка недоступна")
        self._engines = engines
        self._audio = audio
        self._on_level = on_level if callable(on_level) else (lambda _l: None)
        try:
            max_s_value = float(max_s)  # предел мусором: обычный, а не TypeError на сравнении в потоке
            self._max_s = max_s_value if isfinite(max_s_value) else MAX_S
        except (OverflowError, TypeError, ValueError):
            self._max_s = MAX_S
        self._on_limit = on_limit if callable(on_limit) else (lambda: None)
        self._preroll = list(preroll) if isinstance(preroll, (list, tuple)) else []
        self._owns_audio = audio is None
        self._queue: queue.Queue[AudioChunk] = queue.Queue(maxsize=QUEUE_LIMIT)
        self._capture: Capture | None = None
        self._segmenter = Segmenter(detector=make_detector())
        self._recognize = ThreadPoolExecutor(max_workers=1, thread_name_prefix="dictation-asr")  # фразы по порядку
        self._parts: list[Future[str | None]] = []
        self._heard_s = 0.0
        self._stop = threading.Event()
        self._reader = threading.Thread(target=self._read, name="dictation-reader", daemon=True)
        self._started = False

    def start(self) -> None:
        """Открывает микрофон. AudioError / PermissionDeniedError — микрофона нет или нет доступа."""
        if self._started:  # повторный старт: поток чтения запускается один раз, а не RuntimeError
            return
        owns = self._audio is None
        audio = self._audio or AudioSystem()
        self._audio = audio
        self._owns_audio = owns
        self._capture = audio.open_capture(audio.default_mic(), self._queue)
        for chunk in self._preroll:  # звук, накопленный пока грузились модели, распознаём без потерь
            self._feed(chunk)
        self._started = True
        self._reader.start()

    def finish(self) -> str:
        """Закрывает микрофон, дораспознаёт последнюю фразу и возвращает весь текст."""
        self._close()
        try:
            for event in self._segmenter.flush():
                self._submit(event.audio)
            texts = [self._part_text(part) for part in self._parts]
        finally:  # ошибка распознавания не должна оставлять поток диктовки висеть до выхода из программы
            self._recognize.shutdown(wait=False, cancel_futures=True)
        return join_phrases(texts)

    @staticmethod
    def _part_text(part: Future[str | None]) -> str:
        """Текст одной фразы. Упавшая фраза пропускается: остальные уже распознаны — терять их нельзя."""
        try:
            return part.result() or ""
        except Exception:  # noqa: BLE001 — одна фраза не должна стоить всего текста диктовки
            log.exception("Не распозналась фраза при завершении диктовки")
            return ""

    def cancel(self) -> None:
        self._close()
        self._recognize.shutdown(wait=False, cancel_futures=True)

    # ---------- внутри ----------

    def _close(self) -> None:
        if self._capture is not None:
            self._capture.stop()
        if self._owns_audio and self._audio is not None:
            self._audio.close()  # освобождает устройства PortAudio/WASAPI
        self._stop.set()
        if self._reader.is_alive():
            self._reader.join(timeout=5)
        self._drain()

    def _read(self) -> None:
        while not self._stop.is_set():
            try:
                chunk = self._queue.get(timeout=0.1)
            except queue.Empty:
                continue
            self._feed(chunk)
            if self._heard_s >= self._max_s:
                log.info("Диктовка дошла до предела %.0f с и остановлена", self._max_s)
                self._on_limit()
                return

    def _drain(self) -> None:
        """То, что микрофон успел отдать после остановки, тоже распознаём: последнее слово не теряется."""
        while True:
            try:
                self._feed(self._queue.get_nowait())
            except queue.Empty:
                return

    def _feed(self, chunk: AudioChunk) -> None:
        if not isinstance(chunk, AudioChunk):
            return  # кусок мусором: тихо пропущен, а не AttributeError в потоке чтения
        self._heard_s += len(chunk.samples) / 16_000
        if len(chunk.samples):
            self._on_level(float(np.sqrt(np.mean(chunk.samples * chunk.samples))))
        for event in self._segmenter.feed(chunk.samples, chunk.t):
            if event.kind == "final":
                self._submit(event.audio)

    def _submit(self, audio: np.ndarray) -> None:
        self._parts.append(self._recognize.submit(self._engines.recognizer.transcribe, audio))


def join_phrases(texts: list[str]) -> str:
    """Фразы через пробел. Модель сама ставит заглавные и точки, но если фразу оборвали без точки, а следующая
    начинается с заглавной, точку не дописываем: лучше оставить как сказано, чем угадывать."""
    if isinstance(texts, str):  # одна фраза строкой — одна фраза, а не буквы по пробелам
        texts = [texts]
    if not isinstance(texts, (list, tuple)) or not texts:
        return ""  # список мусором — фраз нет, а не TypeError на переборе
    return " ".join(t.strip() for t in texts if isinstance(t, str) and t.strip())
