"""Одна запись созвона: устройства, потоки распознавания, транскрипт и автосохранение.

Пока идёт запись, сторож раз в пару секунд проверяет устройства. Если в системе
выбрали другие наушники или микрофон либо устройство пропало, запись
переподключается к новому устройству, не теряя транскрипт.
"""

from __future__ import annotations

import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import numpy as np

from govorilka.aec import EchoCanceller, ReferenceTee
from govorilka.audio import AudioChunk, AudioError, AudioSystem, Capture
from govorilka.audio_base import PermissionDeniedError
from govorilka.config import DATA_DIR, MODELS_DIR, SAMPLE_RATE, SOURCE_MARK, SOURCE_MIC, SOURCE_NOTE, SOURCE_SYSTEM, SPEAKER_ME, SPEAKER_OTHERS, Settings
from govorilka.denoise import NoiseSuppressor
from govorilka.echo import is_echo
from govorilka.engines import Engines
from govorilka.names import assign_participants, suggest_names
from govorilka.pipeline import LevelCallback, PhraseProcessor, SourcePipeline, TextEvent
from govorilka.screen_backends import ScreenTarget, default_screen_source
from govorilka.screenrec import RecordingInfo, ScreenError, ScreenRecorder, auto_preset, sanitize_fps, sanitize_resolution, video_path_for, write_sidecar
from govorilka.speakers import Diarizer
from govorilka.transcript import AutoSaver, Transcript, Utterance
from govorilka import project_glossary, windownames
from govorilka.voice_commands import VoiceCommand, detect as detect_voice_command

log = logging.getLogger(__name__)

WATCH_EVERY_S = 2.0
QUEUE_WARN_AT = 400  # из 600 кусков по 0.1 с, то есть примерно 40 секунд отставания
RETRY_AFTER_S = 10.0  # как часто пробовать вернуть упавшее устройство, если выбор в системе не менялся
PERMISSION_RETRY_S = 60.0  # нет доступа — пробуем реже: каждый запуск помощника мог бы дёргать человека
MIC_SILENT_WARN_S = 20.0  # микрофон столько отдаёт только нули — говорим об этом
WATCHER_JOIN_S = 5.0
WINDOW_NAMES_RETRY_S = 10.0  # список участников открывают не сразу: вторая попытка прочитать окно через десять секунд
TRANSLATION_LAG_S = 10.0  # очередь живого перевода отстала больше — показываем признак отставания (FR-T3)
TRANSLATION_QUEUE_LIMIT = 64  # предел очереди перевода: старейшая ожидающая уходит в failed (аудит A-06)
TRANSLATION_DRAIN_S = 2.0  # на остановке дожимаем переводы не дольше этого, остаток — failed (AC-T3.2)
TRANSLATION_BUNDLE = "translation-ru-en"  # папка локальной модели перевода RU→EN в MODELS_DIR (каталог — шаг 4 плана LT-1)
TRANSLATION_BUNDLES = {"ru-en": TRANSLATION_BUNDLE, "en-ru": "translation-en-ru"}  # LT-2: EN→RU локально пока без бандла
_SCREEN_PRESET_HINTED: dict[str, bool] = {"done": False}  # авто-пресет качества видео уже объяснили человеку (M1 шаг 2)


@dataclass
class _Source:
    name: str  # SOURCE_MIC / SOURCE_SYSTEM
    find_device: str  # метод AudioSystem: default_mic / default_loopback
    pipeline: SourcePipeline
    capture_queue: object  # куда захват кладёт звук: очередь конвейера или «тройник» для эхоподавления
    capture: Capture | None = None


class _ScreenAudioHub:
    """Куда отводы от очередей захвата отдают звук: в активный рекордер экрана, если он есть (M1 шаг 1).

    Рекордер создаётся после запуска источников, а отводы ставятся раньше, — хаб живёт с начала
    сессии и молчит, пока записывать экран некому: звуковая запись от этого не зависит.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._recorder: ScreenRecorder | None = None

    def attach(self, recorder: ScreenRecorder) -> None:
        with self._lock:
            self._recorder = recorder

    def detach(self) -> None:
        with self._lock:
            self._recorder = None

    def feed(self, samples: object, taken_at: object) -> None:
        with self._lock:
            recorder = self._recorder
        if recorder is not None:
            recorder.feed_audio(samples, taken_at)


class _ScreenAudioTee:
    """Подменяет очередь захвата: кусок идёт в распознавание и копией — в микс видео (M1 шаг 1).

    По образцу ReferenceTee: сначала настоящая очередь, потом отвод; отвод никогда не роняет
    поток захвата, а битый кусок отключает отвод до конца сессии, но не распознавание.
    """

    def __init__(self, target: object, hub: _ScreenAudioHub) -> None:  # noqa: ANN001 — queue.Queue
        self._target = target
        self._hub = hub
        self._failed = False

    def put_nowait(self, chunk) -> None:  # noqa: ANN001 — AudioChunk
        try:
            self._target.put_nowait(chunk)
        finally:
            self._tap(chunk)

    def put(self, chunk, block=True, timeout=None) -> None:  # noqa: ANN001, ANN202 — как у queue.Queue
        try:
            self._target.put(chunk, block=block, timeout=timeout)
        finally:
            self._tap(chunk)

    def _tap(self, chunk) -> None:  # noqa: ANN001 — AudioChunk
        if self._failed:
            return
        try:
            self._hub.feed(chunk.samples, chunk.t)
        except Exception:  # noqa: BLE001 — отвод не должен ронять поток захвата
            self._failed = True
            log.exception("Отвод звука в запись экрана не принял кусок")


class Session:
    def __init__(
        self,
        settings: Settings,
        engines: Engines,
        title: str,
        on_text: Callable[[TextEvent], None],
        on_level: LevelCallback,
        on_notice: Callable[[str], None] = lambda _: None,
        screen_source: object = None,  # источник кадров для записи экрана; None — Qt-источник при старте
        disk_low_dialog: object = None,  # диалог «мало места» (M1 шаг 7, FR-9): True — пишем дальше; None — нет диалога
        translator: object = None,  # движок живого перевода (LT-1); None — фабрика или локальная модель при первом переводе
        translator_factory: Callable[[], object] | None = None,  # LT-2: фабрика движка от контроллера (облако); None — локально
        on_translation: Callable[[Utterance], None] = lambda _: None,  # реплика получила перевод: обновить ленту
        on_voice_command: Callable[[VoiceCommand, TextEvent], None] | None = None,  # «Вокс, …» из микрофона: фраза не становится репликой, её разбирает контроллер
    ) -> None:
        # настройки мусором: нет ни одного источника — тот же понятный отказ, а не AttributeError
        if not (getattr(settings, "capture_mic", False) or getattr(settings, "capture_system", False)):
            raise AudioError("Включите хотя бы один источник: микрофон или звук компьютера")
        self.transcript = Transcript(datetime.now(), title if isinstance(title, str) else "",
                                     getattr(settings, "participant_names", ()))
        self._settings = settings
        self._engines = engines
        # колбэки мусором: тихие заглушки, а не TypeError в потоке записи
        self._on_text = on_text if callable(on_text) else (lambda _e: None)
        self._on_level = on_level if callable(on_level) else (lambda *_a: None)
        self._on_notice = on_notice if callable(on_notice) else (lambda _m: None)
        self.saver = AutoSaver(self.transcript, getattr(settings, "transcripts_path", None) or DATA_DIR,
                               self._on_save_state)
        self._audio: AudioSystem | None = AudioSystem()
        self._sources: list[_Source] = []
        self._signature = AudioSystem.default_signature()
        self._retry_after = RETRY_AFTER_S
        self._mic_silent_warned = False
        self._watch_stop = threading.Event()
        self._watcher: threading.Thread | None = None
        self._device_lock = threading.Lock()  # переподключение и остановка не должны пересекаться
        self._closed = False
        self._started = True  # False — запуск не удался, и сохранять нечего
        self._canceller: EchoCanceller | None = None
        self._screen_source = screen_source
        self._disk_low_dialog = disk_low_dialog if callable(disk_low_dialog) else None
        self._screen_hub = _ScreenAudioHub()
        self._recorder: ScreenRecorder | None = None
        self.video_info: RecordingInfo | None = None  # итог записи экрана после остановки; None — экрана не было
        self._denoisers = {SOURCE_MIC: NoiseSuppressor(), SOURCE_SYSTEM: NoiseSuppressor()}  # волна 1: фон у источников разный
        self._noise_on = threading.Event()  # шумоподавление: снимок настройки, дальше — set_noise_suppression на лету
        if bool(getattr(settings, "noise_suppression", False)):
            self._noise_on.set()
        self._on_voice_command = on_voice_command if callable(on_voice_command) else None
        self._voice_on = threading.Event()  # команды «Вокс» из микрофона: снимок настройки, дальше — set_voice_commands на лету
        if bool(getattr(settings, "voice_commands_enabled", False)) and self._on_voice_command is not None:
            self._voice_on.set()
        # этап 3: термины проекта — снимок настройки на запись (как _translate_on выше)
        self._glossary_terms = project_glossary.parse_terms(getattr(settings, "project_glossary", ""))
        self._translator = translator
        self._translator_factory = translator_factory if callable(translator_factory) else None
        self._on_translation = on_translation if callable(on_translation) else (lambda _u: None)
        self._translate_on = bool(getattr(settings, "translate_enabled", False))
        _direction = getattr(settings, "translate_direction", "ru-en")  # снимок на старте записи, как _translate_on
        self._translate_direction = _direction if _direction in ("ru-en", "en-ru") else "ru-en"
        self._translation_queue: queue.Queue = queue.Queue(maxsize=TRANSLATION_QUEUE_LIMIT)
        self._translation_thread: threading.Thread | None = None
        self._translation_load_lock = threading.Lock()  # первая загрузка движка — только под ним, не под замком сессии
        self._translation_stop = threading.Event()
        self._translation_failed: dict[int, Utterance] = {}
        self._translation_pending: set[int] = set()  # id реплик в очереди/работе перевода: лента рисует «перевожу…» (шаг 5)
        self._lag_s = TRANSLATION_LAG_S
        self.translation_lagging = False
        self._diarizers: dict[str, Diarizer] = {}
        self._t0 = time.monotonic()
        self.paused = False
        self._last_retry = 0.0
        self._last_notice = ""
        self._lock = threading.Lock()
        self.device_names: list[str] = []
        self._link_cancel()

    def _link_cancel(self) -> None:
        """Mac: помощник захвата, который ещё запускается, бросит ждать, как только запись остановят."""
        if self._audio is not None and hasattr(self._audio, "cancel"):
            self._audio.cancel = self._watch_stop

    @property
    def path(self) -> Path:
        return self.saver.path

    def start(self) -> None:
        t0 = time.monotonic()
        self._t0 = t0
        if self._settings.echo_filter and self._settings.capture_mic and self._settings.capture_system:
            self._canceller = self._make_canceller()
        try:
            if self._settings.capture_mic:
                self._add_source(SOURCE_MIC, SPEAKER_ME, "default_mic", t0, diarize=False)
            if self._settings.capture_system:
                self._add_source(SOURCE_SYSTEM, SPEAKER_OTHERS, "default_loopback", t0, self._settings.split_speakers)
            errors = self._open_captures()
            if errors:  # при старте любая неудача — ошибка
                # отказ в доступе отдаём как есть: окно предложит сбросить разрешение
                denied = next((exc for _, exc in errors if isinstance(exc, PermissionDeniedError)), None)
                raise denied or AudioError("; ".join(f"{speaker}: {exc}" for speaker, exc in errors))
        except Exception:  # не оставляем открытыми уже запущенные потоки и устройства
            self._started = False  # запись не началась: пустой файл в папке разговоров не нужен
            self.stop()
            raise
        self._watcher = threading.Thread(target=self._watch_devices, name="device-watcher", daemon=True)
        self._watcher.start()
        if self._settings.split_speakers and self._settings.capture_system and not self.transcript.names:
            # имена участников из окна созвона читаем в фоне: запись не ждёт ни окна, ни разрешений
            threading.Thread(target=self._read_window_names, name="window-names", daemon=True).start()
        self.saver.save()
        self._start_screen()  # экран — дополнение: его отказ не прерывает уже идущую запись звука

    def diarizers(self) -> dict[str, Diarizer]:
        """Отпечатки голосов по источникам — для уточнения после созвона (аудит A-05: сначала flush)."""
        for diarizer in self._diarizers.values():
            diarizer.flush()
        return {name: d for name, d in self._diarizers.items() if d.history}

    def _add_source(self, name: str, speaker: str, find_device: str, t0: float, diarize: bool) -> None:
        try:  # движки мусором/неполные: понятный отказ, а не AttributeError на engines.recognizer
            embed = self._engines.speakers.embed if diarize else None
            recognizer = self._engines.recognizer
            detector = self._engines.vad.detector()
        except (AttributeError, TypeError) as exc:
            raise AudioError("Модели не загружены: запись не началась") from exc
        diarizer = Diarizer(embed) if diarize else None
        if diarizer is not None:
            self._diarizers[name] = diarizer
        processor = PhraseProcessor(
            name, speaker, recognizer, self._handle_text, diarizer, on_problem=self._notify,
            on_relabel=self._relabel, glossary_terms=self._glossary_terms,
        )
        canceller = self._canceller
        denoiser = self._denoisers.get(name)  # источник вне словаря — без шумодава, как раньше

        def prepare(chunk: AudioChunk) -> AudioChunk:
            # волна 1: эхоподавление (микрофон) → шумоподавление (оба источника) → нарезка на фразы.
            # prepare стоит всегда: шумодав включается на лету посреди записи, конвейер не пересоздаём.
            samples, start = chunk.samples, chunk.t
            if canceller is not None and name == SOURCE_MIC:
                samples, start = canceller.process(samples, start)
            if denoiser is not None and self._noise_on.is_set():
                try:
                    filtered = denoiser.process(samples)
                except Exception:  # noqa: BLE001 — шумодав не должен ронять звук: дальше пишем как есть
                    log.exception("Шумоподавление отключено (%s): ошибка обработки звука", name)
                    self._noise_on.clear()
                else:
                    if isinstance(filtered, np.ndarray) and filtered.ndim == 1:
                        samples = filtered
            if samples is chunk.samples and start == chunk.t:
                return chunk
            return AudioChunk(samples, start)

        pipeline = SourcePipeline(processor, detector, t0, self._on_level, prepare)
        pipeline.start()
        # M1 шаг 1: отвод в микс видео — прямо над очередью конвейера, под ReferenceTee эхоподавления;
        # ставится всегда, хаб молчит без рекордера экрана
        capture_queue = self._screen_tap(pipeline.queue)
        if canceller is not None and name == SOURCE_SYSTEM:
            capture_queue = ReferenceTee(capture_queue, canceller)
        self._sources.append(_Source(name, find_device, pipeline, capture_queue))

    def _screen_tap(self, target: object) -> _ScreenAudioTee:
        """Отвод в запись экрана поверх очереди захвата: распознавание получает кусок первым."""
        return _ScreenAudioTee(target, self._screen_hub)

    def _make_canceller(self) -> EchoCanceller | None:
        """Эхоподавление нужно, только когда пишутся и микрофон, и колонки. Не завелось — работаем без него."""
        try:
            return EchoCanceller()
        except Exception:  # нет нативной библиотеки на этой системе и т. п.
            log.exception("Эхоподавление недоступно")
            self._notify("Эхоподавление недоступно, повторы убирает только текстовый фильтр")
            return None

    def _open_captures(self) -> list[tuple[str, AudioError]]:
        """Открывает то, что ещё не открыто. Сбой одного источника не мешает другому."""
        if self._audio is None:
            self._audio = AudioSystem()
            self._link_cancel()
        errors = []
        for source in self._sources:
            if source.capture is not None:
                continue
            if self._watch_stop.is_set():  # идёт остановка — не тратим время на новые устройства
                break
            try:
                device = getattr(self._audio, source.find_device)()
                source.capture = self._audio.open_capture(device, source.capture_queue)
            except AudioError as exc:
                errors.append((source.pipeline.processor.speaker, exc))
        self.device_names = [
            f"{s.pipeline.processor.speaker}: {s.capture.device.name}" for s in self._sources if s.capture
        ]
        return errors

    # ---------- смена устройств ----------

    def _watch_devices(self) -> None:
        while not self._watch_stop.wait(WATCH_EVERY_S):
            try:
                self._check_devices()
            except Exception:  # сторож не должен умирать — без него запись не переживёт смену наушников
                log.exception("Ошибка проверки устройств")

    def _on_save_state(self, error: str | None) -> None:
        if error:
            self._notify(f"Не могу сохранить транскрипт ({error}). Освободите место или смените папку в настройках.")
        else:
            self._notify("Сохранение транскрипта снова работает")

    def _check_backlog(self) -> None:
        """Распознавание не успевает за речью: очередь звука почти полная, дальше звук начнёт теряться."""
        if any(s.pipeline.queue.qsize() > QUEUE_WARN_AT for s in self._sources):
            self._notify("Распознавание не успевает за речью: часть звука может потеряться. Закройте лишние программы.")

    def _check_devices(self) -> None:
        self._check_backlog()
        signature = AudioSystem.default_signature()
        if signature is not None and signature != self._signature:
            # в системе выбрали другое устройство: PortAudio читает список устройств только при запуске,
            # поэтому переоткрываем звуковую систему целиком
            self._signature = signature
            self._reconnect(full=True, reason="сменилось устройство")
            return
        broken = [s for s in self._sources if s.capture is None or not s.capture.is_alive()]
        denied = next((getattr(s.capture, "permission_error", None) for s in broken if getattr(s.capture, "permission_error", None)), None)
        if denied is not None:
            # доступ отозван или устарел (после переустановки): объясняем один раз и пробуем реже, без запросов
            self._retry_after = PERMISSION_RETRY_S
            self._notify(str(denied))
        if broken and time.monotonic() - self._last_retry >= self._retry_after:
            self._reconnect(full=False, reason="устройство пропало")  # исправные источники не трогаем
        self._check_silent_mic()

    def _check_silent_mic(self) -> None:
        """Микрофон жив, но отдаёт одни нули (AirPods в неверном режиме, выключенный вход) — иначе это незаметно:
        ни ошибки, ни текста."""
        for source in self._sources:
            silent_for = getattr(source.capture, "silent_for", None)
            if source.name != SOURCE_MIC or silent_for is None or self.paused:
                continue
            if silent_for() >= MIC_SILENT_WARN_S and not self._mic_silent_warned:
                self._mic_silent_warned = True
                self._notify("Микрофон молчит: звука нет уже 20 секунд. Проверьте устройство ввода (AirPods?) в настройках звука системы")
            elif silent_for() < 1.0:
                self._mic_silent_warned = False

    def _reconnect(self, full: bool, reason: str) -> None:
        with self._device_lock:
            if self._closed:
                return
            self._last_retry = time.monotonic()
            if full:
                self._close_captures(everything=True)
                self._audio = None
            else:
                self._close_captures(everything=False)
            try:
                errors = self._open_captures()
            except Exception as exc:  # например, не поднялась звуковая система
                log.exception("Не удалось переподключить устройства")
                errors = [("", AudioError(str(exc)))]
        if not errors:
            self._retry_after = RETRY_AFTER_S
        if errors:
            self._notify(f"Запись: {reason}, устройство пока недоступно ({'; '.join(f'{speaker}: {exc}' if speaker else str(exc) for speaker, exc in errors)}). Пробую снова…")
        else:
            self._notify(f"Запись: {reason}, переключился → {'; '.join(self.device_names)}")

    def _notify(self, message: str) -> None:
        if message != self._last_notice:  # одно и то же сообщение не повторяем при каждой попытке
            self._last_notice = message
            self._on_notice(message)

    def _close_captures(self, everything: bool) -> None:
        """everything=False закрывает только упавшие источники и оставляет звуковую систему."""
        for source in self._sources:
            if source.capture is None or (not everything and source.capture.is_alive()):
                continue
            try:
                source.capture.stop()
            except Exception:
                log.exception("Ошибка при закрытии устройства")
            source.capture = None
        if everything and self._audio is not None:
            try:
                self._audio.close()
            except Exception:
                log.exception("Ошибка при закрытии звуковой системы")

    # ---------- текст ----------

    def _handle_text(self, event: TextEvent) -> None:
        if not isinstance(event, TextEvent):
            return  # событие не от распознавания: одна битая фраза не должна ронять запись
        if event.kind != "final":
            self._on_text(event)
            return
        # этап 1: «Вокс, …» из своего микрофона — служебная фраза, а не реплика: не кладём
        # её в транскрипт, не показываем в ленте и не скармливаем подсказкам. Слушаем только
        # микрофон «Я»: собеседник, позвавший свой «вокс», — просто разговор.
        voice_on = getattr(self, "_voice_on", None)
        voice_handler = getattr(self, "_on_voice_command", None)
        if voice_on is not None and voice_handler is not None and voice_on.is_set() and event.source == SOURCE_MIC:
            command = detect_voice_command(event.text)
            if command is not None:
                try:
                    voice_handler(command, event)
                except Exception:  # noqa: BLE001 — команда не должна ронять запись разговора
                    log.exception("Голосовая команда «Вокс» не исполнилась")
                # partial-превью команды в UI иначе остаётся висеть live-текстом до следующей фразы
                self._on_text(replace(event, kind="discard", text=""))
                return
        utterance = Utterance(event.speaker, event.start, event.text, event.end, event.source, event.speaker,
                              marks=event.marks)
        echoes: list[Utterance] = []  # старые реплики микрофона, оказавшиеся эхом этой фразы
        with self._lock:
            dropped = False
            if self._settings.echo_filter:
                dropped, echoes = self._drop_echo(utterance)
            if dropped:
                self._on_text(replace(event, kind="discard", text=""))
                return
            stored = self.transcript.add(utterance)
            if utterance.source == SOURCE_SYSTEM:
                self._assign_participants()
            # кто-то представился или к кому-то обратились по имени (только если голоса различаются: иначе
            # «Собеседник» — это все сразу, и имя одного досталось бы всем)
            if utterance.source == SOURCE_SYSTEM and SOURCE_SYSTEM in self._diarizers:
                heard = self._name_from_speech()
                if heard:
                    self._notify(f"Узнал по разговору: {', '.join(heard)}. Если ошибся — нажмите на имя в ленте")
            self.saver.save()
        # перевод в очередь — после замка: первая загрузка его движка не должна держать _lock (клик отметки в UI ждал бы её)
        self._enqueue_translation(stored)
        for old in echoes:
            # лента и подсказки уже видели эту реплику: отзываем её явно, иначе в окне останется эхо
            self._on_text(TextEvent(old.source, old.speaker, "discard", old.text, old.start, old.end))
        self._on_text(event)

    def _read_window_names(self) -> None:
        """Имена участников из окна созвона (Zoom, Телемост…): голоса подписываются без представлений.

        Удобство, а не условие записи: окно может быть закрыто или список не открыт — тогда просто молчим
        и работаем как раньше. Список открывают не сразу, поэтому пробуем дважды.
        """
        for attempt in range(2):
            if attempt and self._watch_stop.wait(WINDOW_NAMES_RETRY_S):
                return  # запись остановили, пока ждали повторной попытки
            try:
                app, names = windownames.read()
            except Exception:  # noqa: BLE001 — чтение чужого окна не должно ломать запись
                log.exception("Не прочитал список участников из окна")
                return
            if not names:
                continue
            with self._lock:
                if self._closed or self.transcript.names:  # имена уже есть (из настроек) — не затираем
                    return
                self.transcript.names = tuple(names)
            self._notify(f"Прочитал участников из окна {app}: {', '.join(names)}. Если имя не то — нажмите на него в ленте")
            return

    def _assign_participants(self) -> None:
        """Имена участников из списка (настройки или окно созвона) — новым голосам по порядку появления."""
        if not self.transcript.names:
            return
        items, aliases, _user = self.transcript.snapshot()
        named = self.transcript.name_voices(
            assign_participants(items, {SOURCE_SYSTEM}, aliases, self.transcript.names)
        )
        if named:
            self._notify(f"Участники из списка: {', '.join(named)}. Если перепутал — нажмите на имя в ленте")

    def _name_from_speech(self) -> list[str]:
        items, aliases, _user = self.transcript.snapshot()
        return self.transcript.name_voices(suggest_names(items, {SOURCE_SYSTEM}, aliases))

    def _relabel(self, source: str, labels: dict[float, str]) -> None:
        """Пересчёт голосов поправил подписи прошлых фраз: правим транскрипт и файл (лента обновится со следующим текстом)."""
        with self._lock:
            if self.transcript.relabel(source, labels):
                self.saver.save()

    def _drop_echo(self, utterance: Utterance) -> tuple[bool, list[Utterance]]:
        """(текущую отбросить, уже убранные старые): реплика микрофона оказалась эхом колонок.

        Финалы приходят из двух потоков в любом порядке, поэтому проверяем в обе стороны:
        новую фразу микрофона против собеседников и старые фразы микрофона против новой фразы собеседника.
        Старые эхи возвращаем: их оператор уже показал, и отзыв нужен отдельным discard-событием.
        """
        if not isinstance(utterance, Utterance):
            return False, []
        current = self.transcript.utterances
        others = [u for u in current if u.source == SOURCE_SYSTEM]
        if utterance.source == SOURCE_MIC:
            return is_echo(utterance, others), []
        others.append(utterance)
        echoes = [u for u in current if u.source == SOURCE_MIC and is_echo(u, others)]
        if echoes:
            self.transcript.remove(echoes)
        return False, echoes

    # ---------- пауза и отметки ----------

    def elapsed(self) -> float:
        """Секунды от начала записи — в тех же единицах, что и время реплик."""
        return time.monotonic() - self._t0

    def pause(self) -> None:
        if self.paused or self._closed:
            return
        self.paused = True
        for source in self._sources:
            source.pipeline.pause()
        if self._recorder is not None:
            self._recorder.set_paused(True)  # экран на паузе вместе со звуком
        self._add_note(SOURCE_NOTE, "Пауза")

    def resume(self) -> None:
        if not self.paused or self._closed:
            return
        self.paused = False
        for source in self._sources:
            source.pipeline.resume()
        if self._recorder is not None:
            self._recorder.set_paused(False)
        self._add_note(SOURCE_NOTE, "Запись продолжена")

    def add_mark(self, text: str = "Отметка") -> None:
        """Отметка момента: «тут обсуждали баг». В транскрипте и в запросе к Claude видна как ★."""
        self._add_note(SOURCE_MARK, text)

    def add_note(self, text: str) -> None:
        """Служебная строка в транскрипт (этап 1: задача голосом видна в ленте, но не реплика человека)."""
        self._add_note(SOURCE_NOTE, text if isinstance(text, str) else "")

    def _add_note(self, source: str, text: str) -> None:
        now = self.elapsed()
        with self._lock:
            self.transcript.add(Utterance("", now, text, now, source))
            self.saver.save()
        self._on_text(TextEvent(source, "", "final", text, now, now))

    # ---------- живой перевод реплик (LT-1) ----------

    def _ensure_translator(self) -> bool:
        """Движок перевода: внедрённый (тесты), фабрика контроллера (облако, LT-2) или локальная модель.

        Недоступен — одно уведомление и перевод выключен до следующей сессии:
        запись разговора из-за перевода не страдает никогда.
        """
        if self._translator is not None:
            return True
        if not self._translate_on:
            return False
        from govorilka.translate import LocalTranslator, TranslateError

        try:
            if self._translator_factory is not None:
                self._translator = self._translator_factory()  # облако: нет ключа — TranslateError по-русски (AC-T1.2)
            else:
                bundle = TRANSLATION_BUNDLES.get(self._translate_direction, TRANSLATION_BUNDLE)
                self._translator = LocalTranslator(MODELS_DIR / bundle)
        except TranslateError as exc:
            self._notify(f"Живой перевод недоступен: {exc}")
            self._translate_on = False
            self._translator = None
            return False
        except Exception:  # noqa: BLE001 — любая беда с движком: только уведомление
            log.exception("Движок перевода не подготовился")
            self._notify("Живой перевод недоступен: не удалось подготовить движок перевода")
            self._translate_on = False
            return False
        return True

    def _ensure_translation_thread(self) -> bool:
        """Поток перевода жив? Первая загрузка движка идёт здесь — без замка сессии.

        Звать с горячего пути и из UI-повтора: раньше загрузка локальной модели перевода
        происходила под _lock на первой же реплике, и клик отметки в окне ждал её конца.
        """
        thread = self._translation_thread
        if thread is not None and thread.is_alive():
            return True
        with self._translation_load_lock:
            thread = self._translation_thread
            if thread is not None and thread.is_alive():
                return True
            if not self._ensure_translator():
                return False
            self._translation_stop.clear()
            self._translation_thread = threading.Thread(target=self._translation_loop, name="translation", daemon=True)
            self._translation_thread.start()
            return True

    def _enqueue_translation(self, utterance: Utterance | None) -> None:
        """Ставит финальную реплику в очередь перевода. Зовётся уже вне замка сессии из _handle_text.

        Только реплики людей с текстом: служебные и пустые перевод не получают (FR-T2).
        Очередь с пределом (аудит A-06), put_nowait: горячий путь распознавания ничего не ждёт
        (AC-T3.1), а безразмерная очередь на длинном звонке росла памятью и отдавала переводы
        сильно запоздавшими. Переполнилась — самую старую ожидающую помечаем failed (её можно
        перевести кнопкой в ленте), свежую ставим на её место.
        """
        if (not self._translate_on or not isinstance(utterance, Utterance) or not utterance.text.strip()
                or utterance.source in (SOURCE_MARK, SOURCE_NOTE)):
            return
        if self._translation_thread is None or not self._translation_thread.is_alive():
            if not self._ensure_translation_thread():
                self._translation_failed[id(utterance)] = utterance  # кнопка повтора в ленте дожмёт позже
                return
        item = (utterance, utterance.text, time.monotonic())
        try:
            self._translation_queue.put_nowait(item)
        except queue.Full:
            try:
                dropped, _text, _at = self._translation_queue.get_nowait()
            except queue.Empty:  # воркер успел всё разобрать между проверкой и взятием
                dropped = None
            if dropped is not None:
                self._translation_failed[id(dropped)] = dropped
                self._translation_pending.discard(id(dropped))
            try:
                self._translation_queue.put_nowait(item)  # место освободил воркер или выкинутая старая
            except queue.Full:
                self._translation_failed[id(utterance)] = utterance
                return
        self._translation_pending.add(id(utterance))

    def _translation_loop(self) -> None:
        """Фоновый перевод одним потоком, строго по порядку поступления (AC-T3.1)."""
        while not self._translation_stop.is_set():
            try:
                utterance, text, enqueued_at = self._translation_queue.get(timeout=0.2)
            except queue.Empty:
                self.translation_lagging = False  # очередь пуста — отставать некому
                continue
            if time.monotonic() - enqueued_at > self._lag_s:
                self.translation_lagging = True
            try:
                result = self._translator.translate(text)  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 — движок отказал на этой реплике: в failed и дальше
                log.exception("Живой перевод реплики не удался")
                self._translation_failed[id(utterance)] = utterance
                self._translation_pending.discard(id(utterance))
                continue
            if not isinstance(result, str) or not result:
                self._translation_failed[id(utterance)] = utterance
                self._translation_pending.discard(id(utterance))
                continue
            if self._translation_stop.is_set():
                # Остановка уже дожималась и не дождалась: поздний результат не применяем и файл
                # не переписываем — иначе saver воскресит уже закрытый или переименованный файл (аудит C-01)
                self._translation_failed[id(utterance)] = utterance
                self._translation_pending.discard(id(utterance))
                continue
            updated: Utterance | None = None
            with self._lock:
                # LT-2: язык перевода — от движка (локальный/фейк по умолчанию EN), нужен подписи в файле и ленте
                updated = self.transcript.set_translation(utterance, result, getattr(self._translator, "lang", ""))
                if updated is not None:
                    self._translation_failed.pop(id(utterance), None)
                    self.saver.save()
            self._translation_pending.discard(id(utterance))
            if updated is not None:
                self._on_translation(updated)
            # updated is None: реплику уже убрали (эхо/правка) — тихо отпускаем

    def _finish_translation(self) -> None:
        """Остановка: дожимаем очередь не дольше TRANSLATION_DRAIN_S, остаток помечаем failed (AC-T3.2)."""
        self._translation_stop.set()
        thread, self._translation_thread = self._translation_thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=TRANSLATION_DRAIN_S)
        while True:
            try:
                utterance, _text, _at = self._translation_queue.get_nowait()
            except queue.Empty:
                break
            self._translation_failed[id(utterance)] = utterance
            self._translation_pending.discard(id(utterance))

    def translation_failures(self) -> list[Utterance]:
        """Реплики, чей перевод не удался: плашка в ленте и кнопка повтора — шаг 5 (UI)."""
        return list(self._translation_failed.values())

    def pending_translation_ids(self) -> set[int]:
        """id реплик, чей перевод ещё в очереди или в работе: лента рисует «перевожу…» (шаг 5)."""
        return set(self._translation_pending)

    def retry_translation(self, utterance: Utterance) -> bool:
        """Повторный перевод реплики после сбоя; True — поставлено в очередь заново."""
        if not self._translate_on or not isinstance(utterance, Utterance):
            return False
        with self._lock:
            current = next((u for u in self.transcript.utterances if u is utterance or u == utterance), None)
            if current is None:
                return False
            self._translation_failed.pop(id(utterance), None)
            self._translation_failed.pop(id(current), None)
        self._enqueue_translation(current)  # вне замка: поток/движок могут подниматься с загрузкой модели
        return True

    # ---------- запись экрана (дополнение к звуку) ----------

    def _start_screen(self) -> None:
        """Запускает рекордер экрана, если включено в настройках; отказ — только уведомление.

        Видео нужно для синхронизации с репликами: offset_s рекордер считает от self._t0,
        то есть от того же нуля, что и время реплик в транскрипте.
        """
        if not getattr(self._settings, "record_screen", False) or self._recorder is not None:
            return
        if self._screen_source is False:
            return  # пикер сказал «только звук» (M1 шаг 4, AC-1.3): видео в этот раз нет, и это не ошибка
        # M1 шаг 2: качество из настроек; на слабом железе умолчания понижает авто-пресет — один раз объясняем
        fps = sanitize_fps(getattr(self._settings, "record_fps", 30))
        resolution = sanitize_resolution(getattr(self._settings, "record_resolution", "native"))
        try:
            from govorilka.summary import total_ram_gb

            preset_fps, preset_resolution = auto_preset(os.cpu_count(), total_ram_gb())
        except Exception:  # noqa: BLE001 — железо не узнали: настройки человека как есть
            preset_fps, preset_resolution = fps, resolution
        lowered = False
        if fps == 30 and preset_fps < fps:
            fps, lowered = preset_fps, True
        if resolution == "native" and preset_resolution != "native":
            resolution, lowered = preset_resolution, True
        if lowered and not _SCREEN_PRESET_HINTED["done"]:
            _SCREEN_PRESET_HINTED["done"] = True
            self._notify(f"Подобрали качество записи экрана под ваш компьютер: {fps} кадров/с, {resolution}. "
                         "Изменить можно в настройках, раздел «Запись»")
        source = self._screen_source
        if source is None or isinstance(source, ScreenTarget):
            # M1 шаг 5: платформенный источник (FR-2); явный объект источника (тесты/прежние пути) идёт как есть
            try:
                source = default_screen_source(fps, None if source is None else source)
            except ScreenError as exc:
                self._notify(f"Запись экрана не началась: {exc}")
                return
            except Exception:  # noqa: BLE001 — экран не должен ронять запись разговора (AC-2.2)
                log.exception("Не выбрал источник записи экрана")
                self._notify("Запись экрана не началась")
                return
        dialog = self._disk_low_dialog

        def ask_disk_low(free_bytes: int) -> bool:
            # M1 шаг 7 (FR-9): диалог человека; без него или мусором — не продолжать
            if dialog is None:
                return False
            try:
                return dialog(free_bytes) is True
            except Exception:  # noqa: BLE001 — диалог упал: рекордер остановит видео сам
                log.exception("Диалог о месте на диске не состоялся")
                return False

        recorder: ScreenRecorder | None = None
        try:
            recorder = ScreenRecorder(
                source, video_path_for(self.path), session_t0=self._t0, fps=fps, resolution=resolution,
                with_audio=bool(getattr(self._settings, "capture_mic", False)
                                or getattr(self._settings, "capture_system", False)),
                audio_rate=SAMPLE_RATE, on_disk_low=ask_disk_low, on_disk_stop=self._on_video_disk_stop,
            )
            # рекордер может сам остановиться из-за места ещё до конца start(): он зовёт колбэк
            # из своего потока, поэтому себя мы публикуем раньше и хаб вешаем только на живого
            self._recorder = recorder
            recorder.start()
        except ScreenError as exc:
            if self._recorder is recorder:
                self._recorder = None
            self._notify(f"Запись экрана не началась: {exc}")
            return
        except Exception:  # noqa: BLE001 — экран не должен ронять запись разговора
            if self._recorder is recorder:
                self._recorder = None
            log.exception("Запись экрана не началась")
            self._notify("Запись экрана не началась")
            return
        if self._recorder is recorder:  # не успели остановить из-за диска — звук в видео не несём
            self._screen_hub.attach(recorder)  # с этого момента отводы захвата несут звук в видео
            # M1 шаг 8 (FR-12): каждый старт с видео ненавязчиво напоминает предупредить участников
            self._notify("Идёт запись экрана. Предупредите участников.")

    def _on_video_disk_stop(self) -> None:
        """Рекордер сам завершил видео из-за места на диске (M1 шаг 7, AC-9.2).

        Зовётся из потока рекордера уже после финализации файла: штатно кладём итог рядом
        с транскриптом (повторный stop() рекордера отдаёт тот же итог), звук и текст идут дальше.
        """
        if self._recorder is None:
            self._notify("Видео остановлено: закончилось место на диске. Звук и транскрипт продолжаются")
            return
        self._finish_screen()
        if self.video_info is not None:
            self._notify("Видео остановлено: закончилось место на диске. Видео сохранено рядом "
                         "с транскриптом, звук и транскрипт продолжаются")
        else:
            self._notify("Видео остановлено: закончилось место на диске. Звук и транскрипт продолжаются")

    def set_noise_suppression(self, enabled: object) -> None:
        """Шумоподавление на лету (волна 1): тумблер в настройках во время записи — без перезапуска.

        Только настоящие True/False переключают (мусор — молча мимо, как у экрана).
        При включении оценка шума начинается заново от текущего звука: первые фразы
        чистятся слабее, дальше шумодав «услышит» фон.
        """
        if enabled is True:
            for denoiser in self._denoisers.values():
                denoiser.reset()
            self._noise_on.set()
        elif enabled is False:
            self._noise_on.clear()

    def set_voice_commands(self, enabled: object) -> None:
        """Команды «Вокс» на лету (этап 1): тумблер в настройках во время записи — без перезапуска.

        Только настоящие True/False переключают; работает лишь когда сессия получила
        обработчик команд от контроллера (без него перехватывать некому и нечего).
        """
        if enabled is True and self._on_voice_command is not None:
            self._voice_on.set()
        elif enabled is False:
            self._voice_on.clear()

    def set_screen_enabled(self, enabled: object) -> None:
        """Переключение записи экрана на лету (M1 шаг 6, AC-13.2; решает OQ-1).

        Выключение немедленно и штатно завершает видео (файл + sidecar), запись звука и текста
        продолжаются. Включение в этой же записи ничего не запускает — подействует со следующей.
        """
        if enabled is not False or self._recorder is None:
            return
        self._finish_screen()  # тот же штатный путь, что остановка записи: файл не теряем
        if self.video_info is not None:
            self._notify("Запись экрана остановлена: видео сохранено рядом с транскриптом")
        else:  # _finish_screen уже записал причину в журнал; врём не больше, чем случилось
            self._notify("Запись экрана остановлена")

    def _finish_screen(self) -> None:
        """Останавливает рекордер и кладёт рядом с транскриптом .video.json; сбой — только в журнал."""
        self._screen_hub.detach()
        recorder, self._recorder = self._recorder, None
        if recorder is None:
            return
        try:
            info = recorder.stop()
        except Exception:  # noqa: BLE001 — транскрипт сохраняем ниже в любом случае
            log.exception("Запись экрана не сохранилась")
            return
        self.video_info = info
        try:
            write_sidecar(self.path, info)
        except Exception:  # noqa: BLE001
            log.exception("Не записал описание видео рядом с транскриптом")

    # ---------- остановка ----------

    def stop(self) -> Path | None:
        self._watch_stop.set()
        if self._watcher and self._watcher is not threading.current_thread():
            self._watcher.join(timeout=WATCHER_JOIN_S)  # помощник мог запускаться: он сам увидит отмену
        with self._device_lock:
            if self._closed:
                return self.saver.path
            self._closed = True
            self._close_captures(everything=True)
        # каждый поток отдельно: сбой одного не должен мешать сохранить текст
        for source in self._sources:
            try:
                source.pipeline.stop()
            except Exception:
                log.exception("Ошибка при остановке распознавания")
        self._finish_translation()  # переводы дожимаем сейчас: финальное сохранение ниже заберёт результат
        self._finish_screen()  # видео рядом с текстом: сбой здесь не должен мешать сохранить транскрипт
        if not self._started:
            return None
        with self._lock:
            return self.saver.save()

    def save(self) -> Path | None:
        with self._lock:
            return self.saver.save()
