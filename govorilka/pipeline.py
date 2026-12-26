"""Связка «источник звука → нарезка на фразы → распознавание → события для UI»."""

from __future__ import annotations

import logging
import queue
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Literal

import numpy as np

from govorilka import confidence, textclean
from govorilka.audio_base import AudioChunk
from govorilka.config import SAMPLE_RATE
from govorilka.recognizer import Recognition, Recognizer
from govorilka.segmenter import Segmenter, SegmentEvent
from govorilka.speakers import Diarizer
from govorilka.vad import SpeechDetector

log = logging.getLogger(__name__)

QUEUE_LIMIT = 600  # ~60 секунд звука по 0.1 с

Kind = Literal["partial", "final", "discard"]


@dataclass(frozen=True)
class TextEvent:
    source: str  # mic / system / file
    speaker: str
    kind: Kind
    text: str
    start: float  # секунды от начала записи
    end: float
    marks: tuple = ()  # сомнительные слова (confidence.Mark): модель не уверена или слова нет в словаре


TextCallback = Callable[[TextEvent], None]
LevelCallback = Callable[[str, float], None]


PROBLEM_REPORT_EVERY = 5  # о повторяющейся ошибке сообщаем на 1-й, 5-й, 10-й… раз, а не на каждой фразе


class PhraseProcessor:
    """Превращает события сегментера в текст: распознаёт и, если нужно, определяет голос."""

    def __init__(
        self,
        source: str,
        speaker: str,
        recognizer: Recognizer,
        on_text: TextCallback,
        diarizer: Diarizer | None = None,
        on_problem: Callable[[str], None] = lambda _: None,
        on_relabel: Callable[[str, dict[float, str]], None] = lambda _source, _labels: None,
        glossary_terms: Iterable[str] = (),  # этап 3: термины проекта для фонетической правки (tidy)
    ) -> None:
        self.source = source
        # колбэки мусором: тихие заглушки, а не TypeError из _report_failure в поток записи
        self._on_relabel = on_relabel if callable(on_relabel) else (lambda _s, _l: None)  # источник, {начало прошлой фразы: новая подпись}
        self.speaker = speaker
        self._recognizer = recognizer
        self._on_text = on_text if callable(on_text) else (lambda _e: None)
        self._diarizer = diarizer
        self._on_problem = on_problem if callable(on_problem) else (lambda _m: None)
        self._failures = 0  # подряд не распознанных фраз
        self._diarizer_broken = False
        self._glossary_terms = tuple(t for t in glossary_terms if isinstance(t, str)) \
            if isinstance(glossary_terms, (list, tuple)) else ()

    def handle(self, event: SegmentEvent) -> None:
        if not isinstance(event, SegmentEvent):
            return  # событие не от сегментера: одна битая фраза не должна ронять запись
        try:
            end = event.start + len(event.audio) / SAMPLE_RATE
        except TypeError:
            return  # у фразы битый звук/время: такую сегментер не присылает
        if event.kind == "discard":
            self._emit("discard", self.speaker, "", event.start, end)
            return
        try:
            # черновик не стоит в очереди за чужой финальной фразой: модель занята — просто пропускаем
            result = self._recognize(event)
        except Exception:  # одна сломанная фраза не должна ронять запись
            log.exception("Ошибка распознавания (%s)", self.speaker)
            if event.kind == "final":
                self._report_failure()
                self._emit("discard", self.speaker, "", event.start, end)
            return
        if result is None:  # черновик пропущен
            return
        if event.kind == "final":
            self._failures = 0
        if event.kind == "final" and not result.text:
            self._emit("discard", self.speaker, "", event.start, end)
            return
        text = textclean.tidy(result.text, (), self._glossary_terms)  # и черновики показываются читаемыми: без запинок и с терминами
        if event.kind == "final" and not text:  # из «ну, э-э» ничего не осталось — пустая реплика не нужна
            self._emit("discard", self.speaker, "", event.start, end)
            return
        marks = confidence.assess(result.text, text, result.tokens, result.logprobs)
        speaker = self._speaker_for(event) if text else self.speaker
        self._emit(event.kind, speaker, text, event.start, end, marks)

    def _report_failure(self) -> None:
        self._failures += 1
        if self._failures == 1 or self._failures % PROBLEM_REPORT_EVERY == 0:
            self._on_problem(
                f"Не распознал фразу ({self.speaker}): ошибка модели, подробности в govorilka.log. "
                f"Пропущено подряд: {self._failures}"
            )

    def _recognize(self, event: SegmentEvent):  # -> Recognition | None
        """Фраза с уверенностью модели; старые распознаватели без transcribe_detailed тоже годятся."""
        skip_if_busy = event.kind == "partial"
        if hasattr(self._recognizer, "transcribe_detailed"):
            return self._recognizer.transcribe_detailed(event.audio, skip_if_busy=skip_if_busy)
        text = self._recognizer.transcribe(event.audio, skip_if_busy=skip_if_busy)
        return None if text is None else Recognition(text)

    def _speaker_for(self, event: SegmentEvent) -> str:
        # черновики голос не определяют: дорого и бессмысленно, фраза ещё не закончена
        if self._diarizer is None or event.kind != "final":
            return self.speaker
        try:
            label = f"{self.speaker} {self._diarizer.assign(event.audio, key=event.start)}"
            changes = self._diarizer.drain_changes()
            if changes:  # пересчёт голосов поправил подписи прошлых фраз
                self._relabel({key: f"{self.speaker} {number}" for key, number in changes.items()})
            return label
        except Exception:
            # сбой определения голоса не должен стоить текста: оставляем общее имя и говорим об этом один раз
            log.exception("Ошибка определения голоса (%s)", self.speaker)
            if not self._diarizer_broken:
                self._diarizer_broken = True
                self._on_problem("Не получилось определить голоса, текст идёт без разделения собеседников")
            return self.speaker

    def _relabel(self, labels: dict[float, str]) -> None:
        try:
            self._on_relabel(self.source, labels)
        except Exception:
            log.exception("Не переподписал прошлые фразы (%s)", self.speaker)

    def _emit(self, kind: Kind, speaker: str, text: str, start: float, end: float, marks: tuple = ()) -> None:
        try:
            self._on_text(TextEvent(self.source, speaker, kind, text, start, end, marks))
        except Exception:
            log.exception("Ошибка в обработчике текста")


class SourcePipeline:
    """Отдельный поток на каждый живой источник: микрофон и звук компьютера."""

    def __init__(
        self,
        processor: PhraseProcessor,
        detector: SpeechDetector,
        session_t0: float,
        on_level: LevelCallback = lambda *_: None,
        prepare: Callable[[AudioChunk], AudioChunk] | None = None,
    ) -> None:
        self.processor = processor
        self._prepare = prepare  # например, эхоподавление микрофона до нарезки на фразы
        self.queue: queue.Queue[AudioChunk] = queue.Queue(maxsize=QUEUE_LIMIT)
        self._t0 = session_t0
        self._on_level = on_level if callable(on_level) else (lambda *_: None)
        self._segmenter = Segmenter(detector=detector)
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._flushed_for_pause = False  # недосказанную фразу закрываем один раз в начале паузы
        source = getattr(processor, "source", "?")  # процессор мусором: имя потока нейтрально, а не AttributeError
        self._thread = threading.Thread(target=self._run, name=f"pipeline-{source}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def pause(self) -> None:
        """Звук продолжает приходить, но выбрасывается. Начатая фраза распознаётся до конца."""
        self._paused.set()

    def resume(self) -> None:
        self._paused.clear()

    def stop(self) -> None:
        """Дорабатывает то, что уже в очереди, и закрывает последнюю фразу."""
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        while not (self._stop.is_set() and self.queue.empty()):
            try:
                chunk = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if self._paused.is_set():
                self._close_phrase_for_pause()
                continue
            self._flushed_for_pause = False
            try:
                self._process(chunk)
            except Exception:  # поток не должен умирать молча — иначе распознавание встанет
                log.exception("Ошибка обработки звука (%s)", self.processor.source)
        try:
            for event in self._segmenter.flush():
                self.processor.handle(event)
        except Exception:
            log.exception("Ошибка при закрытии последней фразы (%s)", self.processor.source)

    def _close_phrase_for_pause(self) -> None:
        if self._flushed_for_pause:
            return
        self._flushed_for_pause = True
        try:
            for event in self._segmenter.flush():
                self.processor.handle(event)
        except Exception:
            log.exception("Ошибка при закрытии фразы перед паузой (%s)", self.processor.source)

    def _process(self, chunk: AudioChunk) -> None:
        if not isinstance(chunk, AudioChunk):
            return  # кусок не от захвата: тихо пропускаем, а не AttributeError в потоке источника
        if self._prepare is not None:
            try:
                chunk = self._prepare(chunk)
            except Exception:  # обработка сломалась — дальше пишем звук как есть, но не теряем его
                log.exception("Предобработка звука отключена (%s)", self.processor.source)
                self._prepare = None
        self._on_level(self.processor.source, float(np.abs(chunk.samples).max(initial=0.0)))
        # если распознавание отстаёт или запись останавливается, черновики пропускаем — финальные фразы важнее
        skip_partials = self._stop.is_set() or self.queue.qsize() > 5
        for event in self._segmenter.feed(chunk.samples, chunk.t - self._t0):
            if event.kind == "partial" and skip_partials:
                continue
            self.processor.handle(event)
