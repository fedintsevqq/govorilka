"""Логика приложения без интерфейса.

Окно, трей и круговое меню только зовут методы контроллера и слушают его события. Так одно и то же
поведение работает из любого места интерфейса и проверяется тестами без экрана.

Методы вызываются из потока интерфейса. События приходят из любых потоков: интерфейс сам
переносит их в свой поток (в Qt это делают сигналы).
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterator
from contextlib import contextmanager
import shutil
import statistics
import subprocess
import sys
import threading
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path

from govorilka import autostart, permissions, single_instance
from govorilka.audio import AudioError
from govorilka.audio_base import PermissionDeniedError
from urllib.parse import quote

from govorilka import ai, assistant, brief, desktop_apps, docx_export, export, exporters, features, glossary, hwpreset, memory, models, rag_index, search, screenrec, secrets_store, summary, textclean, tts, updates, version, voice_commands, vox, words
from govorilka.claude_bridge import ClaudeNotFoundError, build_prompt, open_in_claude
from govorilka.dictation import Dictation, SpeechGate
from govorilka.wakeword import WakeCapture
from govorilka.config import FROZEN, DATA_DIR, SOURCE_MARK, SOURCE_MIC, SOURCE_NOTE, SOURCE_SYSTEM, SPEAKER_FILE, SPEAKER_OTHERS, Settings, load_settings, save_settings
from govorilka.engines import Engines, load_engines
from govorilka.filejob import CANCELLED, FileJob
from govorilka.hotkeys import (
    HotkeyWatcher,
    conflicts_with_language_switch,
    format_chord,
    input_monitoring_status,
    parse_chord,
    request_input_monitoring,
    windows_language_switch,
)
from govorilka.pipeline import TextEvent
from govorilka.refine import refine_transcript, remember_names
from govorilka.recognizer import RecognizerError
from govorilka.session import Session
from govorilka.screenrec import recover_incomplete_videos
from govorilka.transcript import Transcript, Utterance, organize_transcripts, prune_old_videos, write_atomic
from govorilka.translate import CloudTranslator, TranslateError
from govorilka.voices import VoiceBook

log = logging.getLogger(__name__)

_SCREEN_UNSET = object()  # источник экрана не выбирали: сессия возьмёт главный экран по умолчанию (M1 шаг 4)

AUTO_CHECK_DELAY_S = 8.0  # даём окну и моделям спокойно запуститься
AUTO_CHECK_EVERY_S = 24 * 3600
RECORDING_FREE_MIN = 500 * 1024 * 1024  # запас места под запись: текст пишется весь созвон, место должно быть заранее
RECOGNITION_DELAY_MAX_S = 300.0  # волна 0 шаг 3: дольше пяти минут «задержка» — уже не задержка, а неправда
RECOGNITION_LATENCY_WINDOW = 20  # LT-1 шаг 0: подпись показывает медиану последних замеров, а не последнее случайное значение


def recognition_delay_s(elapsed: object, end: object) -> float:
    """Задержка «сказал → текст» (волна 0 шаг 3): сколько прошло от конца фразы до её появления.

    Оба значения — секунды от начала записи (настенный таймлайн pipeline; пауза его не сдвигает:
    во время паузы звука нет, и метки фраз после неё остаются честными).
    -1.0 — «неизвестно»: мусорный тип, NaN/inf, метки сильно разошлись или задержка абсурдна.
    Мелкое расхождение меток (текст пришёл формально раньше конца фразы) — 0.0, а не минус.
    """
    for value in (elapsed, end):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            return -1.0
    delay = float(elapsed) - float(end)
    if delay > RECOGNITION_DELAY_MAX_S or delay < -1.0:
        return -1.0
    return max(delay, 0.0)


def _disk_room_error(folder: Path) -> str | None:
    """Причина, по которой не стоит начинать из-за места на диске, — или None, если место есть.

    Диск не узнали — не мешаем начинать: если место кончится по ходу, запись и так скажет об этом.
    """
    try:
        free = shutil.disk_usage(folder).free
    except (OSError, TypeError, ValueError):
        return None  # папка не похожа на путь (None от вызывающего): диск не узнали — не мешаем начинать
    if free >= RECORDING_FREE_MIN:
        return None
    return (f"Не хватает места на диске: свободно {free // 1024**2} МБ, нужно хотя бы 500 МБ — "
            "сохранённый текст должен помещаться на диск. Освободите место и попробуйте ещё раз")


class AppState(str, Enum):
    IDLE = "idle"
    STARTING = "starting"  # грузятся модели, открываются устройства
    RECORDING = "recording"
    PAUSED = "paused"
    STOPPING = "stopping"  # дописываются последние фразы
    FILE = "file"  # расшифровывается файл


class Listener:
    """События контроллера. По умолчанию ничего не делают — переопределяйте нужные."""

    def on_state(self, state: AppState) -> None: ...
    def on_status(self, text: str) -> None: ...
    def on_text(self, event: TextEvent) -> None: ...
    def on_translation(self, utterance: Utterance) -> None: ...  # LT-1: реплика получила живой перевод — обновить ленту
    def on_recognition_latency(self, seconds: float) -> None: ...  # волна 0 шаг 3: задержка «сказал → текст»; < 0 — неизвестно
    def on_level(self, source: str, level: float) -> None: ...
    def on_transcript(self, transcript: Transcript, path: Path) -> None: ...
    def on_file_progress(self, value: float) -> None: ...
    def on_error(self, text: str) -> None: ...
    def on_permission(self, error: PermissionDeniedError) -> None: ...
    def on_hotkey(self) -> None: ...
    def on_hotkey_release(self) -> None: ...
    def on_finished(self, path: Path | None, message: str) -> None: ...
    def on_update(self, info: object | None, error: str | None, manual: bool) -> None: ...  # UpdateInfo, текст ошибки
    def on_models_unloaded(self) -> None: ...  # сборку мусора надо делать в главном потоке: из фонового она трогает объекты Qt
    def on_dictation(self, phase: str) -> None: ...  # "loading" / "listening" / "recognizing" / "" — диктовка закончилась
    def on_dictation_text(self, text: str) -> None: ...  # распознанный текст: окно вставит его у курсора
    def on_wake_word(self) -> None: ...  # wake-word «Вокс» услышан в простое: окно ждёт команду
    def on_wake_command(self, text: str) -> None: ...  # фраза после wake-слова — команда Vox
    def on_wake_expired(self) -> None: ...  # wake-скан остановлен или команда не пришла вовремя
    def on_assistant(self, kind: str, text: str) -> None: ...  # подсказки: ready / question / answer / done / error / status / off
    def on_disk_low(self, free_bytes: int) -> bool:  # M1 шаг 7 (FR-9): True — человек освободил место, пишем дальше
        return False  # диалог показывать некому: видео остановится само (AC-9.2)


@dataclass
class _DictationRun:
    """Одна диктовка от нажатия до вставки текста."""

    released: threading.Event = field(default_factory=threading.Event)
    dictation: Dictation | None = None
    cancelled: bool = False
    finishing: bool = False


@dataclass(frozen=True)
class ClaudeResult:
    ok: bool
    message: str
    clipboard: str | None = None  # что положить в буфер (текст для чата или запрос, если Claude Code не нашёлся)
    url: str = ""  # какой чат открыть в браузере
    target: str = ""  # какой это чат: окну нужно, чтобы вставить разговор, когда чат откроется


def _same_chord(text: str, chord: object) -> bool:
    """«Shift+Ctrl» и «ctrl + shift» — одна комбинация: сравниваем разобранные, а не строки."""
    try:
        return parse_chord(text) == chord
    except ValueError:
        return False


class Controller:
    def __init__(
        self,
        listener: Listener,
        settings: Settings | None = None,
        hotkeys: HotkeyWatcher | None = None,
    ) -> None:
        self.listener = listener
        self.settings = settings or load_settings()
        self.state = AppState.IDLE
        self.engines: Engines | None = None
        self.session: Session | None = None
        self._screen_source_pending: object = _SCREEN_UNSET  # выбор пикера экрана: действовал на одну запись
        self.file_job: FileJob | None = None
        self.transcript: Transcript | None = None
        self.last_file: Path | None = None
        self._stopping: threading.Thread | None = None
        self._assistant_lock = threading.RLock()  # подсказки запускает поток записи, останавливает окно
        self._engines_lock = threading.Lock()
        self._unload_timer: threading.Timer | None = None
        self._update_timer: threading.Timer | None = None
        self.update_info: updates.UpdateInfo | None = None
        self._voice_book: VoiceBook | None = None
        self._closing = False  # идёт выход: новые записи не начинаем
        self._probe_country = ai.probe_country  # подменяются в тестах: настоящие проверки ходят в сеть
        self._reachable = ai.reachable
        self._dictation_run: _DictationRun | None = None
        self._hw_preset_light: str | None = None  # волна 0 шаг 2: лёгкая модель, выбранная пресетом при старте (для подсказки)
        self.recognition_latency_s = -1.0  # волна 0 шаг 3 / LT-1 шаг 0: медиана окна замеров «сказал → текст»; -1 — ещё неизвестно
        self._latency_samples: list[float] = []  # последние честные задержки этой записи (окно медианы)
        self._assistant: assistant.CallAssistant | None = None
        self._voice_tasks: list[str] = []  # этап 1: задачи, надиктованные «Вокс, запиши задачу: …» в этой записи
        self._voice_tasks_lock = threading.Lock()
        self._dictation_lock = threading.Lock()
        self._wake_lock = threading.Lock()  # фоновая прослушка «Вокс» (wakeword.WakeCapture): живёт только в простое
        self._wake: WakeCapture | None = None
        self._wake_starting = False
        self.hotkeys = hotkeys or HotkeyWatcher(
            on_trigger=listener.on_hotkey,
            on_error=listener.on_status,
            on_release=listener.on_hotkey_release,
            on_dictate_start=self.start_dictation,
            on_dictate_stop=self.stop_dictation,
            external_ticks=sys.platform == "darwin",  # Mac: клавиатуру опрашивает главный поток (таймер окна)
        )
        self.apply_hotkey()

    # ---------- жизненный цикл ----------

    def set_screen_source(self, source: object) -> None:
        """Выбор экрана из пикера на следующую запись (M1 шаг 4): QtScreenSource, False — без видео."""
        self._screen_source_pending = source

    def _take_screen_source(self) -> object:
        """Забирает выбор пикера: действует ровно на одну запись, дальше — умолчание сессии."""
        pending, self._screen_source_pending = self._screen_source_pending, _SCREEN_UNSET
        return None if pending is _SCREEN_UNSET else pending

    def _disk_low_dialog(self, free_bytes: object) -> bool:
        """Диалог «мало места» для рекордера экрана (M1 шаг 7, AC-9.1): слушатель решает синхронно.

        Только явное True слушателя значит «место освободили, продолжаем»; всё остальное —
        остановить видео (звук и транскрипт продолжаются в любом случае).
        """
        try:
            return self.listener.on_disk_low(int(free_bytes)) is True  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 — диалог не состоялся: видео остановится само
            log.exception("Диалог о месте на диске не состоялся")
            return False

    def start(self) -> None:
        self.hotkeys.start()
        self._sync_wake_listener()  # простой на старте: если тумблер включён — скан стартует фоном
        self._schedule_update_check(AUTO_CHECK_DELAY_S)
        self._maybe_cleanup_videos()  # M1 шаг 7: автоудаление устаревшего видео — в фоне, не чаще раза в сутки
        threading.Thread(target=self._recover_videos_once, name="video-recovery", daemon=True).start()  # M1 шаг 9
        self._apply_hw_preset_once()  # волна 0 шаг 2: пресет под железо — до предзагрузки, она читает settings.model
        if self.settings.preload_models:  # волна 0 шаг 1: модели в фоне — диктовка не ждёт загрузки
            threading.Thread(target=self._preload_models_once, name="model-preload", daemon=True).start()
        if not self.settings.folders_migrated:  # M1 шаг 3: первый запуск — раскладываем старое по папкам в фоне
            threading.Thread(target=self._migrate_folders_once, name="folders-migration", daemon=True).start()

    def _migrate_folders_once(self) -> None:
        """Один раз: плоские записи переезжают в папки созвонов; маркер — в настройках (AC-7.3).

        Идёт в фоне: поиск читает обе раскладки, поэтому окно не ждёт. Сбой — только журнал:
        миграцию повторим при следующем запуске, а не теряем записи.
        """
        try:
            moved = organize_transcripts(self.settings.transcripts_path)
        except Exception:  # noqa: BLE001 — раскладка не должна ронять запуск приложения
            log.exception("Не разложил старые записи по папкам")
            return
        if moved:
            log.info("Разложил по папкам созвонов %d старых записей", moved)
        self.settings = replace(self.settings, folders_migrated=True)
        save_settings(self.settings)

    def _maybe_cleanup_videos(self) -> None:
        """Автоудаление видео старше срока (M1 шаг 7, FR-8): при запуске и старте записи, не чаще раза в сутки.

        День последней проверки хранится в настройках; сама чистка — отдельный поток: окно не ждёт,
        а сбой — только журнал (видео человек удалит руками, транскрипт чистка не трогает никогда).
        """
        from govorilka.config import sanitize_keep_days

        days = sanitize_keep_days(getattr(self.settings, "record_keep_days", 365))
        if days <= 0:
            return  # «никогда»: чистки нет, и день не отмечаем — срок включат позже
        from datetime import datetime

        today = datetime.now().date().isoformat()
        if getattr(self.settings, "video_cleanup_on", "") == today:
            return
        self.settings = replace(self.settings, video_cleanup_on=today)
        save_settings(self.settings)
        threading.Thread(target=self._cleanup_videos, args=(days,), name="video-cleanup", daemon=True).start()

    def _recover_videos_once(self) -> None:
        """Восстановление видео после краша при запуске (M1 шаг 9, AC-16.2): в фоне, сбой — только журнал.

        Восстановленное не теряем молча: человеку уходит статусная строка рядом с транскриптами.
        """
        try:
            recovered = recover_incomplete_videos(self.settings.transcripts_path)
        except Exception:  # noqa: BLE001 — восстановление не должно ронять запуск приложения
            log.exception("Не восстановил недописанные видео")
            return
        if recovered:
            log.info("Восстановил недописанных видео после сбоя: %d", recovered)
            self.listener.on_status(
                f"Восстановил запись экрана после сбоя: {recovered} видео теперь рядом с транскриптами")

    def _cleanup_videos(self, days: int) -> None:
        try:
            removed = prune_old_videos(self.settings.transcripts_path, days)
        except Exception:  # noqa: BLE001 — чистка не должна ронять запуск приложения
            log.exception("Не почистил устаревшее видео")
            return
        if removed:
            log.info("Удалил устаревшее видео: %d записей (транскрипты остались)", removed)

    # ---------- обновления ----------

    def _schedule_update_check(self, delay_s: float) -> None:
        """Автопроверка: через несколько секунд после запуска и дальше раз в сутки. Из исходников не проверяем."""
        old_timer, self._update_timer = self._update_timer, None
        if old_timer is not None:
            old_timer.cancel()  # иначе цепочки проверок копились бы: каждая новая оставляла бы старую жить
        if self._closing or not self.settings.check_updates or not version.is_release():
            return
        timer = threading.Timer(delay_s, self._auto_check)
        timer.daemon = True
        self._update_timer = timer
        timer.start()

    def _auto_check(self) -> None:
        if self.settings.check_updates:  # могли выключить после запуска
            self.check_for_update(manual=False)
        self._schedule_update_check(AUTO_CHECK_EVERY_S)

    def check_for_update(self, manual: bool = True) -> None:
        """Спрашивает у GitHub про новую версию в фоне. Результат приходит в listener.on_update. Автопроверка молчит о
        сбоях и о версиях, от которых человек отказался; ручная отвечает всегда."""

        def work() -> None:
            info, error = None, None
            try:
                info = updates.check()
            except updates.UpdateError as exc:
                error = str(exc)
                log.info("Проверка обновлений не удалась: %s", exc)
            except Exception:  # noqa: BLE001 — проверка обновлений не должна ничего ронять
                log.exception("Сбой проверки обновлений")
                error = "Не получилось проверить обновления"
            log.info("Проверка обновлений (%s): у вас %s, новее: %s", "вручную" if manual else "сама", version.VERSION,
                     info.version if info else error or "нет")
            if info is not None and not manual and info.version == self.settings.skipped_update:
                info = None
            if self._closing:
                return
            self.update_info = info
            self.listener.on_update(info, error, manual)

        threading.Thread(target=work, name="check-update", daemon=True).start()

    def prefetch_models(self) -> None:
        """Первый запуск: модели (около 880 МБ) качаются сразу в фоне, а не при первом нажатии записи."""
        def work() -> None:
            try:
                models.prefetch(self.settings.model, self.listener.on_status)
            except Exception as exc:  # noqa: BLE001 — не скачалось сейчас: докачаем при первой записи
                log.warning("Не скачал модели заранее: %s", exc)
                self.listener.on_status(f"Не скачал модели заранее ({exc}). Докачаю при первой записи")

        if models.missing(self.settings.model):
            threading.Thread(target=work, name="prefetch-models", daemon=True).start()

    def check_signing_change(self) -> bool:
        """Mac: подпись программы сменилась (раньше была временная, теперь постоянный сертификат, или наоборот).
        macOS в списке разрешений при этом показывает включённый переключатель от прежней копии, а новой копии доступа
        нет: микрофон «выдан», но не работает. Один раз сбрасываем разрешения, система спросит заново. True — сбросили."""
        if sys.platform != "darwin" or not FROZEN:
            return False
        current = permissions.signing_identity()
        if not current or current == self.settings.signing_id:
            return False
        previously_used = self.settings.tour_done  # новая установка сбрасывать нечего: разрешений ещё не было
        self.settings = replace(self.settings, signing_id=current)
        save_settings(self.settings)
        if not previously_used:
            return False
        problems = permissions.reset_all()
        log.info("Подпись программы сменилась (%s): разрешения сброшены, ошибки: %s", current, problems or "нет")
        return True

    def init_autostart(self) -> None:
        """При первой установке Говорилка запускается вместе с системой: горячая клавиша должна работать сразу.
        Только один раз и только на новой установке: кто выключил автозапуск, того больше не трогаем."""
        if self.settings.autostart_initialized:
            return
        fresh = not self.settings.tour_done
        self.settings = replace(self.settings, autostart_initialized=True)
        save_settings(self.settings)
        if not fresh or not FROZEN:
            return
        try:
            autostart.set_enabled(True)
            log.info("Автозапуск включён при установке")
        except OSError as exc:
            log.warning("Автозапуск при установке не включился: %s", exc)

    def whats_new_since(self) -> str | None:
        """С какой версии показывать «Что нового»; None — показывать нечего. Запоминает, что показали."""
        current = features.guide_version()
        seen = self.settings.last_seen_version
        if seen == current:
            return None
        self.settings = replace(self.settings, last_seen_version=current)
        save_settings(self.settings)
        if not seen:
            return features.BASELINE if self.settings.tour_done else None  # новому человеку хватит знакомства
        return seen if version.parse(seen) and features.new_since(seen) else None

    def startup_notices(self) -> list[str]:
        """Что стоит сказать при запуске: нет разрешения, конфликт с раскладкой, старая версия рядом."""
        notices = []
        from govorilka.config import RECOVERED

        if RECOVERED:
            notices.append(f"Файл настроек был испорчен, поэтому настройки сброшены. Прежний файл сохранён как "
                           f"{RECOVERED[-1].name} в папке данных Говорилки")
        if self.settings.hotkey_enabled and input_monitoring_status() is False:
            request_input_monitoring()
            notices.append(
                "Горячая клавиша не будет работать, пока Говорилка не включена в «Системные настройки → "
                "Конфиденциальность и безопасность → Мониторинг ввода». После включения перезапустите приложение."
            )
        try:
            chord = parse_chord(self.settings.hotkey)
            if self.settings.hotkey_enabled and conflicts_with_language_switch(chord, windows_language_switch()):
                notices.append(
                    f"{format_chord(chord)} у вас ещё и переключает язык ввода: при записи сменится раскладка. "
                    "Задайте другую комбинацию в настройках, например с буквой."
                )
        except ValueError:
            notices.append(f"Комбинация «{self.settings.hotkey}» в настройках не распознана, горячая клавиша выключена.")
        try:
            autostart.refresh()  # обновили или перенесли программу — автозапуск должен указывать на новое место
        except OSError:
            log.exception("Не получилось поправить автозапуск")
            notices.append("Не получилось обновить автозапуск после обновления программы. Включите его заново в настройках.")
        if single_instance.legacy_instance_suspected():
            notices.append(
                "Похоже, ещё работает старая версия Говорилки. Закройте её, иначе горячая клавиша сработает в обеих."
            )
        if self._hw_preset_light:  # волна 0 шаг 2: пресет выбрал лёгкую модель при этом старте — честно сказать
            notices.append(
                f"Компьютер слабоват для полной модели распознавания: Говорилка выбрала лёгкую версию ({self._hw_preset_light}) — "
                "она занимает вчетверо меньше места и заметно меньше памяти, точность чуть ниже. "
                "Полную модель можно вернуть в настройках, раздел «Модель распознавания»."
            )
        return notices

    def shutdown(self) -> None:
        """Выход: дописать запись и расшифровку, остановить опрос клавиш."""
        self._closing = True
        self._sync_wake_listener()  # _closing=True — скан глушится первым делом
        self._stop_assistant()
        summary.stop_all()  # итоги и подсказки на локальной модели: процесс с гигабайтами памяти не переживёт выход
        if self._update_timer is not None:
            self._update_timer.cancel()
        self.hotkeys.stop()
        if self.state == AppState.RECORDING or self.state == AppState.PAUSED:
            log.info("Выход во время записи: голоса не уточняются, в файле подписи как были по ходу записи")
        try:
            if self.session:
                self.session.stop()
            if self._stopping:
                self._stopping.join()  # иначе процесс завершится, не дописав хвост созвона
            if self.file_job:
                self.file_job.cancel()
                self.file_job.wait()  # сохранит то, что успел расшифровать
        except Exception:
            log.exception("Ошибка при сохранении перед выходом")

    def _set_state(self, state: AppState) -> None:
        self.state = state
        self.listener.on_state(state)
        self._sync_wake_listener()  # wake-скан живёт только в IDLE: старт/стоп записи его глушат/возвращают

    # ---------- модели ----------

    def _ensure_engines(self) -> Engines:
        """Вызывается из фонового потока: при первом запуске модели скачиваются."""
        self._cancel_unload()
        with self._engines_lock:  # запись, диктовка и файл одновременно: модели грузятся один раз, а не трижды
            self.engines = load_engines(self.settings.model, self.listener.on_status, self.engines)
            return self.engines

    def _apply_hw_preset_once(self) -> None:
        """Волна 0 шаг 2 (OQ-P4): первый запуск — пресет под железо, один раз за жизнь
        приложения (флаг `hw_preset_done` в настройках). Слабый компьютер получает
        лёгкую int8-модель вместо полной; своё уже не трогаем (hwpreset решает).
        Решение фиксируем даже на сильном железе: другой компьютер — другой старт,
        а внутри одной установки выбор модели у человека, не у пресета."""
        if self.settings.hw_preset_done:
            return
        cores, ram_gb = hwpreset.probe_hardware()
        light = hwpreset.light_model_for(cores, ram_gb, self.settings.model)
        self.settings = replace(self.settings, hw_preset_done=True, model=light or self.settings.model)
        self._hw_preset_light = light
        save_settings(self.settings)

    def _preload_models_once(self) -> None:
        """Волна 0 шаг 1 (OQ-P4): выбранная модель — в память сразу при старте приложения,
        чтобы диктовка по хоткею не показывала «Загружаю модель…». Ничего не качаем:
        если хоть одной модели нет на диске, пропускаем — её скачает первая запись
        или диктовка, штатно и с прогрессом на экране, а не молча в фоне при старте.
        Сбой загрузки — только журнал: старт не страдает, модели подгрузятся позже."""
        try:
            downloaded = (
                models.is_downloaded("asr", self.settings.model)
                and models.is_downloaded("vad", models.VAD_NAME)
                and models.is_downloaded("se", models.SPEAKER_REPO)
            )
            if downloaded:
                self._ensure_engines()
        except Exception:  # noqa: BLE001 — предзагрузка не должна ронять старт приложения
            log.exception("Предзагрузка моделей при старте не удалась")
            return
        if self.state == AppState.IDLE and self.session is None and self._dictation_run is None:
            self._schedule_unload()  # как после сессии: простой выгрузит модели по сроку

    # ---------- память: модели выгружаются, когда запись не идёт ----------

    def _schedule_unload(self) -> None:
        """Модели занимают около гигабайта. Если запись не идёт, через unload_after_min минут они выгружаются:
        в трее остаётся ~200 МБ, а следующая запись начнётся на пару секунд позже."""
        self._cancel_unload()
        minutes = self.settings.unload_after_min
        if minutes <= 0 or self._closing or self.engines is None:
            return
        timer = threading.Timer(minutes * 60, self.unload_models)
        timer.daemon = True
        self._unload_timer = timer
        timer.start()

    def _cancel_unload(self) -> None:
        timer, self._unload_timer = self._unload_timer, None
        if timer is not None:
            timer.cancel()

    def unload_models(self) -> bool:
        """Выгружает модели, если ими никто не пользуется. True — выгрузили."""
        if not self._engines_lock.acquire(blocking=False):  # их как раз загружают для записи или диктовки
            return False
        try:
            if self.engines is None or self.state != AppState.IDLE or self.busy or self.session is not None:
                return False
            if self._dictation_run is not None:
                return False
            self.engines = None
            words.unload()  # словарь русского языка (~30 МБ) отдыхает вместе с моделями
            tts.unload()  # и голос тоже
        finally:
            self._engines_lock.release()
        self._unload_timer = None
        self.listener.on_models_unloaded()  # веса освобождаются сами, когда на них не остаётся ссылок (проверено замером)
        log.info("Модели выгружены из памяти: запись не идёт")
        return True

    # ---------- живая запись ----------

    @property
    def busy(self) -> bool:
        stopping = self._stopping is not None and self._stopping.is_alive()
        return self.state in (AppState.STARTING, AppState.STOPPING, AppState.FILE) or stopping

    def toggle_recording(self, title: str = "") -> bool:
        if self.state in (AppState.RECORDING, AppState.PAUSED):
            self.stop_recording()
            return True
        return self.start_recording(title)

    def start_recording(self, title: str = "") -> bool:
        if self.state != AppState.IDLE or self.busy:
            # отказ должен быть виден: горячая клавиша и меню в этот момент молчали бы зря
            reason = {
                AppState.FILE: "Идёт расшифровка файла: дождитесь её конца — запись начнётся после",
                AppState.STARTING: "Запись уже запускается: подождите секунду",
                AppState.STOPPING: "Запись ещё останавливается: подождите мгновение",
            }.get(self.state, "Сейчас занято: дождитесь конца текущей работы")
            self.listener.on_status(reason)
            return False
        self.recognition_latency_s = -1.0  # волна 0 шаг 3: задержка прошлой записи к новой не относится
        self._latency_samples.clear()  # LT-1 шаг 0: окно медианы новой записи начинаем с нуля
        self.listener.on_recognition_latency(-1.0)
        self._set_state(AppState.STARTING)
        self._maybe_cleanup_videos()  # M1 шаг 7: на старте записи тоже проверяем срок видео (фоном)
        threading.Thread(target=self._start_worker, args=(title,), name="start-recording", daemon=True).start()
        return True

    def _start_worker(self, title: str) -> None:
        try:
            no_room = _disk_room_error(self.settings.transcripts_path)
            if no_room:
                self._set_state(AppState.IDLE)
                self.listener.on_error(no_room)
                return
            engines = self._ensure_engines()
            if self._closing:  # пока грузились модели, программу закрыли: устройства уже не открываем
                self._set_state(AppState.IDLE)
                return
            # LT-2: облачный движок перевода сессия получит лениво через фабрику при первом переводе;
            # локальный — штатный путь самой сессии (None)
            translator_factory = self._cloud_translator if self.settings.translate_engine == "cloud" else None
            session = Session(
                self.settings,
                engines,
                title,
                on_text=self._on_session_text,
                on_translation=self._on_session_translation,
                translator_factory=translator_factory,
                on_level=self.listener.on_level,
                on_notice=self.listener.on_status,
                screen_source=self._take_screen_source(),
                disk_low_dialog=self._disk_low_dialog,
                on_voice_command=self._session_voice_command,
            )
            session.start()
        except PermissionDeniedError as exc:
            self._set_state(AppState.IDLE)
            self.listener.on_permission(exc)
            return
        except (AudioError, RecognizerError) as exc:
            self._set_state(AppState.IDLE)
            self.listener.on_error(str(exc))
            return
        except Exception:
            log.exception("Не удалось начать запись")
            self._set_state(AppState.IDLE)
            self.listener.on_error("Не удалось начать запись: подробности в журнале govorilka.log. "
                                   "Проверьте микрофон и папку с транскриптами")
            return
        self.session = session
        self.transcript = session.transcript
        with self._voice_tasks_lock:  # этап 1: голосовые задачи — на эту запись, прошлые не тянутся
            self._voice_tasks = []
        self.last_file = session.path
        self.listener.on_transcript(session.transcript, session.path)
        self._set_state(AppState.RECORDING)
        self.listener.on_status(f"Идёт запись. Автосохранение: {session.path}")
        with self._assistant_lock:
            # запись могли остановить, пока она запускалась: тогда подсказки не нужны
            if self.settings.assistant_enabled and self.session is session and self._assistant is None:
                self._start_assistant()

    def stop_recording(self) -> None:
        session = self.session
        if session is None or self.state not in (AppState.RECORDING, AppState.PAUSED):
            return
        with self._assistant_lock:  # подсказки, которые как раз запускаются, не переживут остановку записи
            self.session = None
            self._stop_assistant()
        self._set_state(AppState.STOPPING)
        self.listener.on_status("Останавливаю, дописываю последние фразы…")

        def finish() -> None:
            saved: Path | None = None
            failure: str | None = None
            try:
                saved = session.stop()
                self._after_recording(session)
            except Exception:  # что бы ни случилось, приложение не должно остаться в «Сохраняю…» с мёртвыми кнопками
                log.exception("Ошибка при остановке записи")
                failure = "Запись остановилась с ошибкой, подробности в журнале govorilka.log. Проверьте папку с транскриптами."
            finally:
                self._set_state(AppState.IDLE)
            if failure:
                self.listener.on_error(failure)
            elif saved is None:  # диск полон или файл занят: человек должен знать, что хвост разговора не записан
                where = getattr(session, "path", None)
                self.listener.on_error(f"Запись остановлена, но файл {where.name if where else 'разговора'} не сохранился. Освободите место "
                                       "на диске или смените папку в настройках, затем сохраните разговор через «Сохранить как»")
            else:
                self.listener.on_finished(saved, f"Запись остановлена. Сохранено: {saved}")
            self._schedule_unload()  # после уведомлений: интерфейс узнаёт о конце записи без задержки

        self._stopping = threading.Thread(target=finish, name="stop-recording", daemon=True)
        self._stopping.start()

    # ---------- подсказки в звонке ----------

    def _on_session_translation(self, utterance: Utterance) -> None:
        """Фоновый перевод дошёл до реплики (LT-1): окно обновляет ленту вторым заходом."""
        self.listener.on_translation(utterance)

    def _on_session_text(self, event: TextEvent) -> None:
        self.listener.on_text(event)
        if event.kind == "final" and event.source in (SOURCE_MIC, SOURCE_SYSTEM):
            # волна 0 шаг 3: это и есть момент «сказал → текст» — для незаконченных фраз
            # и служебных строк задержка нечестна, мусорные метки прежнее значение не стирают
            session = self.session
            delay = recognition_delay_s(session.elapsed() if session is not None else None, event.end)
            if delay >= 0.0:
                # LT-1 шаг 0: подпись — медиана окна, а не последнее значение: один выброс
                # (длинная фраза, пауза) не должен изображать лаг всего распознавания.
                # Тот же замер пишем в журнал — медиану для проверки критерия видно и там.
                self._latency_samples.append(delay)
                del self._latency_samples[:-RECOGNITION_LATENCY_WINDOW]
                median = statistics.median(self._latency_samples)
                log.info("Задержка распознавания: последняя %.2f с, медиана %.2f с (замеров в окне: %d)",
                         delay, median, len(self._latency_samples))
                if median != self.recognition_latency_s:
                    self.recognition_latency_s = median
                    self.listener.on_recognition_latency(median)
        helper = self._assistant
        if helper is None:
            return
        if event.kind == "final":
            helper.feed(event.speaker, event.text, from_other=event.source == SOURCE_SYSTEM)
        elif event.kind == "discard" and event.text:
            helper.retract(event.speaker, event.text)  # эхо, убранное задним числом из транскрипта

    def _start_assistant(self) -> None:
        settings = self.settings
        server_box: list[summary.LlamaServer] = []

        def connect(cancelled: Callable[[], bool]) -> assistant.ChatEndpoint:
            if settings.assistant_source == "api":
                return self.assistant_endpoint()
            model = self.summary_model()
            verdict, note = summary.fit(model, summary.total_ram_gb() - 1.5)  # вместе с моделью распознавания
            if verdict == "no":
                raise assistant.AssistantError(note + ". Выберите модель полегче в настройках или подключите API")
            def status(text: str) -> None:
                if not cancelled():  # выключенные подсказки не перебивают сообщения новых
                    self.listener.on_assistant("status", text)

            # подсказки выключили или перезапустили — загрузка прерывается, а не идёт параллельно с новой
            engine = summary.ensure_engine(status, cancelled)
            weights = summary.ensure_model(model, status, cancelled)
            status(f"Загружаю {model.title}…")
            server = summary.start_server(engine, weights, cancelled)
            server_box.append(server)
            return assistant.ChatEndpoint(server.url + "/v1", server.api_key)

        def stop_server() -> None:
            for server in server_box:
                server.stop()

        helper = assistant.CallAssistant(connect, settings.assistant_profile, self._assistant_event,
                                         auto=settings.assistant_auto, stop_server=stop_server)
        self._assistant = helper
        helper.start()

    def _assistant_event(self, kind: str, text: str) -> None:
        """События подсказок: показываем в интерфейсе и, если включено, читаем ответ вслух."""
        self.listener.on_assistant(kind, text)
        if kind == "done" and text and self.settings.assistant_voice:
            tts.speak_async(text, self.settings.assistant_voice_id or "dmitri", on_error=self.listener.on_error)

    def _stop_assistant(self) -> None:
        helper, self._assistant = self._assistant, None
        if helper is not None:
            helper.stop()
            self.listener.on_assistant("off", "")

    def assistant_endpoint(self) -> assistant.ChatEndpoint:
        """Адрес, модель и ключ провайдера из настроек. AssistantError — чего-то не хватает."""
        s = self.settings
        preset = assistant.PRESETS_BY_KEY.get(s.assistant_api_preset, assistant.API_PRESETS[0])
        url = (s.assistant_api_url if preset.key == "custom" else preset.base_url).strip()
        model = s.assistant_api_model.strip() or preset.model
        key = secrets_store.get_secret(assistant.SECRET_NAME)
        if not url:
            raise assistant.AssistantError("Укажите адрес API в настройках, раздел «Подсказки в звонке»")
        if not key:
            raise assistant.AssistantError("Введите ключ API в настройках, раздел «Подсказки в звонке»")
        return assistant.ChatEndpoint(url, model, key)

    def _cloud_translator(self) -> CloudTranslator:
        """Облачный движок живого перевода (LT-2): провайдер и ключ — те же, что у подсказок.

        Нет ключа/адреса — TranslateError с человеческим текстом: сессия покажет одно уведомление
        и запись пойдёт без перевода (AC-T1.2), в сеть фабрика сама не ходит.
        """
        try:
            endpoint = self.assistant_endpoint()
        except assistant.AssistantError as exc:
            raise TranslateError(str(exc)) from exc
        direction = self.settings.translate_direction if self.settings.translate_direction in ("ru-en", "en-ru") else "ru-en"
        return CloudTranslator(endpoint, direction)

    def assistant_answer_last(self) -> bool:
        helper = self._assistant
        return helper is not None and helper.answer_last()

    def _after_recording(self, session: Session) -> None:
        self._learn_spellings(session.transcript)
        self._refine(session.transcript, session.diarizers(), {"system": SPEAKER_OTHERS}, session.saver.save)

    def _learn_spellings(self, transcript) -> None:  # noqa: ANN001 — transcript: Transcript (импорт циклический)
        """После созвона словарь досматривает разговор и запоминает новые написания слов."""
        try:
            glossary.learn(item.text for item in transcript.snapshot()[0])
        except Exception:  # noqa: BLE001 — словарь не должен ломать сохранение разговора
            log.exception("Не запомнил новые написания из разговора")

    def toggle_pause(self) -> None:
        if self.session is None:
            return
        if self.state == AppState.RECORDING:
            self.session.pause()
            self._set_state(AppState.PAUSED)
            self.listener.on_status("Пауза. Звук не записывается.")
        elif self.state == AppState.PAUSED:
            self.session.resume()
            self._set_state(AppState.RECORDING)
            self.listener.on_status("Запись продолжается")

    def add_mark(self) -> bool:
        if self.session is None:
            return False
        self.session.add_mark()
        self.listener.on_status("Момент отмечен ★")
        return True

    # ---------- голосовые команды «Вокс» в микрофоне (этап 1) ----------

    @property
    def voice_tasks(self) -> list[str]:
        """Задачи, надиктованные голосом в этой записи (копия: список живёт под замком)."""
        with self._voice_tasks_lock:
            return list(self._voice_tasks)

    def _session_voice_command(self, command: voice_commands.VoiceCommand, event: object) -> None:
        """Обработчик сессии: исполнить команду и показать подтверждение человеку.

        Приходит из потока распознавания: короткая фраза в статус — визуальное подтверждение,
        что «Вокс» услышан (голосом те же слова произносит кнопочный путь Vox).
        """
        self.listener.on_status(self.handle_voice_command(command))

    def handle_voice_command(self, command: voice_commands.VoiceCommand) -> str:
        """Исполнить голосовую команду «Вокс»: отметка, задача голосом, подсказка по 2 минутам.

        Возвращает короткую фразу человеку. Служебная фраза в транскрипт не попадает
        (сессия перехватила её раньше), задача видна служебной строкой и уходит в итоги.
        """
        if not isinstance(command, voice_commands.VoiceCommand):
            return voice_commands.HELP_TEXT
        session = self.session
        if command.action == "mark":
            if session is None:
                return "Отметка ставится во время записи."
            session.add_mark(command.arg or "Отметка")
            return "Отметил ★"
        if command.action == "task":
            task = command.arg.strip()
            if not task:
                return "Не расслышал задачу: скажите «Вокс, запиши задачу: …»."
            with self._voice_tasks_lock:
                self._voice_tasks.append(task)
            if session is not None:
                session.add_note(f"Задача голосом: {task}")
            return "Записал задачу."
        if command.action == "hint":
            return self.ask_hint(command.arg)
        if command.action == "wake":
            return "Слушаю."
        return voice_commands.HELP_TEXT

    def ask_hint(self, question: object = "") -> str:
        """«Вокс, подскажи»: последние две минуты разговора — в движок подсказок, ответ — в его окно.

        Тема из фразы («Вокс, что решили про бюджет?») не выбрасывается: модель получает
        именно её вместе с выдержками. Работает и при выключенных автоподсказках: помощник
        на время записи уже запущен настройкой assistant_enabled, а вопрос задаёт сам пользователь.
        """
        helper = self._assistant
        if helper is None:
            return ("Подсказки выключены: включите их, и «Вокс, подскажи» станет отвечать "
                    "по последним двум минутам разговора.")
        lines = self._recent_lines(120.0)
        topic = question.strip() if isinstance(question, str) else ""
        prompt = (f"Вопрос по последним двум минутам разговора: {topic}. Отвечай коротко и только по выдержкам."
                  if topic else "Что решили, о чём договорились в последние две минуты? Ответь коротко.")
        helper.ask_context(prompt, lines)
        return "Подсказка — в окне подсказок."

    def _recent_lines(self, window_s: float) -> list[str]:
        """Реплики последних window_s секунд записи («Кто: текст»): контекст голосовой подсказки."""
        transcript = self.transcript
        if transcript is None:
            return []
        utterances = transcript.utterances
        if not utterances:
            return []
        now = max(u.end if u.end >= 0 else u.start for u in utterances)
        return [f"{u.speaker}: {u.text}" for u in utterances
                if u.text and u.source not in (SOURCE_MARK, SOURCE_NOTE) and (u.end if u.end >= 0 else u.start) >= now - window_s]

    def with_voice_tasks(self, summary_text: str) -> str:
        """Итоги + голосовые задачи разделом «Задачи»: в итоговый Markdown и в чек-лист.

        Без голосовых задач текст как есть; уже вплетённые (пометка «создано голосом»)
        второй раз не добавляются.
        """
        if not isinstance(summary_text, str):
            return summary_text
        tasks = self.voice_tasks
        if not tasks or "создано голосом" in summary_text:
            return summary_text
        section = "## Задачи\n\n" + "\n".join(f"- [ ] {task} (создано голосом)" for task in tasks)
        return summary_text.rstrip() + "\n\n" + section + "\n"

    def edit_mark(self, utterance: object, text: str | None) -> tuple[bool, bool]:
        """Подписать отметку своими словами («обсуждали баг по оплате») или убрать её (text=None).

        Возвращает (изменено, записано в файл): окно не должно говорить «в файле тоже»,
        когда запись не удалась.
        """
        if not self.transcript:
            return False, False
        if self.state in (AppState.STOPPING, AppState.FILE, AppState.STARTING):
            self.listener.on_error("Идёт обработка записи. Измените отметку через секунду.")
            return False, False
        changed = self.transcript.edit_note(utterance, text)  # type: ignore[arg-type]
        if not changed:
            # отметку уже убрали или уточнение заменило реплики: молча не применять (как в edit_utterance)
            self.listener.on_error("Отметку изменить не удалось: она уже изменилась или была убрана. Список обновится — попробуйте ещё раз")
            return False, False
        saved = changed and self.save_now()
        if changed and not saved:
            self.listener.on_error("Отметка изменилась в ленте, но файл сохранить не получилось: проверьте место на диске.")
        return changed, bool(saved)

    def edit_utterance(self, utterance: object, text: str) -> tuple[bool, bool]:
        """Поправить реплику вручную: текст — в ленту и в файл. Возвращает (изменено, записано в файл)."""
        if not self.transcript:
            return False, False
        if self.state in (AppState.STOPPING, AppState.FILE, AppState.STARTING):
            self.listener.on_error("Идёт обработка записи. Поправьте реплику через секунду.")
            return False, False
        changed = self.transcript.edit_utterance(utterance, text)  # type: ignore[arg-type]
        if not changed:
            # реплику уже заменили (уточнение распознавания): молча не применять — человек должен знать
            self.listener.on_error("Эта реплика уже изменилась. Список обновится — попробуйте ещё раз")
            return False, False
        saved = changed and self.save_now()
        if changed and not saved:
            self.listener.on_error("Реплика изменилась в ленте, но файл сохранить не получилось: проверьте место на диске.")
        return changed, bool(saved)

    def elapsed(self) -> float:
        return self.session.elapsed() if self.session else 0.0

    # ---------- расшифровка файла ----------

    def open_file(self, path: Path) -> bool:
        if self.state != AppState.IDLE or self.busy:
            return False
        self._set_state(AppState.FILE)
        threading.Thread(target=self._file_worker, args=(path,), name="open-file", daemon=True).start()
        return True

    def _file_worker(self, path: Path) -> None:
        no_room = _disk_room_error(self.settings.transcripts_path)
        if no_room:
            self._set_state(AppState.IDLE)
            self.listener.on_error(no_room)
            return
        try:
            job = FileJob(
                path,
                self.settings,
                self._ensure_engines(),
                on_text=self.listener.on_text,
                on_progress=self.listener.on_file_progress,
                on_done=self._file_done,
            )
        except Exception as exc:
            log.exception("Не удалось начать расшифровку")
            self._set_state(AppState.IDLE)
            self.listener.on_error(str(exc) if isinstance(exc, RecognizerError)
                                   else "Не удалось начать расшифровку: файл недоступен или повреждён, подробности в журнале govorilka.log")
            return
        self.file_job = job
        self.transcript = job.transcript
        self.last_file = job.path
        self.listener.on_transcript(job.transcript, job.path)
        self.listener.on_status(f"Расшифровываю {path.name}…")
        job.start()

    def _file_done(self, saved: Path | None, error: str | None) -> None:
        job = self.file_job
        if job is not None and saved is not None:
            try:
                self._after_file(job)
            except Exception:
                log.exception("Ошибка после расшифровки файла")
        self.file_job = None
        self._set_state(AppState.IDLE)
        if saved is None and error is None:  # файл прочитан, но в нём не нашлось речи
            self.last_file = None
            self.listener.on_error("В файле не нашлось речи: проверьте, что в нём есть звук")
        elif saved is None and error != CANCELLED:
            self.listener.on_error(error or "Не получилось расшифровать файл")
        elif saved is None:
            self.listener.on_finished(None, "Расшифровка отменена")
        else:
            note = "Готово" if error is None else f"{error} (сохранено то, что успели расшифровать)"
            self.listener.on_finished(saved, f"{note}. Сохранено: {saved}")
        self._schedule_unload()

    def _after_file(self, job: FileJob) -> None:
        self._learn_spellings(job.transcript)
        if job.diarizer is not None and job.diarizer.history:
            self._refine(job.transcript, {"file": job.diarizer}, {"file": SPEAKER_FILE}, job.saver.save)

    # ---------- голоса: уточнение, имена, память ----------

    def _book(self) -> VoiceBook:
        """Одна память голосов на приложение: файл не перечитывается при каждом обращении."""
        if self._voice_book is None:
            book = VoiceBook(DATA_DIR / "voices.json")
            if book.load_error:  # не молчим: человек мог потерять запомненные голоса
                self.listener.on_error(
                    f"Память голосов повреждена, начал с чистой. Старая копия сохранена: {book.load_error}"
                )
            self._voice_book = book
        return self._voice_book

    def _voicebook(self) -> VoiceBook | None:
        return self._book() if self.settings.remember_voices else None

    def _refine(self, transcript: Transcript, diarizers: dict, bases: dict, save) -> None:  # noqa: ANN001
        """После созвона голоса кластеризуются заново по всем фразам сразу; сбой не должен испортить запись."""
        if not diarizers:
            return
        before = transcript.full_state()
        try:
            result = refine_transcript(transcript, diarizers, bases, self._voicebook())
            save()
        except Exception:
            # откатываем целиком: иначе в памяти были бы новые подписи, а в файле старые
            transcript.restore(before)
            log.exception("Не удалось уточнить голоса")
            self.listener.on_error("Не получилось уточнить голоса, оставил подписи как были по ходу записи")
            return
        book = self._voicebook()
        if book is not None:
            try:
                if remember_names(transcript, book):
                    self.listener.on_status("Голоса знакомых сохранены в памяти")
            except Exception:  # память голосов — приятное дополнение: её сбой не должен портить уже уточнённый транскрипт
                log.exception("Не сохранил память голосов")
                self.listener.on_error("Не получилось сохранить голоса в память")
        if result.changed or result.recognized or result.heard:
            self.listener.on_transcript(transcript, self.last_file or Path())  # лента перерисуется с новыми подписями
            note = f"Голоса уточнены: {result.speakers} собеседн."
            if result.recognized:
                note += f", узнал по голосу: {', '.join(result.recognized)}"
            if result.heard:
                note += f", по разговору: {', '.join(result.heard)}"
            self.listener.on_status(note)

    def rename_speaker(self, voice_id: str, name: str) -> tuple[int, bool]:
        """Подписывает говорящего именем во всём транскрипте.

        Возвращает (сколько реплик изменено, записано ли в файл).
        """
        if not self.transcript:
            return 0, False
        if self.state in (AppState.STOPPING, AppState.FILE, AppState.STARTING):
            # голоса как раз уточняются: имя встало бы между чтением и записью результата и пропало бы
            self.listener.on_error("Голоса ещё уточняются. Подпишите человека через секунду.")
            return 0, False
        if not any((u.voice_id or u.speaker) == voice_id for u in self.transcript.utterances):
            # ярлык уже убрало уточнение голосов: имя некуда ставить — человек должен знать, а не гадать
            self.listener.on_error("Этого говорящего уже нет в разговоре: список свежих голосов обновится")
            return 0, True
        changed = self.transcript.rename_voice(voice_id, name)
        saved = False
        if changed:
            saved = self.save_now()
            if not saved:
                self.listener.on_error("Имя встало в ленту, но файл сохранить не получилось: проверьте место на диске.")
            if self.session is None and self.file_job is None:  # созвон окончен: сразу запоминаем голос
                book = self._voicebook()
                if book is not None:
                    try:
                        remember_names(self.transcript, book)
                    except Exception:
                        log.exception("Не сохранил память голосов")
                        self.listener.on_error("Имя подписано, но голос в память сохранить не получилось")
        return changed, saved

    def known_voices(self) -> list[str]:
        return self._book().names

    def forget_voices(self) -> int:
        return self._book().forget()

    def cancel_file(self) -> None:
        if self.file_job:
            self.file_job.cancel()
            self.listener.on_status("Отменяю расшифровку…")

    # ---------- транскрипт ----------

    def save_now(self) -> bool:
        """Сохраняет текущий транскрипт. False — не получилось (диск полон, файл занят)."""
        if self.session:
            return self.session.save() is not None
        if self.file_job:
            return self.file_job.saver.save() is not None
        if self.transcript is not None and self.last_file is not None:
            # созвон уже закончен (например, человека подписали после записи): пишем файл сами
            try:
                write_atomic(self.last_file, self.transcript.to_markdown())
            except OSError:
                log.exception("Не сохранил транскрипт %s", self.last_file)
                return False
        return True

    def save_as(self, target: Path, obsidian: bool = False) -> str:
        if not self.transcript or not self.transcript.utterances:
            raise ValueError("Пока нечего сохранять")
        try:
            target = Path(target)  # путь строкой от окна — нормальный; мусором — русская ошибка ниже
        except (TypeError, ValueError) as exc:
            raise ValueError("Не указан файл для сохранения") from exc
        if target.suffix.lower() not in (".txt", ".srt", ".vtt"):  # этап 1: голосовые задачи — в итоговый Markdown
            self.transcript.summary = self.with_voice_tasks(self.transcript.summary)
        if target.suffix.lower() == ".srt":  # этап 3: субтитры из тех же реплик с таймкодами
            write_atomic(target, exporters.to_srt(self.transcript.utterances))
            return f"Сохранено: {target}"
        if target.suffix.lower() == ".vtt":
            write_atomic(target, exporters.to_vtt(self.transcript.utterances))
            return f"Сохранено: {target}"
        if target.suffix.lower() == ".docx":  # Word: zip с XML внутри, обычной записью текста тут не обойтись
            docx_export.write(target, self.transcript.to_markdown())
            return f"Сохранено: {target}"
        if target.suffix.lower() == ".zip":  # пакет созвона: транскрипт + Word + видео по sidecar (волна 3, Q5)
            export.write_package(target, self.transcript, self._package_video())
            return f"Сохранено: {target}"
        if target.suffix.lower() == ".txt":
            text = self.transcript.to_plain_text()
        elif obsidian:  # волна 3 (Q6): Markdown для Obsidian/Notion — frontmatter и [[wikilinks]]
            text = export.obsidian_markdown(self.transcript)
        else:
            text = self.transcript.to_markdown()
        write_atomic(target, text)
        return f"Сохранено: {target}"

    def _package_video(self) -> Path | None:
        """Видео текущего созвона для пакета: по sidecar рядом с файлом транскрипта, как в окне видео."""
        if not self.last_file:
            return None
        try:
            info = screenrec.read_sidecar(self.last_file)
        except Exception:  # noqa: BLE001 — sidecar мусором: пакет просто без видео
            return None
        return info.path if info is not None and info.path.is_file() else None

    def markdown_for_export(self) -> str:
        """Markdown для PDF: рендерит Qt-слой (QPdfWriter). Пустой разговор — та же ошибка, что у save_as."""
        if not self.transcript or not self.transcript.utterances:
            raise ValueError("Пока нечего сохранять")
        return self.transcript.to_markdown()

    def plain_text(self) -> str:
        return self.transcript.to_plain_text() if self.transcript else ""

    # ---------- итоги на локальной модели ----------

    def summary_model(self) -> summary.LlmModel:
        """Модель итогов: своя GGUF по пути из настроек, иначе выбранная или по умолчанию под память."""
        custom = summary.custom_model(getattr(self.settings, "summary_model_path", ""))
        if custom is not None:  # своя модель (например, дообученная) важнее каталога — человек так сказал явно
            return custom
        return summary.CATALOG_BY_KEY.get(self.settings.summary_model) or summary.CATALOG_BY_KEY[summary.default_llm()]

    def make_summary(self, on_status: Callable[[str], None], cancelled: Callable[[], bool] = lambda: False) -> str:
        """Итоги текущего разговора (вызывается из фонового потока). SummaryError — с понятным текстом."""
        transcript = self.transcript
        if transcript is None or not transcript.utterances:
            raise summary.SummaryError("Пока не о чем подводить итоги: запишите созвон или расшифруйте файл")
        if self.state != AppState.IDLE or self.busy:
            raise summary.SummaryError("Дождитесь конца записи или расшифровки: итогам нужен весь разговор")
        path = self.last_file  # файл этого разговора: пока считаются итоги, может начаться новая запись
        text = transcript.to_plain_text()
        if self.settings.summary_cloud:  # нейросеть по ключу API: на слабом компьютере быстрее и точнее
            result = self._cloud_summary(text, on_status, cancelled)
        else:
            result = self._local_summary(text, on_status, cancelled)
        if cancelled():
            raise summary.SummaryError("Отменено")
        if not result:
            raise summary.SummaryError("Модель вернула пустой ответ. Попробуйте ещё раз или выберите другую модель")
        transcript.summary = self.with_voice_tasks(result)
        if path is not None:
            try:
                write_atomic(path, transcript.to_markdown())
            except OSError as exc:
                raise summary.SummaryError(f"Итоги готовы, но файл {path.name} не сохранился: {exc.strerror or exc}") from exc
        return result

    def set_summary(self, text: str) -> bool:
        """Правка итогов вручную (например, отметка «сделано» у задачи): переписывает и файл тоже."""
        if not isinstance(text, str):
            return False  # итоги мусором прежние не заменяют, а не пишут число в транскрипт
        transcript = self.transcript
        if transcript is None:
            return False
        previous = transcript.summary
        transcript.summary = text
        path = self.last_file
        if path is None:
            return True
        try:
            write_atomic(path, transcript.to_markdown())
        except OSError:
            transcript.summary = previous  # память не должна расходиться с файлом
            return False
        return True

    def _cloud_summary(self, text: str, on_status: Callable[[str], None], cancelled: Callable[[], bool]) -> str:
        """Итоги нейросетью по ключу API: разговор уходит провайдеру, ответ приходит за секунды."""
        try:
            endpoint = self.assistant_endpoint()
        except assistant.AssistantError as exc:
            raise summary.SummaryError(f"{exc} — или выключите этот способ в настройках, раздел «Итоги»") from exc
        on_status("Спрашиваю нейросеть…")
        try:
            return summary.summarize(assistant.ApiChat(endpoint, cancelled), text, on_status, cancelled,
                                     template=self.settings.summary_template, length=self.settings.summary_length,
                                     glossary=self.settings.project_glossary)
        except assistant.AssistantError as exc:
            if cancelled():
                raise summary.SummaryError("Отменено") from None
            raise summary.SummaryError(str(exc)) from exc

    def _local_summary(self, text: str, on_status: Callable[[str], None], cancelled: Callable[[], bool]) -> str:
        """Итоги моделью на компьютере: разговор никуда не уходит."""
        model = self.summary_model()
        verdict, note = summary.fit(model, summary.total_ram_gb())
        if verdict == "no":
            raise summary.SummaryError(note + ". Выберите модель полегче в настройках, раздел «Итоги»")
        engine = summary.ensure_engine(on_status, cancelled)
        weights = summary.ensure_model(model, on_status, cancelled)
        self.unload_models()  # модели распознавания сейчас не нужны: отдаём их гигабайт модели итогов
        on_status(f"Загружаю {model.title}…")
        server = summary.start_server(engine, weights, cancelled)
        done = threading.Event()

        def stop_on_cancel() -> None:  # «Отменить» обрывает и долгий ответ модели, а не только паузы между частями
            while not done.wait(0.3):
                if cancelled():
                    server.stop()
                    return

        threading.Thread(target=stop_on_cancel, name="summary-cancel", daemon=True).start()
        try:
            return summary.summarize(server, text, on_status, cancelled, template=self.settings.summary_template,
                                     length=self.settings.summary_length, glossary=self.settings.project_glossary)
        except summary.SummaryError:
            if cancelled():
                raise summary.SummaryError("Отменено") from None
            raise
        finally:
            done.set()
            server.stop()

    def open_folder(self) -> None:
        folder = self.settings.transcripts_path
        folder.mkdir(parents=True, exist_ok=True)
        open_path(folder)

    def open_transcript(self) -> bool:
        if self.last_file and self.last_file.exists():
            open_path(self.last_file)
            return True
        return False

    def search_calls(self, query: str, speaker: str = "", days: int = 0, kind: str = "") -> list[search.Match]:
        """Умный поиск по прошлым созвонам в папке сохранённых расшифровок.

        Фильтры: участник, период и смысловой сорт реплики (kind: decision/deadline/money — волна 3, Q4).
        """
        return search.search(self.settings.transcripts_path, query, speaker=speaker, days=days, kind=kind)

    def memory_ask(self, question: str, on_status: Callable[[str], None],
                   cancelled: Callable[[], bool] = lambda: False) -> memory.MemoryAnswer:
        """Вопрос по памяти прошлых созвонов: выдержки архива — в модель, ответ — человеку.

        Этап 4: сначала локальный RAG-индекс (rag_index.RagIndex — SQLite BM25 по всему архиву,
        топ-5 фрагментов, ответ со ссылками [1], [2]); индекс синхронизируется инкрементально
        прямо перед вопросом. Любая проблема индекса — честный откат на прежний ranked-поиск
        (memory.ask), человек разницы не заметит. Способ ответа тот же, что у итогов: облако
        по ключу, если включено, иначе модель на этом компьютере.
        """
        with self._llm_chat(on_status, cancelled) as chat:
            try:
                index = self._rag_index()
                index.sync(self.settings.transcripts_path)
                result = index.ask(question, chat, limit=5)
                return memory.MemoryAnswer(result.answer, result.sources)  # type: ignore[arg-type]
            except Exception:  # noqa: BLE001 — индекс недоступен: прежний путь памяти надёжнее падения
                log.warning("RAG-индекс не ответил, память переходит на обычный поиск", exc_info=True)
                return memory.ask(question, self.settings.transcripts_path, chat)

    def _rag_index(self) -> rag_index.RagIndex:
        """Индекс созвонов на все случаи жизни контроллера (создаётся один раз, лениво)."""
        index = getattr(self, "_rag", None)
        if index is None:
            index = rag_index.RagIndex(rag_index.default_db_path())
            self._rag = index
        return index

    def call_brief(self, title: str, notes: str, when: str, on_status: Callable[[str], None],
                   cancelled: Callable[[], bool] = lambda: False) -> brief.BriefAnswer:
        """Бриф перед созвоном (волна 2, Q4): договорённости и задачи с участниками из архива.

        Модель та же, что у памяти и итогов: облако по ключу или локальная на этом компьютере.
        """
        with self._llm_chat(on_status, cancelled) as chat:
            return brief.compose(title, notes, when, self.settings.transcripts_path,
                                 self.settings.participant_names, chat)

    @contextmanager
    def _llm_chat(self, on_status: Callable[[str], None],
                  cancelled: Callable[[], bool]) -> Iterator[Callable[..., str]]:
        """Чат с моделью на время одного вопроса: облако по ключу или локальный сервер.

        Ошибки облака и локальной модели переводятся в SummaryError с понятным текстом,
        как принято у итогов; отмена человеком — «Отменено».
        """
        if self.settings.summary_cloud:
            try:
                endpoint = self.assistant_endpoint()
            except assistant.AssistantError as exc:
                raise summary.SummaryError(f"{exc} — или выключите облачные итоги в настройках, раздел «Итоги»") from exc
            on_status("Спрашиваю нейросеть…")
            try:
                yield assistant.ApiChat(endpoint, cancelled).chat
            except assistant.AssistantError as exc:
                if cancelled():
                    raise summary.SummaryError("Отменено") from None
                raise summary.SummaryError(str(exc)) from exc
            return
        model = self.summary_model()
        verdict, note = summary.fit(model, summary.total_ram_gb())
        if verdict == "no":
            raise summary.SummaryError(note + ". Выберите модель полегче в настройках, раздел «Итоги»")
        engine = summary.ensure_engine(on_status, cancelled)
        weights = summary.ensure_model(model, on_status, cancelled)
        self.unload_models()  # модели распознавания сейчас не нужны: отдаём их гигабайт модели итогов
        on_status(f"Загружаю {model.title}…")
        server = summary.start_server(engine, weights, cancelled)
        done = threading.Event()

        def stop_on_cancel() -> None:  # «Отменить» обрывает и долгий ответ модели, как в итогах
            while not done.wait(0.3):
                if cancelled():
                    server.stop()
                    return

        threading.Thread(target=stop_on_cancel, name="llm-cancel", daemon=True).start()
        try:
            yield server.chat
        except summary.SummaryError:
            if cancelled():
                raise summary.SummaryError("Отменено") from None
            raise
        finally:
            done.set()
            server.stop()

    def vox_command(self, text: object, on_status: Callable[[str], None],
                    cancelled: Callable[[], bool] = lambda: False) -> str:
        """Голосовая команда Vox (волна 2, Q5): фраза — в действие, человеку — короткий голосовой ответ.

        Разбор фразы — vox.parse; исполнение переиспользует те же методы, что кнопки и горячие клавиши:
        запись, пауза, отметка, итоги и память созвонов. Длинные ответы (итоги, память) показываются
        в окне; голосом их читает бэкенд.
        """
        # этап 1: новые голосовые команды (задача/подсказка) разбирает строгий разбор voice_commands;
        # кнопочная фраза уже без разбудителя, полная — с ним: пробуем оба входа, остальное — vox.parse
        spoken = voice_commands.detect(text) or voice_commands.parse_rest(text)
        if spoken is not None and spoken.action in ("task", "hint"):
            return self.handle_voice_command(spoken)
        if spoken is not None and spoken.action == "mark" and spoken.arg:
            return self.handle_voice_command(spoken)
        cmd = vox.parse(text)
        if cmd.action == "record_start":
            if self.state in (AppState.RECORDING, AppState.PAUSED):
                return "Запись уже идёт."
            return "Записываю." if self.start_recording() else "Сейчас не могу начать запись."
        if cmd.action == "record_stop":
            if self.state not in (AppState.RECORDING, AppState.PAUSED):
                return "Запись не идёт."
            self.stop_recording()
            return "Запись остановлена, сохраняю."
        if cmd.action == "pause":
            if self.state not in (AppState.RECORDING, AppState.PAUSED):
                return "Запись не идёт — пауза не нужна."
            self.toggle_pause()
            return "Пауза." if self.state == AppState.PAUSED else "Запись продолжается."
        if cmd.action == "mark":
            return "Отметил ★." if self.add_mark() else "Отметка ставится во время записи."
        if cmd.action == "summary":
            try:
                self.make_summary(on_status, cancelled)
            except summary.SummaryError as exc:
                return str(exc)
            return "Итоги готовы."
        if cmd.action == "memory":
            try:
                return self.memory_ask(cmd.arg, on_status, cancelled).answer
            except summary.SummaryError as exc:
                return str(exc)
        if cmd.action == "help":
            return vox.HELP
        return vox.UNKNOWN

    def glossary_pairs(self) -> list[tuple[str, str]]:
        """Пары личного словаря для окна настроек: (вариант, написание)."""
        return glossary.personal_pairs()

    def glossary_add(self, variant: str, canonical: str) -> bool:
        return glossary.add_pair(variant, canonical)

    def glossary_remove(self, variant: str) -> bool:
        return glossary.remove_pair(variant)

    def remember_word_fix(self, heard: str, fixed: str) -> bool:
        """Ручная правка слова: со второй такой же пара уходит в личный словарь (волна 3, Q6)."""
        return glossary.remember_fix(heard, fixed)

    def word_fix_pairs(self, old: str, new: str) -> list[tuple[str, str]]:
        """Пары «было → стало» из правки реплики целиком — для того же счётчика правок."""
        return glossary.fix_pairs(old, new)

    def word_fix_suggestion(self, word: str) -> str | None:
        """Прошлая правка этого слова — подсказка в клике по слову раньше словарной."""
        return glossary.fix_suggestion(word)

    def open_call(self, file: str | Path) -> bool:
        """Открывает файл прошлого созвона в программе по умолчанию. Только из папки расшифровок."""
        try:
            path = Path(file).resolve()
            path.relative_to(self.settings.transcripts_path.resolve())
        except (OSError, ValueError):
            return False  # чужой файл открывать не станем
        if path.is_file() and path.suffix.lower() == ".md":
            open_path(path)
            return True
        return False

    def ai_target(self) -> str:
        """Куда сейчас уйдёт разговор (выбор «сама» уже превращён в конкретную нейросеть)."""
        return ai.resolve(self.settings.ai_target)

    def send_to_ai(self) -> ClaudeResult:
        """Отдаёт разговор выбранной нейросети. Claude Code читает файл сам, веб-чатам — текст через буфер обмена."""
        target = self.ai_target()
        if not self.transcript or not self.transcript.utterances:
            return ClaudeResult(False, "Сначала запишите созвон или расшифруйте файл — отправлять пока нечего.")
        text = ai.chat_text(self.settings.claude_prompt, self.transcript.to_markdown())
        paste = "⌘V" if sys.platform == "darwin" else "Ctrl+V"
        info = ai.TARGETS[target]
        if info.probe:  # зарубежный сервис: сначала убеждаемся, что он доступен и не забанит за страну
            country = self._probe_country(info.probe)
            problem = ai.availability_problem(info, country)
            if not problem and info.reach and not self._reachable(info.reach):
                problem = f"{info.name} не открывается из вашей сети"
            if problem:
                return ClaudeResult(
                    False,
                    f"{problem}. Ничего не открыл и не отправил, разговор скопирован. "
                    + ai.availability_hint(country),
                    clipboard=text,
                )
        desktop = self._send_to_desktop_app(target, text, paste)
        if desktop is not None:
            return desktop
        if target == ai.CLAUDE_CODE:
            return self.send_to_claude()
        if not info.url:
            return ClaudeResult(True, f"Разговор и запрос скопированы — вставьте в любую нейросеть ({paste})", clipboard=text)
        # окно чата появится — Говорилка сама вставит текст, в том числе после входа в аккаунт (qt/autopaste.py)
        message = (f"Открываю {info.name}: разговор вставится в поле ввода сам — и после входа в аккаунт тоже. "
                   f"Проверьте и нажмите Enter. Не вставился — нажмите {paste}")
        return ClaudeResult(True, message, clipboard=text, url=info.url, target=target)

    def _use_desktop(self, key: str) -> bool:
        return self.settings.ai_open_in != "browser" and desktop_apps.installed(key)

    def _send_to_desktop_app(self, target: str, text: str, paste: str) -> ClaudeResult | None:
        """Если у человека установлено приложение ChatGPT или Claude, открываем разговор в нём, а не в браузере.
        None — приложения нет (или выбран браузер): дальше сработает обычный путь."""
        try:
            if target == ai.CLAUDE_CODE and self._use_desktop("claude"):
                return self._claude_code_in_desktop()
            if target == "claude" and self._use_desktop("claude"):
                link = "claude://claude.ai/new?q=" + quote(text, safe="")
                if len(link) <= desktop_apps.MAX_LINK:  # короткий разговор — сразу в поле ввода
                    desktop_apps.open_link(link)
                    return ClaudeResult(True, "Открыл приложение Claude: разговор уже в поле ввода — проверьте и нажмите Enter", clipboard=text)
                desktop_apps.open_link("claude://claude.ai/new")
                return ClaudeResult(True, self._autopaste_message("Claude", paste), clipboard=text, target="claude")
            if target == "chatgpt" and self._use_desktop("chatgpt"):
                desktop_apps.launch("chatgpt")
                return ClaudeResult(True, self._autopaste_message("ChatGPT", paste), clipboard=text, target="chatgpt")
        except OSError as exc:
            log.warning("Не открыл приложение нейросети (%s), открываю обычным путём: %s", target, exc)
            desktop_apps.forget()
        return None

    @staticmethod
    def _autopaste_message(name: str, paste: str) -> str:
        return (f"Открываю приложение {name}: разговор вставится в поле ввода сам — и после входа в аккаунт тоже. "
                f"Проверьте и нажмите Enter. Не вставился — нажмите {paste}")

    def _claude_code_in_desktop(self) -> ClaudeResult:
        """Claude Code во вкладке «Code» приложения Claude: вместо окна терминала."""
        if not self.save_now():
            return ClaudeResult(False, "Не получилось сохранить свежий транскрипт, Claude увидел бы старую версию. "
                                       "Освободите место на диске или смените папку в настройках.")
        if not self.last_file or not self.last_file.exists():
            return ClaudeResult(False, "Сначала запишите созвон или расшифруйте файл — отправлять пока нечего.")
        prompt = build_prompt(self.last_file, self.settings.claude_prompt)
        folder = self.settings.claude_path
        folder.mkdir(parents=True, exist_ok=True)
        link = f"claude://code/new?q={quote(prompt, safe='')}&folder={quote(str(folder), safe='')}"
        if len(link) > desktop_apps.MAX_LINK:  # Windows не открывает ссылки длиннее ~2000 знаков
            # запрос (его правит человек в настройках) длиннее ссылки: открываем папку, текст оставляем в буфере
            desktop_apps.open_link(f"claude://code/new?folder={quote(str(folder), safe='')}")
            return ClaudeResult(
                True,
                "Открыл Claude Code: запрос длинный, поэтому он в буфере обмена — вставьте его (Ctrl+V или ⌘V) и нажмите Enter",
                clipboard=prompt,
            )
        desktop_apps.open_link(link)
        return ClaudeResult(
            True,
            "Открыл Claude Code в приложении Claude. Подтвердите папку, если приложение спросит, и нажмите Enter",
            clipboard=prompt,
        )

    def send_to_claude(self) -> ClaudeResult:
        if not self.save_now():
            return ClaudeResult(
                False,
                "Не получилось сохранить свежий транскрипт, Claude увидел бы старую версию. "
                "Освободите место на диске или смените папку в настройках.",
            )
        if not self.last_file or not self.last_file.exists():
            return ClaudeResult(False, "Сначала запишите созвон или расшифруйте файл — отправлять пока нечего.")
        prompt = build_prompt(self.last_file, self.settings.claude_prompt)
        try:
            open_in_claude(self.last_file, self.settings.claude_path, prompt)
        except ClaudeNotFoundError as exc:
            return ClaudeResult(False, str(exc), clipboard=prompt)
        except OSError as exc:
            log.warning("Не запустил Claude Code: %s", exc)
            return ClaudeResult(False, "Не запустил Claude Code: не удалось открыть программу в рабочей папке. "
                                       "Проверьте папку в настройках и что Claude Code установлен")
        return ClaudeResult(True, f"Открыл Claude Code с файлом {self.last_file.name}")

    # ---------- настройки ----------

    def update_settings(self, settings: Settings, autostart_on: bool | None = None) -> list[str]:
        """Сохраняет настройки и применяет сразу. Возвращает ошибки, о которых надо сказать."""
        before = self.settings
        self.settings = settings
        if self.session is not None and self.state in (AppState.RECORDING, AppState.PAUSED):
            assistant_changed = any(getattr(before, f) != getattr(settings, f) for f in (
                "assistant_enabled", "assistant_source", "assistant_api_preset", "assistant_api_url",
                "assistant_api_model", "assistant_profile", "assistant_auto"))
            if assistant_changed:  # включили, выключили или поменяли подсказки посреди звонка — перезапускаем
                with self._assistant_lock:
                    self._stop_assistant()
                    if settings.assistant_enabled and self.session is not None:
                        self._start_assistant()
            if before.noise_suppression != settings.noise_suppression and self.session is not None:
                # волна 1: шумоподавление переключается на лету, запись звука и текста продолжается
                apply_noise = getattr(self.session, "set_noise_suppression", None)
                if callable(apply_noise):
                    try:
                        apply_noise(settings.noise_suppression)
                    except Exception:  # noqa: BLE001 — переключение шумодава не должно ронять запись разговора
                        log.exception("Не применил переключение шумоподавления на лету")
            if before.voice_commands_enabled != settings.voice_commands_enabled and self.session is not None:
                # этап 1: команды «Вокс» включаются/выключаются на лету, запись не прерывается
                apply_voice = getattr(self.session, "set_voice_commands", None)
                if callable(apply_voice):
                    try:
                        apply_voice(settings.voice_commands_enabled)
                    except Exception:  # noqa: BLE001 — переключение команд не должно ронять запись разговора
                        log.exception("Не применил переключение голосовых команд на лету")
            if before.record_screen != settings.record_screen and self.session is not None:
                # M1 шаг 6 (AC-13.2): чип/трей/настройки едины; выключение видео — сразу, включение — со следующей записи
                apply_screen = getattr(self.session, "set_screen_enabled", None)
                if callable(apply_screen):
                    try:
                        apply_screen(settings.record_screen)
                    except Exception:  # noqa: BLE001 — переключение экрана не должно ронять запись разговора
                        log.exception("Не применил переключение записи экрана на лету")
        saved = save_settings(settings)
        self.apply_hotkey()
        if settings.check_updates and not before.check_updates:  # включили проверку: первая — вскоре, не после перезапуска
            self._schedule_update_check(AUTO_CHECK_DELAY_S)
        problems = [] if saved else ["Настройки работают, но не сохранились на диск: после перезапуска вернутся прежние. "
                                     "Проверьте свободное место"]
        if autostart_on is not None:
            try:
                if autostart_on != autostart.is_enabled():
                    autostart.set_enabled(autostart_on)
            except OSError:
                log.exception("Не удалось изменить автозапуск")
                problems.append("Не получилось изменить автозапуск: система не дала записать его. Подробности в журнале govorilka.log")
        return problems

    def change_settings(self, **changes: object) -> None:
        self.update_settings(replace(self.settings, **changes))  # type: ignore[arg-type]

    def apply_hotkey(self) -> None:
        self._apply_dictation_hotkey()
        self._sync_wake_listener()  # тумблер «Вокс» применяется здесь же, при живой смене настроек
        if not self.settings.hotkey_enabled:
            self.hotkeys.set_chord(None)
            return
        try:
            self.hotkeys.set_chord(parse_chord(self.settings.hotkey))
        except ValueError as exc:
            self.hotkeys.set_chord(None)
            self.listener.on_status(f"Горячая клавиша не включена: {exc}")

    def _apply_dictation_hotkey(self) -> None:
        set_dictation = getattr(self.hotkeys, "set_dictation_chord", None)
        if set_dictation is None:  # подменённые в тестах горячие клавиши
            return
        if not self.settings.dictation_enabled:
            set_dictation(None)
            return
        try:
            chord = parse_chord(self.settings.dictation_hotkey)
        except ValueError as exc:
            set_dictation(None)
            self.listener.on_status(f"Диктовка не включена: {exc}")
            return
        if self.settings.hotkey_enabled and _same_chord(self.settings.hotkey, chord):
            set_dictation(None)
            self.listener.on_status("Диктовка не включена: у неё та же комбинация, что у записи. Задайте другую в настройках")
            return
        set_dictation(chord)

    # ---------- wake-word «Вокс» ----------

    def _wake_call(self, method: str, *args: object) -> None:
        """Событие wake-слова окну; слушатели без метода (тестовые подмены) пропускаем молча."""
        handler = getattr(self.listener, method, None)
        if callable(handler):
            handler(*args)

    def _sync_wake_listener(self) -> None:
        """Фоновая прослушка «Вокс» живёт только в простое при включённом тумблере.

        Запись созвона и диктовка микрофон занимают сами — там сканировать нечего и нельзя мешать.
        Вызывается из каждого перехода состояния: `_set_state`, старт/финиш диктовки, применение
        настроек, старт и выход. Останов захвата — в отдельном потоке: GUI-поток не ждёт дозаписи.
        """
        want = (bool(getattr(self.settings, "vox_wake_enabled", False))
                and not getattr(self, "_closing", False)
                and self.state == AppState.IDLE and self.session is None and self._dictation_run is None)
        stale: WakeCapture | None = None
        launch = False
        with self._wake_lock:
            if self._wake is not None and not want:
                stale, self._wake = self._wake, None
            elif want and self._wake is None and not self._wake_starting:
                self._wake_starting = True
                launch = True
        if stale is not None:
            self._wake_call("on_wake_expired")  # карточку «Слушаю» гасим сразу, микрофон закроется потоком ниже
            try:
                threading.Thread(target=stale.stop, name="wake-stop", daemon=True).start()
            except RuntimeError:  # интерпретатор завершается — поток не стартует; синхронизация не падает (аудит D-04)
                log.warning("Wake-прослушка: поток остановки не запустился", exc_info=True)
        if launch:
            try:
                threading.Thread(target=self._start_wake_listener, name="wake-start", daemon=True).start()
            except RuntimeError:  # флаг старта сбрасываем, иначе прослушка больше никогда не поднимется
                log.warning("Wake-прослушка: поток старта не запустился", exc_info=True)
                with self._wake_lock:
                    self._wake_starting = False

    def _start_wake_listener(self) -> None:
        """Модели грузятся в фоне (как у диктовки): первый partial не должен ждать загрузки на GUI-потоке."""
        wake: WakeCapture | None = None
        try:
            engines = self._ensure_engines()
            wake = WakeCapture(
                engines,
                on_wake=lambda: self._wake_call("on_wake_word"),
                on_command=lambda text: self._wake_call("on_wake_command", text),
                on_expire=lambda: self._wake_call("on_wake_expired"),
            )
            wake.start()
        except Exception:  # noqa: BLE001 — моделей ещё нет или нет микрофона: следующий _sync попробует снова
            log.info("Wake-word «Вокс» не стартовал (модели или микрофон недоступны)", exc_info=True)
            with self._wake_lock:
                self._wake_starting = False
            return
        with self._wake_lock:
            self._wake_starting = False
            self._wake = wake
        self._sync_wake_listener()  # пока грузились, могла начаться запись — тогда глушим только что поднятое

    # ---------- диктовка ----------

    def start_dictation(self) -> None:
        """Зажали комбинацию диктовки (вызывается из потока горячих клавиш)."""
        with self._dictation_lock:
            if self._closing or self._dictation_run is not None or self.busy:
                return
            run = _DictationRun()
            self._dictation_run = run
        self.listener.on_dictation("listening")  # уровень микрофона виден сразу, модели догрузятся после
        self._sync_wake_listener()  # микрофон теперь у диктовки: wake-скан глушится до её конца
        threading.Thread(target=self._open_dictation, args=(run,), name="dictation", daemon=True).start()

    def stop_dictation(self, cancelled: bool = False) -> None:
        """Отпустили комбинацию: дораспознаём и отдаём текст. cancelled — начали печатать: текст не нужен."""
        with self._dictation_lock:
            run = self._dictation_run
            if run is None:
                return
            run.released.set()
            run.cancelled = run.cancelled or cancelled
            ready = run.dictation is not None
        if ready:
            threading.Thread(target=self._finish_dictation, args=(run,), name="dictation-finish", daemon=True).start()

    def _open_dictation(self, run: _DictationRun) -> None:
        try:
            # Сначала слушаем речь без моделей: случайное удержание комбинации не должно
            # грузить модели заново, а сказанное в первые секунды копится и не теряется.
            gate = SpeechGate(on_level=lambda level: self.listener.on_level("dictation", level))
            if not gate.wait(run.released.is_set):
                self._end_dictation(run)  # отпустили молча: текста нет, модели не грузились
                return
            if self.engines is None:
                self.listener.on_dictation("loading")
            engines = self._ensure_engines()
            dictation = Dictation(
                engines,
                on_level=lambda level: self.listener.on_level("dictation", level),
                on_limit=self.stop_dictation,
                preroll=gate.preroll,
            )
            dictation.start()
        except PermissionDeniedError as exc:
            self._end_dictation(run)
            self.listener.on_permission(exc)
            return
        except Exception as exc:  # noqa: BLE001 — нет микрофона, модели не скачались: человек должен узнать
            log.exception("Диктовка не началась")
            self._end_dictation(run)
            self.listener.on_error(str(exc) if isinstance(exc, RecognizerError)
                                   else "Диктовка не началась: проверьте микрофон, подробности в журнале govorilka.log")
            return
        with self._dictation_lock:
            run.dictation = dictation
            released = run.released.is_set()
        if released:  # отпустили, пока открывался микрофон
            self._finish_dictation(run)
        else:
            self.listener.on_dictation("listening")

    def _finish_dictation(self, run: _DictationRun) -> None:
        with self._dictation_lock:
            if run.finishing or run.dictation is None:
                return
            run.finishing = True
        if run.cancelled:
            run.dictation.cancel()
            self._end_dictation(run)
            return
        self.listener.on_dictation("recognizing")
        try:
            text = run.dictation.finish()
        except Exception as exc:  # noqa: BLE001
            log.exception("Диктовка не распознана")
            self._end_dictation(run)
            self.listener.on_error(str(exc) if isinstance(exc, RecognizerError)
                                   else "Не получилось распознать диктовку: подробности в журнале govorilka.log")
            return
        wait_released = getattr(self.hotkeys, "wait_released", None)
        if wait_released is not None:
            wait_released()
        self._end_dictation(run)
        self.listener.on_dictation_text(textclean.tidy(text, self.settings.participant_names))  # как в транскрипте

    def _end_dictation(self, run: _DictationRun) -> None:
        with self._dictation_lock:
            if self._dictation_run is run:
                self._dictation_run = None
        self.listener.on_dictation("")
        if self.state == AppState.IDLE and self.session is None:
            self._schedule_unload()
        self._sync_wake_listener()  # диктовка кончилась — простой: скан «Вокс» возвращается, если включён

    @staticmethod
    def autostart_enabled() -> bool:
        return autostart.is_enabled()

    @staticmethod
    def can_reset_permission() -> bool:
        return permissions.can_reset()

    @staticmethod
    def reset_permission(service: str) -> str | None:
        return permissions.reset_permission(service)


def open_path(path: Path) -> None:
    """Открывает файл или папку программой по умолчанию.

    Не получилось — OSError по-русски: check=False прятал и отсутствие программы открытия,
    и её отказ, а человек видел «ничего не произошло»."""
    if sys.platform == "win32":
        import os

        try:
            os.startfile(path)  # noqa: S606 — проводник или программа для .md
        except OSError as exc:
            raise OSError(f"Не удалось открыть файл: {exc.strerror or exc}") from exc
        return
    command = ["open", str(path)] if sys.platform == "darwin" else ["xdg-open", str(path)]
    try:
        result = subprocess.run(command, check=False, timeout=15)
    except subprocess.TimeoutExpired as exc:
        raise OSError("Программа открытия не ответила за 15 секунд: попробуйте открыть файл из проводника") from exc
    except OSError as exc:
        raise OSError(f"Не нашлась программа, чтобы открыть файл ({command[0]})") from exc
    if result.returncode != 0:
        raise OSError("Программа по умолчанию не открыла файл")
