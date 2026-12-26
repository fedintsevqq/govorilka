"""Мост между контроллером и QML.

Контроллер шлёт события из фоновых потоков; здесь они превращаются в сигналы Qt и попадают
в поток интерфейса. QML видит только свойства и слоты этого объекта.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
import logging
import shutil
import math
import os
import sys
import threading
import time
from datetime import date, datetime, timedelta
from dataclasses import asdict, fields, replace
from pathlib import Path
from urllib.parse import urlencode, urlparse

import numpy as np
from PySide6.QtCore import Property, QMimeData, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QCursor, QDesktopServices, QGuiApplication, QWindow

from govorilka import actions, confidence, exporters, project_glossary, words
from govorilka.audio_base import PermissionDeniedError
from govorilka.config import CHOICES, DATA_DIR, MODELS_DIR, SAMPLE_RATE, SOURCE_MIC, SOURCE_SYSTEM, Settings
from govorilka.controller import AppState, ClaudeResult, Controller, Listener
from govorilka.engines import LOADING
from govorilka.recognizer import Recognizer, RecognizerError
from govorilka.hotkeys import (
    ChordRecorder,
    Keyboard,
    chord_to_string,
    conflicts_with_language_switch,
    format_chord,
    format_snapshot,
    input_monitoring_status,
    parse_chord,
    system_keyboard,
    windows_language_switch,
)
from govorilka.pipeline import TextEvent
from govorilka import ai, asr_models, assistant, features, installer, model_catalog, permissions, search, secrets_store, updates, version
from govorilka import models as model_files  # имя models занято свойством со списком моделей
from govorilka import summary, tts
from govorilka import caldav, icalfeed, meetings
from govorilka.eventcal import CalEvent, CalendarStore, parse_fields
from govorilka.qt import autopaste, capture_guard, mac_overlay
from govorilka.qt.foreground import allow_foreground_handoff, bring_to_front
from govorilka.qt.models import TranscriptModel
from govorilka.screen_backends import ScreenTarget
from govorilka.qt.thumbs import VideoThumbProvider
from govorilka.screenrec import list_screens, read_sidecar
from govorilka.session import TRANSLATION_BUNDLE
from govorilka.transcript import Transcript, Utterance, format_offset, write_atomic
from govorilka.translate import install_bundle, parse_catalog

log = logging.getLogger(__name__)

CUSTOM_MODEL_ITEM = "__custom__"  # пункт «Своя модель…» в списке моделей: ключом не является

LEVEL_TICK_MS = 33  # индикаторы уровня — 30 кадров в секунду
LEVEL_DECAY = 0.86
ELAPSED_TICK_MS = 200
REFRESH_MS = 50  # реплики, пришедшие почти одновременно, рисуем одним обновлением
CAPTURE_TICK_MS = 40
HOTKEY_TICK_MS = 50  # 20 раз в секунду, как и фоновый опрос на Windows
REMINDER_TICK_MS = 20_000  # напоминание о записи: двадцать секунд — минуту пропустить нельзя
CAPTURE_TIMEOUT_S = 10.0
PASTE_DELAY_MS = 60  # буфер обмена успевает обновиться до Ctrl+V
RESTORE_CLIPBOARD_MS = 2000  # тяжёлое окно (браузер, Electron, RDP) может прочитать буфер не сразу: 600 мс было мало (аудит B-05)


def safe_slot(func):  # noqa: ANN001, ANN201
    """Слот QML, который не роняет молча: PySide6 при исключении только печатает трассу и идёт дальше,
    а человек видит «ничего не произошло». Здесь ошибка пишется в журнал и показывается сообщением."""

    @functools.wraps(func)
    def wrapper(self, *args):  # noqa: ANN001, ANN202
        try:
            return func(self, *args)
        except OSError:  # noqa: BLE001 — английский errno человек не поймёт: только в журнал
            log.exception("Ошибка в действии %s", func.__name__)
            self.toast.emit("Не получилось выполнить действие: проверьте место на диске и права на папку. "
                            "Подробности — в журнале govorilka.log", "error")
            return False if func.__annotations__.get("return") in (bool, "bool") else None  # под future-annotations аннотация — строка "bool"
        except ValueError as exc:  # noqa: BLE001 — наши проверки («Не разобрал дату…») написаны по-русски для человека
            log.exception("Ошибка в действии %s", func.__name__)
            detail = str(exc).strip()
            if detail and re.search(r"[а-яё]", detail, re.IGNORECASE):
                self.toast.emit(f"Не получилось: {detail}", "error")
            else:  # английский текст библиотеки в тост не показываем: только в журнал
                self.toast.emit("Не получилось выполнить действие. Подробности — в журнале govorilka.log", "error")
            return False if func.__annotations__.get("return") in (bool, "bool") else None  # под future-annotations аннотация — строка "bool"
        except Exception:  # noqa: BLE001 — сырой текст исключения человеку не показываем: только в журнал
            log.exception("Ошибка в действии %s", func.__name__)
            self.toast.emit("Не получилось выполнить действие. Подробности — в журнале govorilka.log", "error")
            return False if func.__annotations__.get("return") in (bool, "bool") else None  # под future-annotations аннотация — строка "bool"

    return wrapper


def _is_screen_permission_failure(text: object) -> bool:
    """Статус «запись экрана не началась» именно из-за разрешения (M1 шаг 8, FR-11): лист «Нужен доступ».

    Сессия об отказе источника пишет «Запись экрана не началась: <причина>», а причина отказа по
    разрешению всегда зовёт человека разрешить доступ. Прочие отказы листа не вызывают.
    """
    return (isinstance(text, str) and text.startswith("Запись экрана не началась")
            and "разреш" in text.lower())


def _finite_or(value: object, fallback: float) -> float:
    """Число мусором/бесконечностью — запасное значение (M2: моменты видео не должны падать)."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return fallback
    return number if math.isfinite(number) else fallback


def video_moment(utterance_start: object, offset_s: object) -> float:
    """Секунда видео для момента транскрипта: старт реплики плюс offset_s из sidecar (M2, AC-14.1).

    Мусором — 0; ниже нуля момент не бывает: первый кадр видео — не раньше его начала.
    """
    return max(0.0, _finite_or(utterance_start, 0.0) + _finite_or(offset_s, 0.0))


def video_row_at(starts: object, position_s: object, offset_s: object) -> int:
    """Строка ленты для позиции видео: последняя с началом не позже (позиция − offset) (M2, AC-14.2).

    Нет такой строки (видео раньше offset или вход мусором) — −1: лента ничего не подсвечивает.
    """
    if not isinstance(starts, (list, tuple)):
        return -1
    position = _finite_or(position_s, -1.0)
    if position < 0:
        return -1
    moment = position - _finite_or(offset_s, 0.0)
    row = -1
    for index, value in enumerate(starts):
        start = _finite_or(value, -1.0)
        if 0 <= start <= moment:
            row = index
    return row


def access_state(granted: bool | None) -> str:
    """Статус разрешения для QML: "yes" — разрешено, "no" — запрещено, "unknown" — macOS ещё не спрашивала."""
    try:
        return {True: "yes", False: "no"}.get(granted, "unknown")
    except TypeError:
        return "unknown"  # нехешируемый мусор вместо флага: статус неизвестен


def settings_to_map(settings: Settings) -> dict[str, object]:
    if settings is None:
        return {}  # настроек ещё нет (старт окна): пустая карта, а не TypeError из asdict
    data = asdict(settings)
    for field_name, label in (("hotkey", "hotkeyLabel"), ("dictation_hotkey", "dictationLabel")):
        try:
            data[label] = format_chord(parse_chord(getattr(settings, field_name)))
        except ValueError:
            data[label] = getattr(settings, field_name)
    return data


def has_model_files(folder: Path) -> bool:
    """Модель распознавания лежит в папке: есть хоть один файл .onnx (недокачанные — с другим расширением)."""
    try:
        folder = Path(folder)  # путь строкой от вызывающего — нормализуем
    except (TypeError, ValueError):
        return False  # совсем мусор вместо пути: «модели нет»
    try:
        return folder.is_dir() and any(folder.rglob("*.onnx"))
    except OSError:
        return False


def copy_mime(source: QMimeData | None) -> QMimeData | None:
    """Копия содержимого буфера обмена во всех форматах: после диктовки вернём его на место."""
    if source is None or not callable(getattr(source, "formats", None)):
        return None  # источник мусором вместо буфера: копировать нечего, а не AttributeError на formats()
    copy = QMimeData()
    for name in source.formats():
        copy.setData(name, source.data(name))
    return copy


CLEARABLE = {
    "claude_workdir", "participants", "assistant_profile", "assistant_api_url", "assistant_api_model",
    "reminder_time", "reminder_days",  # пустое время — напоминание выключено, пустые дни — напоминать не о чем
}
# пустое значение — осмысленное «по умолчанию»: папка транскриптов, без имён, без сведений о себе,
# адрес и модель провайдера — как у выбранного пресета


def map_to_settings(current: Settings, data: dict[str, object]) -> Settings:
    """Из словаря QML — в настройки. Неизвестные поля и значения не того типа пропускаем."""
    if not isinstance(data, dict):
        return current  # не словарь — нечего применять (None ронял проверку `in` на `field.name not in data`)
    if current is None:
        current = Settings()  # настроек ещё нет (старт окна): применяем словарь поверх умолчаний
    changes = {}
    for field in fields(Settings):
        if field.name not in data:
            continue
        value, default = data[field.name], getattr(current, field.name)
        if isinstance(default, bool):
            if isinstance(value, bool):
                changes[field.name] = value
            elif isinstance(value, int) and value in (0, 1):  # QML отдаёт чекбоксы числами 0/1, а не true/false
                changes[field.name] = bool(value)
            elif isinstance(value, str) and value.strip().lower() in ("true", "false", "1", "0"):
                changes[field.name] = value.strip().lower() in ("true", "1")
        elif isinstance(default, int):
            try:
                changes[field.name] = int(str(value).strip())
            except (TypeError, ValueError):
                pass  # не число — поле пропускаем, остальные настройки всё равно применяются
        elif isinstance(default, str):
            if not isinstance(value, str):
                continue  # число/None/список в строковое поле: str(None) рождал папку «None» в папке с транскриптами, а 42 — модель «42»
            text = value.strip()
            if field.name in CHOICES and text not in CHOICES[field.name]:
                continue  # мусор вместо «dark»/«record»: прежнее значение целее пустого списка в окне
            if text or field.name in CLEARABLE:
                changes[field.name] = text
    return replace(current, **changes)


def _reminder_slot(time_text: str) -> tuple[int, int] | None:
    """«10:00» → (10, 0). Пусто или мусор → None: напоминания нет."""
    try:
        hour, minute = (int(part) for part in time_text.split(":"))
    except (ValueError, AttributeError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def reminder_due(time_text: str, days: str, now: datetime, fired: str) -> bool:
    """Пора показывать напоминание: время наступило (но не больше двух минут назад), сегодняшний день
    недели выбран, и в этот слот уже не напоминали. Две минуты запаса — будильник не пропускает,
    если ноутбук проснулся с опозданием; полчаса назад — уже не будим."""
    if not isinstance(days, str) or not isinstance(now, datetime):
        return False  # дни/момент не пришли от окна: напоминание просто не показываем
    slot = _reminder_slot(time_text)
    if slot is None or str(now.isoweekday()) not in days:
        return False
    hour, minute = slot
    scheduled = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if not (timedelta(0) <= now - scheduled < timedelta(minutes=2)):
        return False
    return fired != f"{now.date()} {hour:02d}:{minute:02d}"


def problem_report(log_path: Path, lines: int = 50) -> str:
    """Отчёт для сообщения об ошибке: версия, система и хвост журнала. Текста разговоров в журнале нет,
    но есть пути — об этом предупреждение стоит и в форме на GitHub."""
    head = f"Говорилка {version.VERSION}, {sys.platform}"
    try:
        path = Path(log_path)  # путь строкой от вызывающего — нормализуем; мусор — в текст-объяснение ниже
    except (TypeError, ValueError):
        path = Path("")
    try:
        count = int(lines)
    except (TypeError, ValueError):
        count = 50
    if count < 0:
        count = 50
    try:
        tail = path.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
    except OSError:
        tail = ["(журнал прочитать не получился: он лежит в папке данных рядом с программой)"]
    tail_text = "\n".join(tail)
    if len(tail_text) > 2600:  # адрес страницы с формой ограничен: хвост держим свежим, старое отсекаем
        tail_text = "… (середина хвоста обрезана)\n" + tail_text[-2600:]
    return f"{head}\n\n{tail_text}"


def sector_for(dx: float, dy: float, count: int, dead_zone: float) -> int:
    """Номер сектора кругового меню по смещению от центра. -1 — курсор в мёртвой зоне в центре.

    Сектор 0 смотрит строго вверх, дальше по часовой стрелке. Выбор идёт по направлению, а не по попаданию
    в значок: достаточно повести мышь в сторону нужного действия.
    """
    try:
        dx, dy, dead_zone = float(dx), float(dy), float(dead_zone)
        count = int(count)
    except (TypeError, ValueError):
        return -1  # не числа вместо смещения: сектор не угадываем, меню просто не откроется
    if count <= 0 or not (math.isfinite(dx) and math.isfinite(dy) and math.isfinite(dead_zone)):
        return -1  # битое смещение (NaN/Inf от мыши окна): сектор не угадываем, меню просто не откроется
    if math.hypot(dx, dy) < dead_zone:
        return -1
    step = 360.0 / count
    angle = (math.degrees(math.atan2(dy, dx)) + 90.0 + step / 2) % 360.0  # 0° — вверх, по часовой
    return int(angle // step) % count


def to_path(url: str) -> Path:
    """QML отдаёт file:///… — превращаем в обычный путь."""
    if not isinstance(url, str):
        return Path()  # не ссылка от окна (None/число): пустой путь, а не TypeError из QUrl
    qurl = QUrl(url)
    return Path(qurl.toLocalFile() if qurl.isLocalFile() else url)


class Backend(QObject):
    # ---------- из фоновых потоков (Qt сам перенесёт в поток окна) ----------
    _state_in = Signal(str)
    _status_in = Signal(str)
    _text_in = Signal(object)
    _level_in = Signal(str, float)
    _transcript_in = Signal(object, object)
    _progress_in = Signal(float)
    _error_in = Signal(str)
    _permission_in = Signal(object)
    _hotkey_in = Signal()
    _release_in = Signal()
    _dictation_in = Signal(str)
    _assistant_in = Signal(str, str)
    assistantChanged = Signal()  # noqa: N815
    _summary_status_in = Signal(str)
    _summary_done_in = Signal(str, str)
    _summary_speech_done_in = Signal(str)  # волна 3: озвучка итогов завершилась (ошибка текстом или "")
    _llm_progress_in = Signal(float)
    _llm_done_in = Signal(str, str)
    _llm_catalog_in = Signal()
    _feed_done_in = Signal(str, str, int)  # ссылка, ошибка ("" — хорошо), сколько встреч загрузилось
    _caldav_done_in = Signal(str, str, int)  # адрес CalDAV, ошибка ("" — хорошо), сколько встреч
    _caldav_note_in = Signal(str)  # не удалось отправить правку на сервер — скажем человеку
    _caldav_resync_in = Signal(str)  # та же правка: перечитаем календарь, чтобы локальная копия не расходилась с сервером
    _search_in = Signal(int, "QVariantList", str)  # поколение запроса, результаты, ошибка ("" — хорошо)
    searchResultsChanged = Signal()  # noqa: N815
    searchingChanged = Signal()  # noqa: N815
    _memory_in = Signal(int, object, str)  # волна 4 (Q4): поколение вопроса памяти, ответ, ошибка
    memoryAnswerChanged = Signal()  # noqa: N815
    memoryAskingChanged = Signal()  # noqa: N815
    _vox_in = Signal(int, str)  # волна 2 (Q5): поколение команды Vox, голосовой ответ
    voxChanged = Signal()  # noqa: N815
    _wake_word_in = Signal()  # wake-word «Вокс»: слово услышано в простое (поток прослушки)
    _wake_command_in = Signal(str)  # фраза после wake-слова — команда Vox
    _wake_expired_in = Signal()  # wake-скан остановлен или команда не пришла вовремя
    _brief_in = Signal(int, object, str)  # волна 2 (Q4): поколение брифа, {text, sources}, ошибка
    briefChanged = Signal()  # noqa: N815
    feedFilterChanged = Signal()  # noqa: N815 — волна 3 (Q4): смысловой фильтр ленты
    summaryChanged = Signal()  # noqa: N815
    summarySpeakingChanged = Signal()  # noqa: N815 — волна 3: озвучка итогов стартовала/закончилась
    summaryProgress = Signal()  # noqa: N815
    llmChanged = Signal()  # noqa: N815
    _model_progress_in = Signal(float)
    _model_done_in = Signal(str, str)
    _translation_in = Signal(object)  # LT-1 шаг 5: реплика получила перевод (фоновый поток сессии)
    _recognition_latency_in = Signal(float)  # волна 0 шаг 3: задержка «сказал → текст» (фоновый поток сессии)
    _translation_model_progress_in = Signal(float)
    _translation_model_done_in = Signal(str)  # ошибка текстом; "" — бандл установлен
    translationModelChanged = Signal()  # noqa: N815 — состояние модели перевода для карточки в настройках
    catalogChanged = Signal()  # noqa: N815
    catalogProgress = Signal()  # noqa: N815
    _dictation_text_in = Signal(str)
    dictationChanged = Signal()  # noqa: N815
    dictationLevelChanged = Signal()  # noqa: N815
    capturedDictationHotkey = Signal(str, str, str)  # noqa: N815 — строка для настроек, подпись, предупреждение
    _finished_in = Signal(object, str)
    _ai_in = Signal(object)
    _disk_ask_in = Signal(int)  # M1 шаг 7: рекордер просит диалог о месте — переносим в поток окна

    # ---------- для QML ----------
    stateChanged = Signal()  # noqa: N815
    statusChanged = Signal()  # noqa: N815
    elapsedChanged = Signal()  # noqa: N815
    recognitionLatencyChanged = Signal()  # noqa: N815 — волна 0 шаг 3: подпись «текст через ~N с» под таймером
    levelsChanged = Signal()  # noqa: N815
    progressChanged = Signal()  # noqa: N815
    settingsChanged = Signal()  # noqa: N815
    transcriptInfoChanged = Signal()  # noqa: N815
    captureChanged = Signal()  # noqa: N815
    liveKeysChanged = Signal()  # noqa: N815
    toast = Signal(str, str)  # текст, вид: info / success / error
    trayNotice = Signal(str, str)  # noqa: N815 — уведомление в трей, когда окно спрятано: напоминание, готовые итоги
    permissionRequested = Signal(str, str, bool)  # noqa: N815 — текст, служба, можно ли сбросить
    radialRequested = Signal(int, int)  # noqa: N815 — где открыть круговое меню
    hotkeyReleased = Signal()  # noqa: N815
    windowRequested = Signal()  # noqa: N815
    settingsRequested = Signal()  # noqa: N815
    practiced = Signal(str)  # действие кругового меню, выбранное на тренировке в инструкции
    hiddenToTray = Signal()  # noqa: N815 — окно закрыли крестиком, приложение осталось в трее
    quitRequested = Signal()  # noqa: N815
    diskLowAsked = Signal(int)  # noqa: N815 — M1 шаг 7: свободно мегабайт, окно показывает диалог о месте
    diskLowChanged = Signal()  # noqa: N815
    videoChanged = Signal()  # noqa: N815 — M2 шаг 1: доступность/источник видео у текущего транскрипта
    currentVideoRowChanged = Signal()  # noqa: N815 — M2 шаг 1 (AC-14.2): строка ленты под текущей позицией видео
    videoSeekRequested = Signal(int)  # noqa: N815 — M2 шаг 1: QML-плеер ставит позицию (мс) и играет

    def __init__(self, controller_factory=None, parent: QObject | None = None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._listener = _Relay(self)
        self._controller_factory = controller_factory or Controller
        self._model = TranscriptModel(self)
        self._transcript: Transcript | None = None
        self._partials: dict[str, TextEvent] = {}
        self._live_text = ""
        self._status = "Готово. Нажмите запись или откройте аудио/видео."
        self._elapsed = "00:00"
        self._recognition_latency = -1.0  # волна 0 шаг 3: -1 — задержка ещё неизвестна, подпись скрыта
        self._levels = {SOURCE_MIC: 0.0, SOURCE_SYSTEM: 0.0}
        self._shown_levels = {SOURCE_MIC: 0.0, SOURCE_SYSTEM: 0.0}
        self._progress = 0.0
        self._file_name = ""
        self._live_keys = ""
        self._capturing = False
        self._tour_active = False
        self._ai_busy = False
        self._installing = False
        self._update: updates.UpdateInfo | None = None
        self._downloaded: dict[str, bool] = {}
        self._summary_busy = False
        self._summary_status = ""
        self._summary_fraction = -1.0
        self._summary_cancel = threading.Event()
        self._summary_speaking = False  # волна 3: сейчас голос читает итоги
        self._summary_speech_cancel: threading.Event | None = None
        self._llm_download = ""
        self._llm_cancel = threading.Event()
        self._llm_fraction = 0.0
        self._ram_gb = summary.total_ram_gb()
        self._model_download = ""
        self._model_fraction = 0.0
        self._translation_model_downloading = False
        self._translation_model_fraction = 0.0
        self._assist_phase = ""
        self._assist_question = ""
        self._assist_answer = ""
        self._assist_note = ""
        self._assist_hidden = False
        self._assist_protection = ""
        self._assist_key_saved: bool | None = None
        self._dictation_phase = ""
        self._dictation_note = ""
        self._dictation_level = 0.0
        self._capture_target = "hotkey"
        self._update_status = ""
        self._update_message = ""
        self._checking_model = False
        self._access_busy: set[str] = set()
        self._access_asked: set[str] = set()
        self._quitting = False
        self._loading = False
        self._load_fraction = -1.0
        self._key_watchers: set[str] = set()
        self._recorder: ChordRecorder | None = None
        self._capture_deadline = 0.0
        self._keyboard: Keyboard | None = None
        self._tray_available = False
        self._startup_notices: list[str] = []
        self._access_status: dict[str, bool | None] | None = None
        self._whats_new_since = ""
        self._install_error = ""
        self._reminder_fired = ""  # слот напоминания, о котором уже напомнили: «2026-12-21 10:00»
        self._window_hidden = False  # окно спрятано в трей: плашки в нём никто не видит
        self._gui_thread = threading.current_thread()  # диалог о месте отвечает только поток окна
        self._disk_answer = threading.Event()  # ответ человека рекордеру ждёт здесь (M1 шаг 7, FR-9)
        self._disk_result = False
        self._disk_asking = False
        self._disk_free_mb = 0
        self._disk_ask_in.connect(self._on_disk_ask)
        self._video_transcript_path: Path | None = None  # M2 шаг 1: файл текущего транскрипта (sidecar ищется рядом)
        self._video_file: Path | None = None  # M2 шаг 1: mp4 этого транскрипта, если сохранился и читается
        self._video_offset = 0.0  # M2 шаг 1: offset_s из sidecar — сдвиг шкалы видео относительно реплик
        self._current_video_row = -1  # M2 шаг 1: строка под позицией видео; −1 — подсветки нет
        self._video_seek_ms = -1
        self.thumb_provider = VideoThumbProvider(self)  # M2 шаг 3: image://thumbs/ в движке app.py
        self._capture_protected: set[int] = set()  # свои окна, спрятанные из собственной записи экрана (FR-3)
        self._calendar = CalendarStore(DATA_DIR / "calendar.json")
        self._meeting_proposed = ""  # какую встречу уже предлагали: «24.12.2026 15:00»
        self._feeds_path = DATA_DIR / "feeds.json"
        self._feed_urls = icalfeed.load_feeds(self._feeds_path)
        self._feed_first: set[str] = set()  # ссылки, подключённые только что: на их ответ человек ждёт
        self._caldav_path = DATA_DIR / "caldav.json"
        self._caldav_lock = threading.Lock()
        self._caldav = self._load_caldav_entries()
        self._caldav_first: set[str] = set()  # календари, подключённые только что
        self._search_generation = 0  # поколение поиска: ответы устаревших запросов выбрасываем
        self._search_results: list[dict[str, str]] = []
        self._searching = False
        self._memory_generation = 0  # волна 4 (Q4): поколение вопроса памяти — ответы не по порядку не показываем
        self._memory_answer: dict = {"answer": "", "sources": []}
        self._memory_asking = False
        self._vox_generation = 0  # волна 2 (Q5): поколение команды Vox — ответы не по порядку не показываем
        self._vox_listening = False  # захват диктовки идёт ради команды, а не текста в буфер
        self._vox_from_wake = False  # слушание поднял wake-word, а не кнопка: гасить его — отдельный путь (аудит D-01)
        self._vox_expect = False  # нажали «выключить» и ждём распознанную фразу (фаза "" придёт раньше текста)
        self._vox_working = False
        self._vox_answer = ""
        self._brief_generation = 0  # волна 2 (Q4): поколение брифа — ответы не по порядку не показываем
        self._brief_text = ""
        self._brief_sources: list[dict] = []
        self._brief_busy = False
        self._feed_filter = ""  # волна 3 (Q4): пусто — вся лента, иначе один смысловой сорт реплик
        feed_timer = QTimer(self)
        feed_timer.setInterval(3_600_000)  # чужие календари живут своей жизнью — сверяемся раз в час
        feed_timer.timeout.connect(self._refresh_feeds)
        feed_timer.start()

        for signal, slot in (
            (self._state_in, self._on_state),
            (self._status_in, self._set_status),
            (self._text_in, self._on_text),
            (self._level_in, self._on_level),
            (self._transcript_in, self._on_transcript),
            (self._progress_in, self._on_progress),
            (self._error_in, self._on_error),
            (self._permission_in, self._on_permission),
            (self._hotkey_in, self._on_hotkey),
            (self._release_in, self.hotkeyReleased),
            (self._finished_in, self._on_finished),
            (self._ai_in, self._on_ai_result),
            (self._access_done, self._on_access_done),
            (self._custom_in, self._on_custom_checked),
            (self._update_in, self._on_update),
            (self._install_in, self._on_install_done),
            (self._dictation_in, self._on_dictation),
            (self._assistant_in, self._on_assistant),
            (self._summary_status_in, self._on_summary_status),
            (self._summary_done_in, self._on_summary_done),
            (self._summary_speech_done_in, self._on_summary_speech_done),
            (self._llm_progress_in, self._on_llm_progress),
            (self._llm_done_in, self._on_llm_done),
            (self._llm_catalog_in, self.llmChanged.emit),
            (self._feed_done_in, self._on_feed_done),
            (self._caldav_done_in, self._on_caldav_done),
            (self._caldav_note_in, self._on_caldav_note),
            (self._caldav_resync_in, self._on_caldav_resync),
            (self._search_in, self._on_search_done),
            (self._memory_in, self._on_memory_done),
            (self._vox_in, self._on_vox_done),
            (self._wake_word_in, self._on_wake_word),
            (self._wake_command_in, self._on_wake_command),
            (self._wake_expired_in, self._on_wake_expired),
            (self._brief_in, self._on_brief_done),
            (self._model_progress_in, self._on_model_progress),
            (self._model_done_in, self._on_model_done),
            (self._translation_in, self._on_translation),
            (self._recognition_latency_in, self._on_recognition_latency),
            (self._translation_model_progress_in, self._on_translation_model_progress),
            (self._translation_model_done_in, self._on_translation_model_done),
            (self._dictation_text_in, self._on_dictation_text),
        ):
            signal.connect(slot)
        # контроллер создаём после подключения сигналов: его первое сообщение («горячая клавиша не включена») не пропадёт
        self.controller: Controller = self._controller_factory(self._listener)

        self._refresh_timer = _single_shot(self, REFRESH_MS, self._refresh)
        # таймеры подключаем через timeout.connect, а не аргументом конструктора: так PySide точно держит слот
        self._level_timer = _repeating(self, LEVEL_TICK_MS, self._tick_levels)
        self._level_timer.start()
        self._elapsed_timer = _repeating(self, ELAPSED_TICK_MS, self._tick_elapsed)
        self._capture_timer = _repeating(self, CAPTURE_TICK_MS, self._tick_capture)
        # Восстановление буфера после диктовки — таймер объекта, а не висячий singleShot: при разрушении
        # окна он умирает вместе с ним, а не стреляет в уже закрытое приложение (аудит B-05).
        self._restore_timer = QTimer(self)
        self._restore_timer.setSingleShot(True)
        self._restore_timer.timeout.connect(self._restore_clipboard)
        self._clipboard_saved: QMimeData | None = None
        self._clipboard_text = ""

    def start(self) -> None:
        self.controller.start()
        if getattr(self.controller.hotkeys, "needs_ticks", False):
            self._start_hotkey_timer()
        self._reminder_timer = _repeating(self, REMINDER_TICK_MS, self._check_reminder)
        self._reminder_timer.start()
        self._startup_notices = self.controller.startup_notices()
        if self.controller.check_signing_change():
            self._startup_notices.append(
                "Говорилка теперь подписана по-новому, поэтому macOS попросит разрешения заново. Это один раз: "
                "они откроются в настройках, раздел «Разрешения macOS»."
            )
        self.controller.init_autostart()
        self._whats_new_since = self.controller.whats_new_since() or ""
        self._refresh_model_catalog()

    def _refresh_model_catalog(self) -> None:
        """Свежие адреса моделей итогов из репозитория: умершую ссылку правят там, без новой версии Говорилки."""
        model_catalog.load_cached()

        def work() -> None:
            if model_catalog.refresh():
                self._llm_catalog_in.emit()

        threading.Thread(target=work, name="model-catalog", daemon=True).start()

    def flush_startup_notices(self) -> None:
        """Сообщения при запуске (нет разрешения, старая версия рядом) показываем, когда окно уже готово."""
        for notice in self._startup_notices:
            self.toast.emit(notice, "info")
        self._startup_notices = []
        self._refresh_feeds()  # чужие календари по ссылке — сразу, не дожидаясь часового таймера

    def shutdown(self) -> None:
        self.answerDiskLow(False)  # ждущий диалог о месте рекордер не должен висеть при выходе
        self._summary_cancel.set()  # итоги и загрузки моделей прерываются, а не держат программу
        self._llm_cancel.set()
        self.controller.shutdown()

    # ---------- диалог «мало места на диске» для записи видео (M1 шаг 7, FR-9) ----------

    def _ask_disk_low(self, free_bytes: int) -> bool:
        """Спрашиваем человека и ждём ответ не в потоке окна (QML ответит из него же).

        Окно в трее, выход приложения или вызов из самого потока окна — диалог показать
        нельзя: видео останавливается само (AC-9.2). Ответа нет пять минут — тоже стоп:
        писать в кончающийся диск дольше нечестно.
        """
        if self._quitting or self._window_hidden or threading.current_thread() is self._gui_thread:
            return False
        self._disk_result = False
        self._disk_answer.clear()
        self._disk_asking = True
        self._disk_free_mb = max(0, int(free_bytes) // (1024 * 1024))
        self.diskLowChanged.emit()
        self._disk_ask_in.emit(int(free_bytes))
        try:
            self._disk_answer.wait(timeout=300)
        finally:
            self._disk_asking = False
        return self._disk_result is True

    def _on_disk_ask(self, _free_bytes: int) -> None:
        """Поток окна: окно спрятали, пока сигнал шёл, — отвечаем «стоп», иначе диалог покажет QML."""
        if self._quitting or self._window_hidden:
            self.answerDiskLow(False)
            return
        self.diskLowAsked.emit(self._disk_free_mb)

    @Slot(bool)
    def answerDiskLow(self, keep_going: bool) -> None:  # noqa: N802 — имя зовёт QML
        """Ответ человека из диалога: True — место освободили, видео пишется дальше.

        Первый ответ побеждает: закрытие попапа после кнопки не должно его перезаписать.
        """
        if not self._disk_answer.is_set():
            self._disk_result = keep_going is True
        self._disk_answer.set()

    def _get_disk_low_free_mb(self) -> int:
        return self._disk_free_mb

    diskLowFreeMb = Property(int, _get_disk_low_free_mb, notify=diskLowChanged)  # noqa: N815

    # ---------- свойства ----------

    def _get_state(self) -> str:
        return self.controller.state.value

    state = Property(str, _get_state, notify=stateChanged)

    def _get_status(self) -> str:
        return self._status

    statusText = Property(str, _get_status, notify=statusChanged)  # noqa: N815

    def _get_elapsed(self) -> str:
        return self._elapsed

    elapsed = Property(str, _get_elapsed, notify=elapsedChanged)

    def _get_recognition_latency(self) -> float:
        return self._recognition_latency

    recognitionLatency = Property(float, _get_recognition_latency, notify=recognitionLatencyChanged)  # noqa: N815

    micLevel = Property(float, lambda self: self._shown_levels[SOURCE_MIC], notify=levelsChanged)  # noqa: N815
    systemLevel = Property(float, lambda self: self._shown_levels[SOURCE_SYSTEM], notify=levelsChanged)  # noqa: N815
    fileProgress = Property(float, lambda self: self._progress, notify=progressChanged)  # noqa: N815
    fileName = Property(str, lambda self: self._file_name, notify=progressChanged)  # noqa: N815
    liveKeys = Property(str, lambda self: self._live_keys, notify=liveKeysChanged)  # noqa: N815
    capturing = Property(bool, lambda self: self._capturing, notify=captureChanged)
    isMac = Property(bool, lambda self: sys.platform == "darwin", constant=True)  # noqa: N815

    def _get_tray(self) -> bool:
        return self._tray_available

    trayAvailable = Property(bool, _get_tray, notify=settingsChanged)  # noqa: N815

    def set_tray_available(self, value: bool) -> None:
        self._tray_available = value
        self.settingsChanged.emit()

    @Slot()
    def noteHiddenToTray(self) -> None:  # noqa: N802
        self.hiddenToTray.emit()

    @Slot()
    def quit(self) -> None:
        self.quitRequested.emit()

    def _get_transcript_model(self) -> TranscriptModel:
        return self._model

    transcript = Property(QObject, _get_transcript_model, constant=True)

    def _get_feed_filter(self) -> str:
        return self._feed_filter

    feedFilter = Property(str, _get_feed_filter, notify=feedFilterChanged)  # noqa: N815

    @Slot(str)
    @safe_slot
    def setFeedFilter(self, kind: str) -> None:  # noqa: N802
        """Смысловой фильтр ленты (волна 3, Q4): только решения, сроки или суммы; мусор — вся лента."""
        wanted = kind.strip().lower() if isinstance(kind, str) else ""
        if wanted not in search.TAGS:
            wanted = ""
        if wanted == self._feed_filter:
            return
        self._feed_filter = wanted
        self.feedFilterChanged.emit()
        self._refresh()

    def _get_transcript_path(self) -> str:
        return str(self.controller.last_file or "")

    transcriptPath = Property(str, _get_transcript_path, notify=transcriptInfoChanged)  # noqa: N815
    transcriptTitle = Property(  # noqa: N815
        str,
        lambda self: (self._transcript.title if self._transcript else "") or "",
        notify=transcriptInfoChanged,
    )

    def _get_settings(self) -> dict[str, object]:
        return settings_to_map(self.controller.settings)

    settings = Property("QVariantMap", _get_settings, notify=settingsChanged)

    # ---------- пикер источника записи экрана (M1 шаг 4) ----------

    def _screen_objects(self) -> list[object]:
        return list_screens()

    @staticmethod
    def _screen_size(screen: object) -> tuple[int, int]:
        """Размер экрана: у QScreen это size(); width()/height() есть не у всех обёрток."""
        try:
            size = screen.size()  # type: ignore[attr-defined]
            return int(size.width()), int(size.height())
        except Exception:  # noqa: BLE001
            try:
                return int(screen.width()), int(screen.height())  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001
                return 0, 0

    @staticmethod
    def _screen_is_primary(screen: object, primary: object) -> bool:
        """Главный ли это экран: по identity, а если обёртка другая — по имени и размеру."""
        if screen is primary:
            return True
        try:
            return (screen.name(), Backend._screen_size(screen)) == (primary.name(), Backend._screen_size(primary))  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            return False

    def _get_screens(self) -> list[dict[str, object]]:
        primary = QGuiApplication.primaryScreen()
        out: list[dict[str, object]] = []
        for number, screen in enumerate(self._screen_objects()):
            try:
                name = screen.name() or ""
            except Exception:  # noqa: BLE001 — подпись не важнее самого пикера
                name = ""
            width, height = self._screen_size(screen)
            is_primary = self._screen_is_primary(screen, primary)
            detail = f"{width}×{height}" if width and height else ""
            out.append({"index": number, "label": name or f"Экран {number + 1}", "detail": detail, "primary": is_primary})
        return out

    screens = Property("QVariantList", _get_screens, notify=settingsChanged)  # noqa: N815

    def _get_screen_picker_needed(self) -> bool:
        """Пикер перед записью: экран пишут, запоминания «всегда главный» нет и экраны вообще есть (AC-1.1)."""
        settings = self.controller.settings
        return bool(settings.record_screen and not settings.record_screen_always_main and self._screen_objects())

    screenPickerNeeded = Property(bool, _get_screen_picker_needed, notify=settingsChanged)  # noqa: N815

    @Slot(int, bool)
    @safe_slot
    def chooseScreen(self, index: int, remember: bool) -> None:  # noqa: N802
        """Выбор в пикере (AC-1.2/1.4): источник — на одну запись; галочка запоминает главный экран,
        выбор другого экрана запоминание сбрасывает. Индекс мусором — главный экран."""
        objects = self._screen_objects()
        primary = QGuiApplication.primaryScreen()
        valid = isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(objects)
        chosen = objects[index] if valid else primary
        if chosen is None:
            return
        # M1 шаг 5: пикер отдаёт цель, платформенный источник соберёт сессия (FR-2)
        chosen_index = index if valid else next(
            (number for number, screen in enumerate(objects) if self._screen_is_primary(screen, primary)), 0
        )
        self.controller.set_screen_source(
            ScreenTarget(kind="screen", index=chosen_index, primary=self._screen_is_primary(chosen, primary))
        )
        settings = self.controller.settings
        if not self._screen_is_primary(chosen, primary):
            new_flag = False
        elif remember:
            new_flag = True
        else:
            new_flag = settings.record_screen_always_main
        if new_flag != settings.record_screen_always_main:
            for problem in self.controller.update_settings(replace(settings, record_screen_always_main=new_flag)):
                self.toast.emit(problem, "error")
            self.settingsChanged.emit()

    @Slot()
    @safe_slot
    def cancelScreenPicker(self) -> None:  # noqa: N802
        """Отмена пикера (AC-1.3): запись идёт без видео — явно, а не умолчанием, и без ошибок."""
        self.controller.set_screen_source(False)

    def _get_models(self) -> list[dict[str, str]]:
        """Готовые модели и в конце пункт «Своя модель…», который открывает выбор своей."""
        return asr_models.catalog_entries() + [{"id": CUSTOM_MODEL_ITEM, "label": "Своя модель…"}]

    models = Property("QVariantList", _get_models, constant=True)

    # ---------- подсказки в звонке ----------

    assistantPhase = Property(str, lambda self: self._assist_phase, notify=assistantChanged)  # noqa: N815
    assistantQuestion = Property(str, lambda self: self._assist_question, notify=assistantChanged)  # noqa: N815
    assistantAnswer = Property(str, lambda self: summary.safe_markdown(self._assist_answer), notify=assistantChanged)  # noqa: N815
    assistantNote = Property(str, lambda self: self._assist_note, notify=assistantChanged)  # noqa: N815
    assistantHidden = Property(bool, lambda self: self._assist_hidden, notify=assistantChanged)  # noqa: N815
    assistantProtection = Property(str, lambda self: self._assist_protection, notify=assistantChanged)  # noqa: N815
    apiPresets = Property(  # noqa: N815
        "QVariantList",
        lambda self: [{"id": p.key, "label": p.title, "url": p.base_url, "model": p.model, "hint": p.hint} for p in assistant.API_PRESETS],
        constant=True,
    )

    def _on_assistant(self, kind: str, text: str) -> None:
        if kind == "off":
            self._assist_phase, self._assist_question, self._assist_answer, self._assist_note = "", "", "", ""
            self._assist_hidden = False
        elif kind == "status":
            self._assist_phase, self._assist_note = "loading", text
        elif kind == "ready":
            self._assist_phase, self._assist_note = "ready", "Слушаю вопросы собеседника"
        elif kind == "question":
            self._assist_phase, self._assist_question, self._assist_answer = "thinking", text, ""
        elif kind == "answer":
            self._assist_phase, self._assist_answer = "answering", text
        elif kind == "done":
            self._assist_phase, self._assist_answer = "ready", text or self._assist_answer
        elif kind == "error":
            self._assist_phase, self._assist_note = "error", text
        elif kind in ("check", "check-error"):
            self.toast.emit(text, "success" if kind == "check" else "error")
            return
        self.assistantChanged.emit()

    @Slot()
    @safe_slot
    def assistantAnswerLast(self) -> None:  # noqa: N802
        """Кнопка «Ответить»: на последнюю фразу собеседника, даже если она не похожа на вопрос."""
        if not self.controller.assistant_answer_last():
            self.toast.emit("Собеседник ещё ничего не сказал", "info")

    @Slot(bool)
    @safe_slot
    def setAssistantHidden(self, hidden: bool) -> None:  # noqa: N802
        self._assist_hidden = hidden
        self.assistantChanged.emit()

    @Slot()
    @safe_slot
    def copyAssistantAnswer(self) -> None:  # noqa: N802
        if self._assist_answer:
            QGuiApplication.clipboard().setText(self._assist_answer)

    @Slot(QWindow, bool)
    @safe_slot
    def protectWindow(self, window: QWindow, hidden: bool) -> None:  # noqa: N802
        """Прячет окно подсказок от демонстрации экрана (или возвращает как было)."""
        self._assist_protection = capture_guard.protect(int(window.winId()), hidden) if hidden else ""
        if not hidden:
            capture_guard.protect(int(window.winId()), False)
        self.assistantChanged.emit()

    def _key_saved(self) -> bool:
        if self._assist_key_saved is None:
            self._assist_key_saved = bool(secrets_store.get_secret(assistant.SECRET_NAME))
        return self._assist_key_saved

    assistantKeySaved = Property(bool, _key_saved, notify=assistantChanged)  # noqa: N815

    @Slot(str)
    @safe_slot
    def setAssistantKey(self, key: str) -> None:  # noqa: N802
        """Ключ API — в хранилище паролей системы; пустой удаляет."""
        try:
            secrets_store.set_secret(assistant.SECRET_NAME, key.strip())
        except secrets_store.SecretError as exc:
            self.toast.emit(str(exc), "error")
            return
        self._assist_key_saved = bool(key.strip())
        self.assistantChanged.emit()
        self.toast.emit("Ключ сохранён в хранилище паролей системы" if key.strip() else "Ключ удалён", "success")

    @Slot()
    @safe_slot
    def checkAssistantApi(self) -> None:  # noqa: N802
        """«Проверить подключение»: короткий запрос к провайдеру из настроек."""

        def work() -> None:
            try:
                endpoint = self.controller.assistant_endpoint()
                reply = assistant.stream_chat(endpoint, [{"role": "user", "content": "Ответь одним словом: работает?"}],
                                              lambda _t: None, max_tokens=8)
                self._assistant_in.emit("check", f"Подключение работает: {reply[:40] or 'ответ получен'}")
            except assistant.AssistantError as exc:
                self._assistant_in.emit("check-error", str(exc))
            except Exception as exc:  # noqa: BLE001 — поток проверки не должен умирать молча: кнопка висела бы вечно
                log.warning("Проверка подсказок упала: %s", exc)
                self._assistant_in.emit("check-error", "Не получилось проверить подключение. Проверьте адрес и ключ в настройках")

        threading.Thread(target=work, name="assistant-check", daemon=True).start()

    # ---------- возможности и «что нового» ----------

    featuresRequested = Signal(str)  # noqa: N815 — "new" (после обновления) или "all"

    def _feature_maps(self, items: list[features.Feature]) -> list[dict[str, object]]:
        mac = sys.platform == "darwin"
        s = self.controller.settings
        try:
            hotkey = format_chord(parse_chord(s.hotkey))
            dictation = format_chord(parse_chord(s.dictation_hotkey))
        except ValueError:
            hotkey, dictation = s.hotkey, s.dictation_hotkey
        return [features.render(f, hotkey, dictation, mac) for f in features.for_platform(items, mac)]

    featuresAll = Property("QVariantList", lambda self: self._feature_maps(features.FEATURES), notify=settingsChanged)  # noqa: N815
    featuresNew = Property(  # noqa: N815
        "QVariantList",
        lambda self: self._feature_maps(features.new_since(self._whats_new_since or features.BASELINE)),
        notify=settingsChanged,
    )
    guideVersion = Property(str, lambda self: features.guide_version(), constant=True)  # noqa: N815
    whatsNewPending = Property(bool, lambda self: bool(self._whats_new_since), constant=True)  # noqa: N815

    @Slot(str)
    @safe_slot
    def showFeatures(self, mode: str) -> None:  # noqa: N802
        self.featuresRequested.emit(mode)

    tourRequested = Signal()  # noqa: N815

    @Slot()
    @safe_slot
    def showTour(self) -> None:  # noqa: N802
        self.tourRequested.emit()

    # ---------- итоги созвона на локальной модели ----------

    summaryText = Property(str, lambda self: summary.safe_markdown(self._transcript.summary) if self._transcript else "", notify=summaryChanged)  # noqa: N815
    summarySpeaking = Property(bool, lambda self: self._summary_speaking, notify=summarySpeakingChanged)  # noqa: N815 — волна 3: идёт озвучка итогов
    summaryBusy = Property(bool, lambda self: self._summary_busy, notify=summaryChanged)  # noqa: N815
    summaryStatus = Property(str, lambda self: self._summary_status, notify=summaryProgress)  # noqa: N815
    summaryFraction = Property(float, lambda self: self._summary_fraction, notify=summaryProgress)  # noqa: N815
    ramGb = Property(int, lambda self: round(self._ram_gb), constant=True)  # noqa: N815

    def _llm_map(self, model: summary.LlmModel) -> dict[str, object]:
        verdict, note = summary.fit(model, self._ram_gb)
        return {
            "key": model.key, "title": model.title, "blurb": model.blurb, "sizeMb": model.size_mb,
            "license": model.license, "recommended": model.recommended, "downloaded": summary.is_downloaded(model),
            "fit": verdict, "note": note, "minRam": model.min_ram_gb,
        }

    llmCatalog = Property("QVariantList", lambda self: [self._llm_map(m) for m in summary.CATALOG], notify=llmChanged)  # noqa: N815
    llmDownloading = Property(str, lambda self: self._llm_download, notify=llmChanged)  # noqa: N815
    llmDownloadFraction = Property(float, lambda self: self._llm_fraction, notify=summaryProgress)  # noqa: N815
    summaryModel = Property("QVariantMap", lambda self: self._llm_map(self.controller.summary_model()), notify=llmChanged)  # noqa: N815

    @Slot()
    @safe_slot
    def makeSummary(self) -> None:  # noqa: N802
        """«Сделать итоги»: при первом разе скачивает движок и модель, потом считает на этом компьютере."""
        if self._summary_busy:
            return
        self._stop_summary_speech()  # волна 3: текст сменится — старая озвучка ни к чему
        self._summary_busy = True
        self._summary_cancel.clear()
        self._on_summary_status("Готовлю модель итогов…")
        self.summaryChanged.emit()

        def work() -> None:
            try:
                self.controller.make_summary(self._summary_status_in.emit, self._summary_cancel.is_set)
                self._summary_done_in.emit("ok", "")
            except summary.SummaryError as exc:
                self._summary_done_in.emit("error", str(exc))
            except Exception:  # noqa: BLE001 — любая причина должна дойти до человека, но не английским текстом
                log.exception("Итоги не получились")
                self._summary_done_in.emit("error", "Итоги не получились. Подробности записаны в журнал — его можно прислать из настроек")

        threading.Thread(target=work, name="summary", daemon=True).start()

    @Slot()
    @safe_slot
    def cancelSummary(self) -> None:  # noqa: N802
        self._summary_cancel.set()

    def _on_summary_status(self, text: str) -> None:
        self._summary_status = text
        match = re.search(r"\((\d+)%\)", text)
        self._summary_fraction = int(match.group(1)) / 100 if match else -1.0
        self.summaryProgress.emit()

    def _on_summary_done(self, result: str, message: str) -> None:
        self._summary_busy = False
        self._summary_status = ""
        self.summaryProgress.emit()
        self.summaryChanged.emit()
        self.llmChanged.emit()  # модель могла скачаться
        if result == "ok":
            self.toast.emit("Итоги готовы и сохранены в файл транскрипта", "success")
            if self._window_hidden:  # окно спрятано — плашку в нём никто не увидит, сообщаем в трей
                self.trayNotice.emit("Итоги готовы", "Кратко, решения и задачи — во вкладке «Итоги».")
            self._maybe_propose_meeting()
        elif message != "Отменено":
            self.toast.emit(message, "error")
            if self._window_hidden:  # окно спрятано — плашку-ошибку никто не увидит, сообщаем в трей
                self.trayNotice.emit("Итоги не получились", message)

    @Slot()
    @safe_slot
    def toggleSummarySpeech(self) -> None:  # noqa: N802
        """Волна 3 (Q6): «Слушать итоги» — голос читает готовые итоги; повторное нажатие — стоп."""
        if self._summary_speaking:
            self._stop_summary_speech()
            return
        text = tts.spoken_text(self._transcript.summary) if self._transcript else ""
        if not text:
            self.toast.emit("Озвучивать пока нечего: сначала составьте итоги", "notice")
            return
        cancel = threading.Event()
        self._summary_speech_cancel = cancel
        self._summary_speaking = True
        self.summarySpeakingChanged.emit()
        voice = self.controller.settings.assistant_voice_id or "dmitri"

        def work() -> None:
            error = ""
            try:
                tts.speak(text, voice, cancelled=cancel.is_set)
            except tts.TtsError as exc:
                error = str(exc)
            except Exception:  # noqa: BLE001 — озвучка не должна ломать окно
                log.exception("Озвучка итогов не получилась")
                error = "Озвучка не получилась"
            self._summary_speech_done_in.emit(error)

        threading.Thread(target=work, name="summary-speech", daemon=True).start()

    def _stop_summary_speech(self) -> None:
        """Просит поток озвучки остановиться; флаг speaking снимет done-слот по завершении."""
        if self._summary_speech_cancel is not None:
            self._summary_speech_cancel.set()

    def _on_summary_speech_done(self, error: str) -> None:
        self._summary_speaking = False
        self._summary_speech_cancel = None
        self.summarySpeakingChanged.emit()
        if error:
            self.toast.emit(error, "error")

    @Slot()
    @safe_slot
    def copySummary(self) -> None:  # noqa: N802
        if self._transcript and self._transcript.summary:
            QGuiApplication.clipboard().setText(self._transcript.summary)
            self.toast.emit("Итоги скопированы", "success")
        else:
            self.toast.emit("Текста итогов пока нет: сначала составьте итоги", "notice")

    # ---------- пункты-действия из итогов ----------

    def _actions_list(self) -> list[actions.ActionItem]:
        return actions.extract(self._transcript.summary) if self._transcript and self._transcript.summary else []

    summaryActions = Property("QVariantList", lambda self: [asdict(a) for a in self._actions_list()], notify=summaryChanged)  # noqa: N815

    @Slot(int)
    @safe_slot
    def toggleAction(self, index: int) -> None:  # noqa: N802
        """Отметка «сделано» у пункта-действия: меняет итоги и переписывает файл."""
        if not self._transcript or not self._transcript.summary:
            return
        updated = actions.toggle(self._transcript.summary, index)
        if updated == self._transcript.summary:
            return
        if self.controller.set_summary(updated):
            self.summaryChanged.emit()
        else:
            self.toast.emit("Не получилось отметить: файл не сохранился", "error")

    @Slot(int)
    @safe_slot
    def addActionToCalendar(self, index: int) -> None:  # noqa: N802
        """Задача из итогов → встреча в своём календаре на срок из пункта (волна 2).

        Повторное нажатие не плодит дублей: uid детерминирован (созвон + задача),
        upsert по нему. Срок не разобрался («скоро») — честный отказ плашкой, а не событие куда попало.
        """
        if not self._transcript or not self._transcript.summary:
            return
        if isinstance(index, bool) or not isinstance(index, int):
            return
        items = self._actions_list()
        if not 0 <= index < len(items):
            return
        item = items[index]
        moment = actions.due_moment(item.due, date.today())
        if moment is None:
            due_text = item.due or "—"
            self.toast.emit(f"Не понял срок «{due_text}»: добавьте встречу в календаре вручную", "error")
            return
        owner = item.owner.strip()
        title = f"{owner}: {item.text}" if owner and owner.casefold() != "я" else item.text
        digest = hashlib.sha256(
            f"{self._transcript.started_at.isoformat()}|{item.owner}|{item.text}|{item.due}".encode("utf-8")
        ).hexdigest()[:12]
        event = CalEvent(
            uid=f"govorilka-task-{digest}",
            title=title.strip()[:200],
            start=moment.isoformat(),
            end=(moment + timedelta(hours=1)).isoformat(),
            notes=(f"Задача из итогов созвона «{self._transcript.title}» "
                   f"({self._transcript.started_at:%d.%m.%Y}). Срок: {item.due}")[:2000],
            source="local",
            calendar="local",
        )
        # Подключён календарь по CalDAV — встреча создаётся сразу в нём и уходит на сервер:
        # так задача видна и в телефоне/почте, а не только здесь. Без подключённого — локальная.
        target = self._first_caldav_collection()
        entry: dict | None = None
        if target is not None:
            entry, collection_url = target
            event.calendar = f"caldav:{collection_url}"
            event.source = "caldav"
        try:
            self._calendar.upsert(event)
        except OSError:
            self.toast.emit("Не получилось добавить в календарь: проверьте место на диске и права на папку данных", "error")
            return
        self.calendarChanged.emit()
        self.toast.emit(f"Задача в календаре: {moment:%d.%m.%Y в %H:%M} — {event.title}", "success")
        if entry is not None:
            self._send_new_task_event(event, entry)

    def _first_caldav_collection(self) -> tuple[dict, str] | None:
        """Первый подключённый CalDAV с найденными коллекциями: (запись подключения, адрес коллекции)."""
        with self._caldav_lock:
            entries = list(self._caldav)
        for entry in entries:
            collections = entry.get("collections") or []
            if collections and isinstance(collections[0], dict):
                url = collections[0].get("url")
                if isinstance(url, str) and url:
                    return entry, url
        return None

    def _send_new_task_event(self, event: CalEvent, entry: dict) -> None:
        """Новая встреча из задачи уходит на сервер фоном.

        Не как _caldav_send: для правок провал отправки откатывает локальную копию перечитыванием
        сервера, а для только что созданной встречи это уничтожило бы саму задачу (на сервере её
        нет — replace_calendar стёр бы локальную копию). Здесь провал → копия остаётся локальной.
        """
        password = secrets_store.get_secret(f"caldav:{entry['url']}")

        def work() -> None:
            try:
                caldav.put_event(event, entry["user"], password)
            except ValueError as exc:
                self._new_task_send_failed(event, str(exc))
            except Exception as exc:  # noqa: BLE001 — фоновая отправка не роняет приложение
                log.warning("Отправка задачи в подключённый календарь не удалась: %s", exc)
                self._new_task_send_failed(event, "сервер не ответил")

        threading.Thread(target=work, name="caldav-task-send", daemon=True).start()

    def _new_task_send_failed(self, event: CalEvent, reason: str) -> None:
        """Встреча из задачи не ушла на сервер: та же встреча остаётся в локальном календаре."""
        local = replace(event, calendar="local", source="local")
        try:
            self._calendar.upsert(local)
            self.calendarChanged.emit()
        except OSError:
            log.warning("Не удалось оставить задачу в локальном календаре после неудачной отправки")
        self._caldav_note_in.emit(
            f"Задача не ушла в подключённый календарь: {reason}. Она осталась в календаре Говорилки")

    @Slot()
    @safe_slot
    def copyActions(self) -> None:  # noqa: N802
        items = self._actions_list()
        if not items:
            self.toast.emit("В итогах нет задач", "info")
            return
        QGuiApplication.clipboard().setText(actions.to_markdown(items))
        self.toast.emit("Задачи скопированы чек-листом", "success")

    def _actions_context(self) -> tuple[str, str, str]:
        """Контекст созвона для экспорта задач: заголовок, описание и ссылка на протокол."""
        transcript = self._transcript
        title = transcript.title if transcript is not None else ""
        started = transcript.started_at if transcript is not None else None
        heading = f"«{title}» {started:%d.%m.%Y}" if title and started else (title or "Созвон")
        notes = f"Задача из итогов созвона «{title}» ({started:%d.%m.%Y})" if title and started else "Задача из итогов созвона"
        protocol_file = self.controller.last_file
        protocol = str(protocol_file.name) if protocol_file is not None else ""
        return heading, notes, protocol

    @Slot(str)
    @safe_slot
    def exportActionsIcs(self, url: str) -> None:  # noqa: N802
        """Этап 2: все задачи итогов — в календарный файл .ics (RFC 5545, по VTODO на задачу)."""
        items = self._actions_list()
        if not items:
            self.toast.emit("В итогах нет задач", "info")
            return
        heading, notes, _protocol = self._actions_context()
        seed = ""
        if self._transcript is not None:
            seed = f"{self._transcript.started_at.isoformat()}|{self._transcript.title}"
        text = exporters.tasks_to_ics(items, title=heading, context=notes, uid_seed=seed)
        try:
            path = to_path(url)
            if path.suffix.lower() != ".ics":
                path = path.with_suffix(".ics")
            from govorilka.transcript import write_atomic

            write_atomic(path, text)
        except (OSError, ValueError) as exc:
            log.warning("Не сохранился файл задач .ics: %s", exc)
            self.toast.emit("Не сохранил календарный файл: проверьте место на диске и выбранную папку", "error")
            return
        self.toast.emit(f"Задачи сохранены в {path.name}: {len(items)} шт.", "success")

    @Slot()
    @safe_slot
    def copyActionsTracker(self) -> None:  # noqa: N802
        """Этап 2: невыполненные задачи — списком для трекера (YouTrack/Jira) с контекстом и ссылкой на протокол."""
        items = self._actions_list()
        heading, _notes, protocol = self._actions_context()
        text = exporters.tracker_text(items, heading=heading, protocol=protocol)
        if not text:
            self.toast.emit("Невыполненных задач нет", "info")
            return
        QGuiApplication.clipboard().setText(text)
        self.toast.emit("Задачи для трекера скопированы", "success")

    @Slot(str)
    @safe_slot
    def importGlossary(self, url: str) -> None:  # noqa: N802
        """Этап 3: термины проекта из файла (.txt: по одному на строку или через запятую) — в настройку."""
        try:
            raw = to_path(url).read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as exc:
            log.warning("Не прочитался файл терминов: %s", exc)
            self.toast.emit("Не прочитал файл терминов: проверьте, что он существует", "error")
            return
        fresh = project_glossary.parse_terms(raw)
        current = project_glossary.parse_terms(self.controller.settings.project_glossary)
        merged = current + [term for term in fresh if term.casefold() not in {t.casefold() for t in current}]
        if len(merged) == len(current):
            self.toast.emit("Новых терминов в файле нет", "info")
            return
        settings = map_to_settings(self.controller.settings, {"project_glossary": ", ".join(merged)})
        self.controller.update_settings(settings)
        self.settingsChanged.emit()
        added = len(merged) - len(current)
        self.toast.emit(f"Терминов проекта теперь {len(merged)} (добавлено {added})", "success")

    @Slot(str)
    @safe_slot
    def downloadLlm(self, key: str) -> None:  # noqa: N802
        model = summary.CATALOG_BY_KEY.get(key)
        if model is None:
            self.toast.emit("Этой модели больше нет в каталоге: обновите список моделей", "error")
            return
        if self._llm_download:
            return
        self._llm_download, self._llm_fraction = key, 0.0
        self._llm_cancel.clear()
        self.llmChanged.emit()

        def progress(text: str) -> None:
            match = re.search(r"\((\d+)%\)", text)
            if match:
                self._llm_progress_in.emit(int(match.group(1)) / 100)

        def work() -> None:
            try:
                summary.ensure_engine(progress, self._llm_cancel.is_set)
                summary.ensure_model(model, progress, self._llm_cancel.is_set)
                self._llm_done_in.emit(key, "")
            except summary.SummaryError as exc:  # наши сообщения уже по-русски и по делу
                self._llm_done_in.emit(key, str(exc))
            except Exception as exc:  # noqa: BLE001 — чужой английский текст в плашке не нужен
                log.warning("Модель итогов %s не скачалась: %s", key, exc)
                self._llm_done_in.emit(key, "не удалось скачать: проверьте интернет и место на диске")

        threading.Thread(target=work, name="llm-download", daemon=True).start()

    @Slot()
    @safe_slot
    def cancelLlmDownload(self) -> None:  # noqa: N802
        self._llm_cancel.set()

    def _on_llm_progress(self, fraction: float) -> None:
        self._llm_fraction = fraction
        self.summaryProgress.emit()

    def _on_llm_done(self, key: str, error: str) -> None:
        self._llm_download = ""
        entry = summary.CATALOG_BY_KEY.get(key)  # каталог мог обновиться из сети, пока модель качалась
        title = entry.title if entry else "Модель итогов"
        if error == "Отменено":
            self.toast.emit(f"Загрузка {title} отменена. Скачанное сохранено: следующая продолжится с того же места", "info")
        elif error:
            self.toast.emit(f"{title} не скачалась: {error}", "error")
        else:
            self.toast.emit(f"{title} скачана: итоги будут работать без интернета", "success")
        self.llmChanged.emit()

    @Slot(str)
    @safe_slot
    def deleteLlm(self, key: str) -> None:  # noqa: N802
        model = summary.CATALOG_BY_KEY.get(key)
        if model is None:
            self.toast.emit("Этой модели больше нет в каталоге: обновите список моделей", "error")
            return
        if self._llm_download == key or self._summary_busy or (self._assist_phase and self._assist_phase != "error"):
            # модель качается или работает: удалённый на ходу файл сломал бы итоги или подсказки
            self.toast.emit(f"{model.title} сейчас занята: дождитесь конца загрузки, итогов или записи с подсказками", "info")
            return
        try:
            freed = summary.delete_model(model)
        except OSError:
            self.toast.emit(f"Не получилось удалить {model.title}: система не дала убрать файл модели", "error")
            return
        self.llmChanged.emit()
        self.toast.emit(f"{model.title} удалена" + (f": освобождено {freed} МБ" if freed else ""), "success")

    # ---------- каталог моделей распознавания ----------

    def _catalog_maps(self) -> list[dict[str, object]]:
        return [
            {
                "key": m.key, "title": m.title, "blurb": m.blurb, "languages": m.languages, "sizeMb": m.size_mb,
                "accuracy": m.accuracy, "speed": m.speed, "punctuation": m.punctuation, "recommended": m.recommended,
                "downloaded": self._downloaded.get(m.key, False),
            }
            for m in asr_models.CATALOG
        ]

    catalog = Property("QVariantList", _catalog_maps, notify=catalogChanged)
    modelDownloading = Property(str, lambda self: self._model_download, notify=catalogChanged)  # noqa: N815
    modelDownloadFraction = Property(float, lambda self: self._model_fraction, notify=catalogProgress)  # noqa: N815
    translationModel = Property("QVariantMap", lambda self: self._translation_model_map(),  # noqa: N815
                                notify=translationModelChanged)

    @Slot()
    @safe_slot
    def refreshCatalog(self) -> None:  # noqa: N802
        """Какие модели уже скачаны: смотрим, есть ли в папке модели файлы ONNX, когда открывают настройки.
        Быстро и в потоке окна: фоновый поток мог бы прислать ответ уже закрытому окну."""
        # «скачана» — только если на месте все файлы модели: первый докачанный .onnx из трёх ещё не модель
        self._on_catalog({m.key: has_model_files(asr_models.parse(m.key).local_dir) and model_files.is_downloaded("asr", m.key)
                          for m in asr_models.CATALOG})

    def _on_catalog(self, found: dict) -> None:
        self._downloaded = dict(found)
        self.catalogChanged.emit()

    @Slot(str)
    @safe_slot
    def downloadModel(self, key: str) -> None:  # noqa: N802
        """«Скачать» у модели в каталоге: качаем заранее, чтобы первая запись не ждала."""
        entry = asr_models.CATALOG_BY_KEY.get(key)
        if entry is None:
            self.toast.emit("Этой модели больше нет в каталоге: обновите список моделей", "error")
            return
        if self._model_download:
            return
        self._model_download, self._model_fraction = key, 0.0
        self.catalogChanged.emit()

        def progress(text: str) -> None:
            match = re.search(r"\((\d+)%\)", text)
            if match:
                self._model_progress_in.emit(int(match.group(1)) / 100)

        def work() -> None:
            try:
                model_files.ensure_downloaded("asr", key, entry.title, progress)
                self._model_done_in.emit(key, "")
            except (summary.SummaryError, asr_models.ModelError, installer.InstallError) as exc:  # по-русски уже
                self._model_done_in.emit(key, str(exc))
            except Exception as exc:  # noqa: BLE001 — нет сети, не хватило места: человек должен узнать, но не английским текстом библиотеки
                log.warning("Модель %s не скачалась: %s", key, exc)
                self._model_done_in.emit(key, "не удалось скачать: проверьте интернет и место на диске")

        threading.Thread(target=work, name="model-download", daemon=True).start()

    def _on_model_progress(self, fraction: float) -> None:
        self._model_fraction = fraction
        self.catalogProgress.emit()

    def _on_model_done(self, key: str, error: str) -> None:
        self._model_download = ""
        title = asr_models.CATALOG_BY_KEY[key].title
        if error:
            self.toast.emit(f"{title} не скачалась: {error}. Проверьте интернет и попробуйте ещё раз", "error")
        else:
            self._downloaded[key] = True
            self.toast.emit(f"{title} скачана: можно выбрать её и сохранить настройки", "success")
        self.catalogChanged.emit()

    # ---------- модель живого перевода (LT-1 шаг 4) ----------

    def _translation_model_map(self) -> dict[str, object]:
        bundle = MODELS_DIR / TRANSLATION_BUNDLE
        ready = (bundle / "model.onnx").is_file() and (bundle / "tokenizer.model").is_file()
        state = "ready" if ready else "downloading" if self._translation_model_downloading else "missing"
        return {"state": state, "progress": self._translation_model_fraction}

    def _translation_catalog_entry(self) -> dict | None:
        """Запись модели перевода из каталога: сначала кэш удалённого каталога, иначе встроенный."""
        cached: dict[str, object] = {}
        try:
            data = json.loads(model_catalog.cache_path().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cached = data
        except (OSError, ValueError):
            pass
        for document in (cached, model_catalog.builtin_document()):
            section = document.get("translation")
            if isinstance(section, dict):
                entry = parse_catalog(section.get(TRANSLATION_BUNDLE))
                if entry is not None:
                    return entry
        return None

    @Slot()
    @safe_slot
    def downloadTranslationModel(self) -> None:  # noqa: N802
        """«Скачать» у модели перевода: бандл с GitHub по каталогу, установка — с проверкой SHA-256."""
        if self._translation_model_downloading or self._translation_model_map()["state"] == "ready":
            return
        entry = self._translation_catalog_entry()
        if entry is None:
            self.toast.emit("Модель перевода пока не опубликована: загляните позже, когда выйдет обновление", "info")
            return
        self._translation_model_downloading, self._translation_model_fraction = True, 0.0
        self.translationModelChanged.emit()
        url, sha = entry["urls"][0], entry["sha256"]

        def progress(text: str) -> None:
            match = re.search(r"\((\d+)%\)", text)
            if match:
                self._translation_model_progress_in.emit(int(match.group(1)) / 100)

        def work() -> None:
            archive = MODELS_DIR / "translation-bundle.zip"
            try:
                MODELS_DIR.mkdir(parents=True, exist_ok=True)
                installer.download(url, archive, 0, progress, label="модель перевода")
                install_bundle(archive, MODELS_DIR / TRANSLATION_BUNDLE, sha)
                self._translation_model_done_in.emit("")
            except Exception as exc:  # noqa: BLE001 — человеку по-русски, а не английским текстом библиотеки
                log.warning("Модель перевода не скачалась: %s", exc)
                self._translation_model_done_in.emit(str(exc) or "не удалось скачать: проверьте интернет и место на диске")
            finally:
                archive.unlink(missing_ok=True)

        threading.Thread(target=work, name="translation-model-download", daemon=True).start()

    def _on_translation_model_progress(self, fraction: float) -> None:
        self._translation_model_fraction = fraction
        self.translationModelChanged.emit()

    def _on_translation_model_done(self, error: str) -> None:
        self._translation_model_downloading = False
        self._translation_model_fraction = 0.0
        if error:
            self.toast.emit(f"Модель перевода не скачалась: {error}. Проверьте интернет и попробуйте ещё раз", "error")
        else:
            self.toast.emit("Модель перевода скачана: живой перевод готов к работе", "success")
        self.translationModelChanged.emit()

    @Slot(str)
    @safe_slot
    def deleteModel(self, key: str) -> None:  # noqa: N802
        """Корзина у скачанной модели: освобождаем место на диске."""
        entry = asr_models.CATALOG_BY_KEY.get(key)
        if entry is None:
            self.toast.emit("Этой модели больше нет в каталоге: обновите список моделей", "error")
            return
        if key == self.controller.settings.model:
            self.toast.emit("Эта модель сейчас выбрана. Сначала выберите другую и сохраните настройки", "info")
            return
        folder = asr_models.parse(key).local_dir
        freed = model_files.folder_bytes(folder) // model_files.MB if folder.exists() else 0
        shutil.rmtree(folder, ignore_errors=True)
        if folder.exists():  # файлы заняты другим процессом: папка осталась — не врём ни в каталоге, ни в плашке
            self.toast.emit(f"{entry.title} не удалилась: папку с файлами не получилось освободить", "error")
            return
        self._downloaded[key] = False
        self.catalogChanged.emit()
        self.toast.emit(f"{entry.title} удалена" + (f": освобождено {freed} МБ" if freed else ""), "success")
    customTypes = Property(  # noqa: N815
        "QVariantList",
        lambda self: [{"id": key, "label": label, "files": files} for key, label, files in asr_models.CUSTOM_TYPES],
        constant=True,
    )

    @Slot(str, result=str)
    def modelLabel(self, key: str) -> str:  # noqa: N802
        return asr_models.display_name(key)

    @Slot(str, result=bool)
    def isCustomModel(self, key: str) -> bool:  # noqa: N802
        return asr_models.is_custom(key)

    customModelChecked = Signal(bool, str, str)  # noqa: N815 — удалось, сообщение, ключ модели
    _custom_in = Signal(bool, str, str)
    _update_in = Signal(object, str, bool)
    _install_in = Signal(bool, str)

    @Slot(str, str, str, bool)
    @safe_slot
    def checkCustomModel(self, kind: str, reference: str, model_type: str, int8: bool) -> None:  # noqa: N802
        """Проверяет свою модель: находит или скачивает файлы, загружает и прогоняет через неё тишину. Идёт в фоне:
        скачивание бывает долгим, а прогресс виден в кольце загрузки."""
        if self._checking_model:
            return
        self._checking_model = True
        reference = reference.strip().strip('"')

        def work() -> None:
            ok, message, key = False, "", ""
            recognizer = None
            try:
                if kind == "hf":
                    key = asr_models.hf_key(reference, asr_models.INT8 if int8 else None)
                else:
                    key = asr_models.dir_key(model_type or asr_models.AUTO_TYPE, reference)
                ref = asr_models.parse(key)
                recognizer = Recognizer(key, self._status_in.emit)
                recognizer.transcribe(np.zeros(SAMPLE_RATE * 2, dtype=np.float32))  # модель должна не просто загрузиться, но и отработать
                ok, message = True, f"Модель работает: {ref.label}. Нажмите «Сохранить», и она станет основной."
            except (asr_models.ModelError, RecognizerError) as exc:  # уже по-русски, с причиной
                message = str(exc)
            except Exception:  # noqa: BLE001 — причина в журнал, человеку без сырого текста библиотек
                log.exception("Своя модель не прошла проверку")
                message = "Не удалось проверить модель. Подробности в журнале govorilka.log"
            finally:
                del recognizer  # веса освободятся сразу; сборка мусора — в главном потоке (см. _on_custom_checked)
            self._custom_in.emit(ok, message, key if ok else "")

        threading.Thread(target=work, name="check-custom-model", daemon=True).start()

    # ---------- обновления ----------

    updateChanged = Signal()  # noqa: N815
    appVersion = Property(str, lambda self: version.VERSION, constant=True)  # noqa: N815
    updateInfo = Property("QVariantMap", lambda self: self._update_map(), notify=updateChanged)  # noqa: N815
    updateStatus = Property(str, lambda self: self._update_status, notify=updateChanged)  # noqa: N815 — "", checking, latest, error, available
    updateMessage = Property(str, lambda self: self._update_message, notify=updateChanged)  # noqa: N815

    def _update_map(self) -> dict[str, object]:
        info = self._update
        if info is None:
            return {"available": False}
        return {
            "available": True,
            "version": info.version,
            "notes": info.notes,
            "page": info.page_url,
            "hasDownload": bool(info.asset_url),
            "sizeMb": round(info.size / 1_048_576) if info.size else 0,
        }

    def _set_update_state(self, status: str, message: str = "") -> None:
        self._update_status, self._update_message = status, message
        self.updateChanged.emit()

    @Slot()
    @safe_slot
    def checkForUpdates(self) -> None:  # noqa: N802
        """Кнопка «Проверить обновление»."""
        if self._update_status == "checking":
            return
        self._set_update_state("checking", "Проверяю…")
        self.controller.check_for_update(manual=True)

    def _on_update(self, info: object | None, error: str, manual: bool) -> None:
        self._update = info  # type: ignore[assignment]
        if info is not None:
            self._set_update_state("available", f"Доступна версия {info.version}")  # type: ignore[attr-defined]
        elif error:
            if manual:
                self._set_update_state("error", f"Не получилось проверить: {error}. Проверьте интернет и попробуйте ещё раз")
            else:
                self._set_update_state("")
        else:
            self._set_update_state("latest" if manual else "", f"У вас последняя версия: {version.VERSION}" if manual else "")
        if manual and not error and info is None:
            self.toast.emit(f"У вас последняя версия: {version.VERSION}", "success")

    canInstallUpdate = Property(bool, lambda self: installer.can_install(), constant=True)  # noqa: N815
    installError = Property(str, lambda self: self._install_error, notify=updateChanged)  # noqa: N815
    installHint = Property(str, lambda self: self._install_hint(), constant=True)  # noqa: N815
    isTrialBuild = Property(bool, lambda self: version.is_trial_build(), constant=True)  # noqa: N815

    @staticmethod
    def _install_hint() -> str:
        """Почему «Установить» недоступно и что сделать (пусто — доступно или это не Mac)."""
        if installer.can_install() or sys.platform != "darwin" or not installer.FROZEN:
            return ""
        return installer.mac_location_problem(installer.app_bundle())
    installing = Property(bool, lambda self: self._installing, notify=updateChanged)

    @Slot()
    @safe_slot
    def installUpdate(self) -> None:  # noqa: N802
        """«Установить»: скачать новый файл, проверить его и заменить им программу. Говорилка закроется и откроется заново."""
        info = self._update
        if info is None or self._installing:
            return
        if self._summary_busy:
            # установка перезапустит программу: идущие итоги не сохранятся и пропадут молча
            self.toast.emit("Дождитесь конца итогов: после установки Говорилка перезапустится, и незаконченные итоги пропадут", "info")
            return
        if not installer.can_install():
            hint = self._install_hint()
            if hint:  # Mac: запущена из образа или из папки без записи — молча открывать браузер нельзя, человек не поймёт
                self._install_error = hint
                self.updateChanged.emit()
                self.toast.emit(hint, "error")
                return
            self.downloadUpdate()  # из исходников: скачивание браузером, как раньше
            return
        if self.controller.state != AppState.IDLE or self.controller.busy:
            self.toast.emit("Дождитесь конца записи или расшифровки: после установки Говорилка перезапустится", "info")
            return
        self._installing = True
        self._install_error = ""
        self.updateChanged.emit()

        def work() -> None:
            try:
                installer.install(info, self._status_in.emit)
                self._install_in.emit(True, "")
            except installer.InstallError as exc:
                log.warning("Обновление не установлено: %s", exc)
                self._install_in.emit(False, str(exc))
            except Exception:  # noqa: BLE001 — любая причина должна дойти до человека
                log.exception("Сбой установки обновления")
                self._install_in.emit(False, "Не получилось установить обновление: подробности в журнале govorilka.log")

        threading.Thread(target=work, name="install-update", daemon=True).start()

    def _on_install_done(self, ok: bool, message: str) -> None:
        if ok:
            self._set_status("Устанавливаю обновление: Говорилка сейчас перезапустится…")
            self.toast.emit("Обновление скачано и проверено. Говорилка перезапустится сама", "success")
            QTimer.singleShot(700, self.quit)
            return
        self._installing = False
        self._install_error = message
        self._set_status("Готово")
        self.updateChanged.emit()
        self.toast.emit(message, "error")

    @Slot()
    @safe_slot
    def downloadUpdate(self) -> None:  # noqa: N802
        """Скачивание файла новой версии браузером (в «Загрузки»); ссылка идёт на github.com."""
        info = self._update
        if info is None:
            return
        QDesktopServices.openUrl(QUrl(info.asset_url or info.page_url))
        self.toast.emit("Скачиваю новую версию. Закройте Говорилку и запустите скачанный файл", "info")

    @Slot()
    @safe_slot
    def openReleasePage(self) -> None:  # noqa: N802
        if self._update is not None:
            QDesktopServices.openUrl(QUrl(self._update.page_url))

    @Slot()
    @safe_slot
    def reportProblem(self) -> None:  # noqa: N802
        """Форма сообщения об ошибке на GitHub: версия и журнал подставляются сами, человек дописывает суть."""
        report = problem_report(DATA_DIR / "govorilka.log")
        params = urlencode({
            "template": "bug.yml",
            "version": version.VERSION,
            "what-happened": "Что сделали:\n\nЧто ожидали:\n\nЧто получили:\n\n",
            "log": report,
        })
        if QDesktopServices.openUrl(QUrl(f"https://github.com/fedintsevqq/govorilka/issues/new?{params}")):
            self.toast.emit(
                "Форма сообщения открыта на GitHub: журнал уже в поле «Журнал» — допишите, что случилось, и отправьте",
                "info",
            )
        else:
            QGuiApplication.clipboard().setText(report)
            self.toast.emit(
                "Страницу открыть не получилось. Отчёт скопирован в буфер обмена — вставьте его в обсуждения на GitHub",
                "error",
            )

    @Slot()
    @safe_slot
    def skipUpdate(self) -> None:  # noqa: N802
        """«Пропустить эту версию»: пока не выйдет следующая, не предлагаем."""
        if self._update is None:
            return
        self.controller.update_settings(replace(self.controller.settings, skipped_update=self._update.version))
        self._update = None
        self._set_update_state("")
        self.settingsChanged.emit()

    @Slot()
    @safe_slot
    def dismissUpdate(self) -> None:  # noqa: N802
        """«Позже»: плашка прячется до следующего запуска."""
        self._update = None
        self._set_update_state("")

    def _on_custom_checked(self, ok: bool, message: str, key: str) -> None:
        self._checking_model = False
        self._status_in.emit("Готово")
        self.customModelChecked.emit(ok, message, key)

    def _get_ai(self) -> dict[str, str]:
        target = ai.TARGETS[self.controller.ai_target()]
        return {"name": target.name, "short": target.short, "web": bool(target.url), "id": self.controller.ai_target()}

    aiTarget = Property("QVariantMap", _get_ai, notify=settingsChanged)  # noqa: N815 — куда уйдёт разговор
    aiOpenChoices = Property(  # noqa: N815
        "QVariantList",
        lambda self: [
            {"id": "auto", "label": "В приложении, если оно установлено, иначе в браузере"},
            {"id": "browser", "label": "Всегда в браузере"},
        ],
        constant=True,
    )
    aiChoices = Property(  # noqa: N815
        "QVariantList",
        lambda self: [
            {"id": key, "label": label, "short": ai.TARGETS[key].short, "vpn": bool(ai.TARGETS[key].probe)}
            for key, label in ai.CHOICES
        ],
        constant=True,
    )

    autostart = Property(bool, lambda self: self.controller.autostart_enabled(), notify=settingsChanged)
    inputMonitoringMissing = Property(  # noqa: N815
        bool, lambda self: input_monitoring_status() is False, notify=settingsChanged
    )

    # ---------- действия из QML ----------

    @Slot(str)
    @safe_slot
    def toggleRecording(self, title: str = "") -> None:  # noqa: N802
        if self.controller.state == AppState.STARTING:
            self.toast.emit("Подождите, запись запускается: при первом запуске загружается модель", "info")
            return
        if self.controller.state == AppState.IDLE:
            self._meeting_proposed = ""  # новая запись — о встрече спросим заново
            self._protect_for_recording_start()
        self.controller.toggle_recording(title)

    @Slot(str)
    @safe_slot
    def startRecording(self, title: str = "") -> None:  # noqa: N802
        """Только начать (не переключать): кнопка «Начать запись» не должна останавливать уже идущую."""
        if self.controller.state == AppState.IDLE:
            self._meeting_proposed = ""
            self._protect_for_recording_start()
            self.controller.start_recording(title)

    @Slot()
    @safe_slot
    def togglePause(self) -> None:  # noqa: N802
        if self.controller.session is None:
            self.toast.emit("Пауза работает во время записи", "info")
            return
        self.controller.toggle_pause()

    @Slot()
    @safe_slot
    def stopRecording(self) -> None:  # noqa: N802
        self.controller.stop_recording()
        # реплики дописываются ещё пару секунд после стопа — вот ими и проверяем, не шла ли речь о встрече
        QTimer.singleShot(2500, self._maybe_propose_meeting)

    @Slot()
    @safe_slot
    def addMark(self) -> None:  # noqa: N802
        if not self.controller.add_mark():
            self.toast.emit("Отметка ставится во время записи: она помечает важный момент разговора", "info")
            return
        self.toast.emit(f"★ Момент {self._elapsed} отмечен — звёздочка есть в тексте и в файле", "success")

    @Slot(str)
    @safe_slot
    def openFile(self, url: str) -> None:  # noqa: N802
        if url and not self.controller.open_file(to_path(url)):
            self.toast.emit("Сначала остановите запись", "info")

    @Slot()
    @safe_slot
    def cancelFile(self) -> None:  # noqa: N802
        self.controller.cancel_file()

    @Slot()
    @safe_slot
    def sendToAi(self) -> None:  # noqa: N802
        """Проверка доступности зарубежного чата ходит в сеть (до 4 с): делаем её в фоне, окно не замирает."""
        if self._ai_busy:
            return
        self._ai_busy = True
        if ai.TARGETS[self.controller.ai_target()].probe:
            self.toast.emit(f"Проверяю, доступен ли {self.aiTarget['name']}…", "info")

        def work() -> None:
            try:
                result = self.controller.send_to_ai()
            except Exception:  # noqa: BLE001 — сбой не должен оставить кнопку «занятой» навсегда
                log.exception("Не отправил разговор нейросети")
                result = ClaudeResult(False, "Не получилось отправить разговор: подробности в журнале govorilka.log")
            self._ai_in.emit(result)

        threading.Thread(target=work, name="send-to-ai", daemon=True).start()

    def _on_ai_result(self, result: ClaudeResult) -> None:
        self._ai_busy = False
        if result.clipboard:
            QGuiApplication.clipboard().setText(result.clipboard)
        if result.url:
            allow_foreground_handoff()  # браузер должен выйти вперёд, иначе вставлять будет некуда
            QDesktopServices.openUrl(QUrl(result.url))
        if result.target:
            autopaste.start(result.target, on_no_permission=lambda: self.toast.emit(
                "macOS не дал вставить текст: включите Говорилку в Настройки → Конфиденциальность и безопасность → "
                "Универсальный доступ. Пока — нажмите ⌘V в чате, разговор в буфере"
                if sys.platform == "darwin" else
                "Не удалось автоматически вставить разговор в чат: в этой сессии Говорилка не видит окно чата "
                "или для вставки нет утилиты (xdotool/wtype/ydotool). Разговор остался в буфере — нажмите Ctrl+V в чате",
                "error"))
        self.toast.emit(result.message, "success" if result.ok else "error")

    def _storage(self, kind: str) -> str:
        """Где лежат модели и сколько места занято: «~/Library/…/models · 2,3 ГБ»."""
        folder = MODELS_DIR if kind == "asr" else summary.LLM_DIR
        # folder_bytes размер каждого файла берёт под защитой: файл, удалённый посреди подсчёта, — не падение окна
        used = model_files.folder_bytes(folder) if folder.exists() else 0
        shown = str(folder)
        home = str(Path.home())
        if shown.startswith(home):
            shown = "~" + shown[len(home):]
        size = f"{used / 1024**3:.1f} ГБ".replace(".", ",") if used >= 1024**3 else f"{used // 1024**2} МБ"
        return f"{shown} · занято {size}"

    asrStorage = Property(str, lambda self: self._storage("asr"), notify=catalogChanged)  # noqa: N815
    llmStorage = Property(str, lambda self: self._storage("llm"), notify=llmChanged)  # noqa: N815

    @Slot(str)
    @safe_slot
    def openStorage(self, kind: str) -> None:  # noqa: N802
        """«Открыть папку» у моделей: Finder или Проводник на папке, куда они скачиваются."""
        folder = MODELS_DIR if kind == "asr" else summary.LLM_DIR
        folder.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder)))

    @Slot()
    @safe_slot
    def openFolder(self) -> None:  # noqa: N802
        self.controller.open_folder()

    @Slot()
    @safe_slot
    def openTranscript(self) -> None:  # noqa: N802
        if not self.controller.open_transcript():
            self.toast.emit("Транскрипта пока нет", "info")

    calendarChanged = Signal()
    meetingProposal = Signal(str, str, str)  # дата, время, фраза — QML открывает окно встречи

    def _maybe_propose_meeting(self) -> None:
        """В репликах названы дата и время — предложим создать встречу. Один раз на встречу, окно должно быть на виду."""
        if self._window_hidden or self._transcript is None:
            return
        hint = meetings.find_meeting(utterance.text for utterance in self._transcript.utterances)
        if hint is None:
            return
        key = f"{hint.date} {hint.time}"
        if key == self._meeting_proposed:
            return
        self._meeting_proposed = key
        self.meetingProposal.emit(hint.date, hint.time, hint.text)

    @Property("QVariantList", notify=calendarChanged)
    def calendarEvents(self) -> list:  # noqa: N802
        """Все встречи календаря: свои и подключённые, от самой ранней."""
        return [asdict(event) for event in self._calendar.events()]

    @Slot("QVariantMap", result=str)
    def saveEvent(self, data) -> str:  # noqa: N802
        """Сохранить встречу из окна редактора. Пустая строка — всё хорошо, иначе текст для человека."""
        try:
            data = dict(data)
        except (TypeError, ValueError):
            return "Не получилось прочитать встречу. Закройте окно и попробуйте ещё раз"  # английский текст dict() человеку не нужен
        try:
            event = parse_fields(data)
        except ValueError as exc:
            return str(exc)
        except Exception:  # noqa: BLE001 — окно не должно молчать при странных данных
            log.exception("Встречу не разобрали")
            return "Не получилось прочитать встречу. Закройте окно и попробуйте ещё раз"
        old = self._calendar.get(event.uid) if data.get("uid") else None
        if old is not None and not str(data.get("source") or ""):
            # окно не спрашивает, откуда встреча: сохраняем её календарь и адрес на сервере
            event.source, event.calendar, event.href = old.source, old.calendar, old.href
        if old is not None and old.source.startswith("ics:"):
            # чужая встреча по ссылке: правка выглядела бы сохранённой, но при обновлении откатилась бы молча
            return "Это чужой календарь по ссылке: встречу изменит только его владелец при следующем обновлении"
        if data.get("uid") and old is None:
            # окно открывали по старому списку: встреча уже удалена или изменена в другом месте —
            # не воскрешаем её локальной копией
            return "Эта встреча уже удалена или изменена в другом месте. Закройте окно и откройте календарь заново"
        try:
            self._calendar.upsert(event)
        except OSError:
            return "Не получилось сохранить встречу: проверьте место на диске и права на папку данных"
        self.calendarChanged.emit()
        if event.source.startswith("caldav"):
            self._caldav_send(event, "put")  # правка уходит на сервер фоном, адрес без href строится по uid
        return ""

    @Slot(str, result=bool)
    def removeEvent(self, uid: str) -> bool:  # noqa: N802
        """True — встреча удалена. При сбое записи окно остаётся открытым и объясняет причину."""
        event = self._calendar.get(uid)
        if event is None:
            # встреча уже удалена в другом месте: цель достигнута, окну можно закрыться
            self.toast.emit("Эта встреча уже удалена", "info")
            return True
        if event.source.startswith("ics:"):
            # чужая встреча по ссылке воскресла бы при следующем обновлении — удаление честно отклоняем
            self.toast.emit("Это чужой календарь по ссылке: встречу удалит только владелец при следующем обновлении", "error")
            return False
        try:
            deleted = self._calendar.delete(uid)
        except OSError:
            self.toast.emit("Не получилось удалить встречу: проверьте место на диске и права на папку данных", "error")
            return False
        if not deleted:
            return False
        self.calendarChanged.emit()
        if event.source.startswith("caldav"):
            self._caldav_send(event, "delete")
        return True

    feedsChanged = Signal()

    @Property("QVariantList", notify=feedsChanged)
    def calendarFeeds(self) -> list:  # noqa: N802
        """Подключённые ссылки на чужие календари (.ics)."""
        return list(self._feed_urls)

    @Slot(str, result=str)
    def addCalendarFeed(self, url: str) -> str:  # noqa: N802
        """Подключить чужой календарь по ссылке. Пустая строка — хорошо, иначе текст для человека."""
        if not isinstance(url, str):  # не строка из поля ввода — подсказка про ссылку, а не AttributeError
            return "Ссылка должна начинаться с http:// или https://"
        url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            return "Ссылка должна начинаться с http:// или https://"
        if not urlparse(url).netloc:  # «http://» без адреса: событие брать неоткуда
            return "Неверный адрес календаря: укажите адрес целиком, например https://dav.example.com"
        if url in self._feed_urls:
            return "Эта ссылка уже подключена"
        self._feed_urls.append(url)
        try:
            icalfeed.save_feeds(self._feeds_path, self._feed_urls)
        except OSError:  # ссылка в памяти без записи на диск — откатываем, иначе после перезапуска она «пропадёт»
            self._feed_urls.remove(url)
            return "Не получилось сохранить ссылку: проверьте место на диске и права на папку данных"
        self.feedsChanged.emit()
        self._feed_first.add(url)
        self._load_feed(url)
        return ""

    @Slot(str)
    def removeCalendarFeed(self, url: str) -> None:  # noqa: N802
        if url not in self._feed_urls:
            return
        self._feed_urls.remove(url)
        try:
            icalfeed.save_feeds(self._feeds_path, self._feed_urls)
        except OSError:  # не записалось — возвращаем ссылку на место и честно говорим об этом
            self._feed_urls.append(url)
            self.toast.emit("Не получилось отключить календарь: проверьте место на диске и права на папку данных", "error")
            return
        self._feed_first.discard(url)
        self._calendar.replace_calendar(url, [])  # его встречи больше не наши
        self.feedsChanged.emit()
        self.calendarChanged.emit()

    @Slot()
    @safe_slot
    def refreshFeeds(self) -> None:  # noqa: N802
        self._refresh_feeds()

    def _refresh_feeds(self) -> None:
        for url in list(self._feed_urls):
            if url not in self._feed_first:  # первую загрузку уже ждём — вторую параллельно не запускаем
                self._load_feed(url)
        for entry in list(self._caldav):
            if entry["url"] not in self._caldav_first:
                self._load_caldav(entry)

    def _load_feed(self, url: str) -> None:
        def work() -> None:
            error, count = "", 0
            try:
                events = icalfeed.parse_ics(icalfeed.fetch(url), calendar=url)
                self._calendar.replace_calendar(url, events)
                count = len(events)
            except ValueError as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 — фоновая задача не должна ронять приложение
                log.warning("Календарь %s упал: %s", url, exc)
                error = "Не получилось обновить календарь"
            self._feed_done_in.emit(url, error, count)

        threading.Thread(target=work, name="calendar-feed", daemon=True).start()

    def _on_feed_done(self, url: str, error: str, count: int) -> None:
        if url not in self._feed_urls:
            return  # отключили, пока качалось
        self.calendarChanged.emit()
        if url in self._feed_first:
            self._feed_first.discard(url)
            if error:
                # первая загрузка не вышла — ссылку убираем, человек видит причину
                self._feed_urls.remove(url)
                try:
                    icalfeed.save_feeds(self._feeds_path, self._feed_urls)
                except OSError:
                    log.warning("Ссылку %s не удалось убрать из файла после сбоя загрузки", url)
                self.feedsChanged.emit()
                self.toast.emit(error, "error")
            else:
                self.toast.emit(f"Календарь подключён: встреч {count}", "success")
        elif error:
            log.info("Календарь %s не обновился: %s", url, error)  # фоновое обновление — плашками не мучаем

    # ---------- чужие календари с логином (CalDAV): Яндекс, iCloud, Nextcloud ----------

    caldavChanged = Signal()  # noqa: N815

    @Property("QVariantList", notify=caldavChanged)
    def caldavList(self) -> list:  # noqa: N802
        """Подключённые CalDAV-календари: адрес и логин (пароль живёт в хранилище системы)."""
        return [{"url": entry["url"], "user": entry["user"]} for entry in self._caldav]

    def _load_caldav_entries(self) -> list[dict]:
        try:
            raw = json.loads(self._caldav_path.read_text(encoding="utf-8-sig"))  # utf-8-sig: Блокнот добавляет BOM
        except (OSError, ValueError):
            return []
        if not isinstance(raw, list):
            return []  # битый файл (число, объект) не должен ронять запуск программы
        entries = []
        for entry in raw:
            if not isinstance(entry, dict) or not isinstance(entry.get("url"), str):
                continue
            collections = entry.get("collections")
            entries.append({
                "url": entry["url"],
                "user": entry["user"] if isinstance(entry.get("user"), str) else "",
                "collections": [c for c in collections if isinstance(c, dict) and isinstance(c.get("url"), str)]
                if isinstance(collections, list) else [],
            })
        return entries

    def _save_caldav_entries(self) -> None:
        # снимок — под замком: список мог измениться из главного потока, пока фоновый поток писал
        with self._caldav_lock:
            text = json.dumps(list(self._caldav), ensure_ascii=False, indent=1)
        write_atomic(self._caldav_path, text)

    @Slot(str, str, str, result=str)
    def addCaldav(self, url: str, user: str, password: str) -> str:  # noqa: N802
        """Подключить календарь с логином и паролем. Пустая строка — хорошо, иначе текст для человека."""
        if not isinstance(url, str):
            return "Ссылка должна начинаться с http:// или https://"
        url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            return "Ссылка должна начинаться с http:// или https://"
        if not urlparse(url).netloc:  # «http://» без адреса раньше доходил до хранилища паролей
            return "Неверный адрес календаря: укажите адрес целиком, например https://dav.example.com"
        if not isinstance(user, str) or not user.strip():
            return "Нужно указать логин — обычно это ваша почта"
        if not password:
            return "Нужен пароль: в календарях это часто «пароль приложения» из настроек"
        if any(entry["url"] == url for entry in self._caldav):
            return "Этот календарь уже подключён"
        try:
            secrets_store.set_secret(f"caldav:{url}", password)
        except secrets_store.SecretError as exc:  # у хранилища текст по-русски, с ним и показываем
            log.warning("Не сохранил пароль календаря %s в хранилище: %s", url, exc)
            return f"Не получилось сохранить пароль в хранилище системы: {exc}"
        except Exception as exc:  # noqa: BLE001 — хранилище может быть недоступно, говорим об этом по-человечески
            log.warning("Не сохранил пароль календаря %s в хранилище: %s", url, exc)
            return "Не получилось сохранить пароль в хранилище системы: оно недоступно или закрыто"

        entry = {"url": url, "user": user.strip(), "collections": []}
        with self._caldav_lock:
            self._caldav.append(entry)
        try:
            self._save_caldav_entries()
        except OSError:  # не записалось на диск — откатываем всё, включая пароль
            with self._caldav_lock:
                self._caldav.remove(entry)
            try:
                secrets_store.delete_secret(f"caldav:{url}")
            except Exception:  # noqa: BLE001 — откат пароля не должен маскировать объяснение человеку
                log.warning("Не удалось убрать пароль оборвавшегося подключения %s", url)
            return "Не получилось сохранить подключение: проверьте место на диске и права на папку данных"
        self.caldavChanged.emit()
        self._caldav_first.add(url)
        self._load_caldav(entry)
        return ""

    @Slot(str)
    @safe_slot
    def removeCaldav(self, url: str) -> None:  # noqa: N802
        with self._caldav_lock:
            index = next((i for i, item in enumerate(self._caldav) if item["url"] == url), None)
            if index is None:
                return
            entry = self._caldav.pop(index)
        try:
            self._save_caldav_entries()
        except OSError:  # файл не записался — возвращаем подключение на место
            with self._caldav_lock:
                self._caldav.insert(index, entry)
            self.toast.emit("Не получилось отключить календарь: проверьте место на диске и права на папку данных", "error")
            return
        try:
            secrets_store.delete_secret(f"caldav:{url}")
        except Exception:  # noqa: BLE001 — уборка встреч подключения важнее осиротевшего пароля в хранилище
            log.warning("Не удалось убрать пароль календаря %s", url)
        # убираем встречи этого подключения: по известным коллекциям и вообще по его адресам —
        # коллекции могли не успеть записаться, и тогда встречи остались бы призраками
        base = url.rstrip("/")
        calendars = {f"caldav:{item.get('url', '')}" for item in entry.get("collections", [])}
        for event in self._calendar.events():
            collection = event.calendar.removeprefix("caldav:")
            if event.calendar.startswith("caldav:") and (collection == base or collection.startswith(base + "/")):
                calendars.add(event.calendar)
        for calendar in calendars:
            self._calendar.replace_calendar(calendar, [])
        self.caldavChanged.emit()
        self.calendarChanged.emit()

    def _caldav_entry_for(self, collection_url: str) -> dict | None:
        """Какому подключению принадлежит коллекция: точным совпадением или по адресу календаря."""
        for entry in self._caldav:
            if any(item.get("url") == collection_url for item in entry.get("collections", [])):
                return entry
            if collection_url.startswith(entry["url"]):
                return entry
        return None

    def _load_caldav(self, entry: dict) -> None:
        def work() -> None:
            url, error, count = entry["url"], "", 0
            password = secrets_store.get_secret(f"caldav:{url}")
            try:
                collections = caldav.discover(url, entry["user"], password)
                total = 0
                for collection in collections:
                    events = caldav.fetch_events(collection, entry["user"], password)
                    # Серверная копия побеждает локальную с тем же uid (один uid — одна встреча):
                    # задача могла уйти на сервер, но локально остаться локальной после неудачной
                    # отправки — без этого хранилище держало бы две копии до перезапуска
                    fetched = {event.uid for event in events if isinstance(event, CalEvent)}
                    for local in list(self._calendar.events()):
                        if local.calendar == "local" and local.uid in fetched:
                            self._calendar.delete(local.uid)
                    self._calendar.replace_calendar(f"caldav:{collection.url}", events)
                    total += len(events)
                entry["collections"] = [{"url": item.url, "name": item.name} for item in collections]
                self._save_caldav_entries()
                count = total
            except ValueError as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 — фоновая задача не должна ронять приложение
                log.warning("CalDAV %s упал: %s", url, exc)
                error = "Не получилось подключить календарь"
            self._caldav_done_in.emit(url, error, count)

        threading.Thread(target=work, name="caldav-load", daemon=True).start()

    def _on_caldav_done(self, url: str, error: str, count: int) -> None:
        if not any(entry["url"] == url for entry in self._caldav):
            return  # отключили, пока грузилось
        self.calendarChanged.emit()
        if url in self._caldav_first:
            self._caldav_first.discard(url)
            if error:
                self.removeCaldav(url)  # первая загрузка не вышла — убираем, человек видит причину
                self.toast.emit(error, "error")
            else:
                self.toast.emit(f"Календарь подключён: встреч {count}", "success")
        elif error:
            log.info("CalDAV %s не обновился: %s", url, error)  # фоновое обновление — плашками не мучаем

    def _on_caldav_note(self, text: str) -> None:
        self.toast.emit(text, "error")

    def _on_caldav_resync(self, calendar: str) -> None:
        """Правка на сервер не ушла, а локально уже применена: перечитываем календарь с сервера,
        чтобы Говорилка не показывала расхождение с ним, а потом молча не откатывала правку при обновлении."""
        entry = self._caldav_entry_for(calendar.removeprefix("caldav:"))
        if entry is not None:
            self._load_caldav(entry)

    def _caldav_send(self, event: CalEvent, method: str) -> None:
        """Правка или удаление встречи уходит на сервер фоном; не вышло — человек узнает из плашки."""
        entry = self._caldav_entry_for(event.calendar.removeprefix("caldav:"))
        if entry is None:
            # календарь отключили после записи правки: молчание означало бы потерю правки при следующем обновлении
            self._caldav_note_in.emit("Правка не ушла в календарь: он больше не подключён" if method == "put"
                                      else "Удаление не ушло в календарь: он больше не подключён")
            self._caldav_resync_in.emit(event.calendar)
            return
        password = secrets_store.get_secret(f"caldav:{entry['url']}")

        def work() -> None:
            try:
                if method == "put":
                    caldav.put_event(event, entry["user"], password)
                elif event.href:
                    caldav.delete_event(event, entry["user"], password)
                else:  # адреса у события нет: серверный файл строится по uid в его календаре
                    caldav.delete_event(event, entry["user"], password,
                                        calendar_url=event.calendar.removeprefix("caldav:"))
            except ValueError as exc:
                self._caldav_note_in.emit("Правка не ушла в календарь: " + str(exc) if method == "put"
                                          else "Удаление не ушло в календарь: " + str(exc))
                self._caldav_resync_in.emit(event.calendar)  # локальная копия уже изменена — вернём её к серверной
            except Exception as exc:  # noqa: BLE001
                log.warning("CalDAV отправка не удалась: %s", exc)
                self._caldav_note_in.emit("Правка не ушла в календарь: сервер не ответил" if method == "put"
                                          else "Удаление не ушло в календарь: сервер не ответил")
                self._caldav_resync_in.emit(event.calendar)

        threading.Thread(target=work, name="caldav-send", daemon=True).start()

    @Slot(result="QVariantList")
    @safe_slot
    def glossaryPairs(self) -> list:  # noqa: N802
        """Пары личного словаря: как слышится → как правильно."""
        return [{"variant": variant, "canonical": canonical} for variant, canonical in self.controller.glossary_pairs()]

    @Slot(str, str)
    @safe_slot
    def addGlossaryPair(self, variant: str, canonical: str) -> None:  # noqa: N802
        if self.controller.glossary_add(variant, canonical):
            self.toast.emit("Записал в словарь", "info")
        else:  # пара после чистки оказалась пустой (например, вариант из одних запятых)
            self.toast.emit("Не записал в словарь: проверьте поля", "error")

    @Slot(str)
    @safe_slot
    def removeGlossaryPair(self, variant: str) -> None:  # noqa: N802
        if self.controller.glossary_remove(variant):
            self.toast.emit("Убрал из словаря", "info")
        else:
            self.toast.emit("Не удалось убрать слово из словаря", "error")

    @Property("QVariantList", notify=searchResultsChanged)
    def searchResults(self) -> list:  # noqa: N802
        return self._search_results

    searching = Property(bool, lambda self: self._searching, notify=searchingChanged)  # noqa: N815

    @Property("QVariantMap", notify=memoryAnswerChanged)
    def memoryAnswer(self) -> dict:  # noqa: N802
        return self._memory_answer

    memoryAsking = Property(bool, lambda self: self._memory_asking, notify=memoryAskingChanged)  # noqa: N815

    @Slot(str)
    @safe_slot
    def askMemory(self, question: str) -> None:  # noqa: N802
        """Вопрос по памяти прошлых созвонов (волна 4, Q4) — в фоне: выдержки архива читает и модель отвечает.

        Ответ приходит в memoryAnswer ({answer, sources}); устаревшие ответы выбрасываем по поколению,
        как в обычном поиске. Ошибки модели — тостом, а не тишиной.
        """
        self._memory_generation += 1
        generation = self._memory_generation
        self._memory_asking = True
        self.memoryAskingChanged.emit()

        def work() -> None:
            try:
                # устаревший вопрос (следующий уже задан или память очистили) отменяем по поколению:
                # иначе он дорабатывает синк индекса и ответ модели вхолостую, занимая локальную модель
                result = self.controller.memory_ask(
                    question.strip() if isinstance(question, str) else "", lambda _text: None,
                    cancelled=lambda: generation != self._memory_generation)
                payload = {
                    "answer": result.answer,
                    "sources": [
                        {"file": str(match.file), "title": match.title, "when": match.when,
                         "stamp": match.stamp, "speaker": match.speaker, "text": match.text}
                        for match in result.sources
                    ],
                }
                self._memory_in.emit(generation, payload, "")
            except summary.SummaryError as exc:
                self._memory_in.emit(generation, {"answer": "", "sources": []}, str(exc))
            except Exception:  # noqa: BLE001 — человек должен узнать, что память не ответила
                log.exception("Память созвонов не ответила")
                self._memory_in.emit(generation, {"answer": "", "sources": []},
                                     "Память не смогла ответить: подробности в журнале govorilka.log")

        threading.Thread(target=work, name="memory-ask", daemon=True).start()

    def _on_memory_done(self, generation: int, payload: object, error: str) -> None:
        if generation != self._memory_generation:
            return  # ответ на вопрос, который человек уже сменил, — не показываем
        self._memory_asking = False
        self.memoryAskingChanged.emit()
        if error:
            self.toast.emit(error, "error")
            return
        self._memory_answer = payload if isinstance(payload, dict) else {"answer": "", "sources": []}  # type: ignore[assignment]
        self.memoryAnswerChanged.emit()

    @Slot()
    @safe_slot
    def clearMemory(self) -> None:  # noqa: N802
        """Сбросить ответ памяти (поле поиска очистили) — и запоздалый ответ не вернёт старое."""
        self._memory_generation += 1
        self._memory_asking = False
        self.memoryAskingChanged.emit()
        self._memory_answer = {"answer": "", "sources": []}
        self.memoryAnswerChanged.emit()

    # ---------- голосовой ассистент Vox (волна 2, Q5) ----------

    def _vox_state(self) -> str:
        return "working" if self._vox_working else "listening" if self._vox_listening else ""

    voxState = Property(str, _vox_state, notify=voxChanged)  # noqa: N815
    voxAnswer = Property(str, lambda self: self._vox_answer, notify=voxChanged)  # noqa: N815

    @Slot()
    @safe_slot
    def toggleVox(self) -> None:  # noqa: N802
        """Кнопка «Вокс»: нажать — слушать команду, нажать ещё раз — выполнить сказанное.

        Захват тот же, что у диктовки (start_dictation/stop_dictation); распознанный текст
        приходит обычным путём, но уходит не в буфер обмена, а команде контроллера.
        """
        if self._vox_working:
            self.toast.emit("Вокс ещё выполняет предыдущую команду", "notice")
            return
        if self._vox_listening:
            self._vox_expect = True  # фаза "" придёт раньше текста — не сбрасывать ожидание
            self.controller.stop_dictation()
            return
        self._vox_answer = ""
        self._vox_listening = True
        self._vox_from_wake = False  # слушание подняла кнопка, не wake-word
        self.controller.start_dictation()
        self.voxChanged.emit()
        QTimer.singleShot(1500, self._vox_still_absent)

    def _vox_still_absent(self) -> None:
        """Захват не стартовал (Говорилка занята) — фаза диктовки так и осталась пустой."""
        if self._vox_listening and not self._vox_expect and not self._dictation_phase:
            self._vox_listening = False
            self._vox_answer = "Не могу сейчас слушать: Говорилка занята другой работой."
            self.voxChanged.emit()

    def _run_vox(self, text: str) -> None:
        self._vox_generation += 1
        generation = self._vox_generation
        self._vox_working = True
        self.voxChanged.emit()

        def work() -> None:
            try:
                answer = self.controller.vox_command(text, lambda _status: None)
            except Exception:  # noqa: BLE001 — команда не удалась, человек должен услышать причину
                log.exception("Команда Vox не выполнилась")
                answer = "Команда не выполнилась: подробности в журнале govorilka.log"
            self._vox_in.emit(generation, answer if isinstance(answer, str) else "")

        threading.Thread(target=work, name="vox-command", daemon=True).start()

    def _on_vox_done(self, generation: int, answer: str) -> None:
        if generation != self._vox_generation:
            return  # ответ на команду, которую человек уже сменил, — не показываем
        self._vox_working = False
        self._vox_answer = answer
        self.voxChanged.emit()
        spoken = self._speak_vox(answer)
        if self._window_hidden and not spoken and answer.strip():
            # окно спрятано в трей, а голосом ответ не прозвучал (голос Piper не скачан) —
            # карточку никто не увидит: без уведомления команда выполнилась бы молча
            text = answer.strip()
            if len(text) > 250:
                text = text[:249] + "…"
            self.trayNotice.emit("Вокс", text)

    def _on_wake_word(self) -> None:
        """Wake-word «Вокс» услышан в простое: карточка Vox показывает, что команда ожидается."""
        if self._vox_working or self._vox_listening or self._dictation_phase:
            return
        if self.controller.state != AppState.IDLE or getattr(self.controller, "session", None) is not None:
            return  # запись уже идёт или ещё стартует: слово долетело на грани перехода — команду не начинаем
        self._vox_answer = "Слушаю команду…"
        self._vox_listening = True
        self._vox_from_wake = True
        self.voxChanged.emit()

    def _on_wake_command(self, text: str) -> None:
        """Фраза после wake-слова — команда: тот же путь, что у кнопки «Вокс» (парсер снимет wake-токен)."""
        if not self._vox_listening or self._vox_working:
            return
        from_wake = self._vox_from_wake
        self._vox_listening = False
        self._vox_from_wake = False
        self._vox_expect = False  # кнопка могла быть нажата поверх wake-слушания — ожидание больше не нужно
        if from_wake and self._dictation_phase:
            # диктовка успела начаться раньше команды: речь заберёт она, команду не выполняем
            if self._vox_answer == "Слушаю команду…":
                self._vox_answer = ""
            self.voxChanged.emit()
            return
        self._run_vox(text if isinstance(text, str) else "")

    def _on_wake_expired(self) -> None:
        """Wake-скан остановлен или команда не пришла вовремя: гасим карточку, поднятую wake-словом.

        Только wake-слушание (_vox_from_wake): кнопочное слушание живёт через диктовку, и останов
        wake-скана из-за её старта его гасить не должен. А wake-слушание гасим и посреди диктовки —
        иначе её текст уйдёт команде Vox вместо вставки (аудит D-01).
        """
        if self._vox_listening and self._vox_from_wake and not self._vox_working:
            self._vox_listening = False
            self._vox_from_wake = False
            self._vox_expect = False
            if self._vox_answer == "Слушаю команду…":
                self._vox_answer = ""
            self.voxChanged.emit()

    def _speak_vox(self, text: str) -> bool:
        """Ответ Vox — голосом, если голос Piper уже скачан (качать ради ответа молча не будем).

        True — ответ действительно ушёл в озвучку: вызывающему важно знать, прозвучит ли он вообще."""
        if not text.strip():
            return False
        voice = self.controller.settings.assistant_voice_id or "dmitri"
        try:
            folder = tts.voice_dir(voice)
            name = tts.VOICES[voice]["name"]
            if not (folder / f"{name}.onnx").exists() or not (folder / f"{name}.onnx.json").exists():
                return False
        except Exception:  # noqa: BLE001 — нет голоса, ответ всё равно увидит окно
            return False
        tts.speak_async(text, voice, on_error=lambda _error: None)
        return True

    @Slot()
    @safe_slot
    def clearVox(self) -> None:  # noqa: N802
        """Скрыть карточку ответа Vox (запоздалый ответ старое не вернёт)."""
        self._vox_generation += 1
        self._vox_answer = ""
        self.voxChanged.emit()

    # ---------- бриф перед созвоном (волна 2, Q4) ----------

    briefText = Property(str, lambda self: self._brief_text, notify=briefChanged)  # noqa: N815
    briefBusy = Property(bool, lambda self: self._brief_busy, notify=briefChanged)  # noqa: N815
    briefSources = Property("QVariantList", lambda self: self._brief_sources, notify=briefChanged)  # noqa: N815

    @Slot(str)
    @safe_slot
    def makeBrief(self, uid: str) -> None:  # noqa: N802
        """Бриф перед встречей: договорённости и задачи с её людьми из прошлых созвонов — в фоне.

        Модель та же, что у памяти (облако по ключу или локальная); ответ приходит в briefText
        с источниками briefSources, устаревшие ответы выбрасываем по поколению.
        """
        if self._brief_busy:
            self.toast.emit("Бриф ещё собирается", "notice")
            return
        event = self._calendar.get(uid) if isinstance(uid, str) else None
        if event is None:
            self.toast.emit("Встреча не нашлась — откройте календарь заново", "error")
            return
        self._brief_generation += 1
        generation = self._brief_generation
        self._brief_busy = True
        self.briefChanged.emit()

        def work() -> None:
            try:
                result = self.controller.call_brief(event.title, event.notes, event.start, lambda _text: None)
                payload = {
                    "text": result.text,
                    "sources": [
                        {"file": str(match.file), "title": match.title, "when": match.when,
                         "stamp": match.stamp, "speaker": match.speaker, "text": match.text}
                        for match in result.sources
                    ],
                }
                self._brief_in.emit(generation, payload, "")
            except summary.SummaryError as exc:
                self._brief_in.emit(generation, {"text": "", "sources": []}, str(exc))
            except Exception:  # noqa: BLE001 — человек должен узнать, что бриф не собрался
                log.exception("Бриф перед созвоном не собрался")
                self._brief_in.emit(generation, {"text": "", "sources": []},
                                    "Бриф не собрался: подробности в журнале govorilka.log")

        threading.Thread(target=work, name="call-brief", daemon=True).start()

    def _on_brief_done(self, generation: int, payload: object, error: str) -> None:
        if generation != self._brief_generation:
            return
        self._brief_busy = False
        if error:
            self.briefChanged.emit()
            self.toast.emit(error, "error")
            return
        data = payload if isinstance(payload, dict) else {}
        self._brief_text = data.get("text", "") if isinstance(data.get("text", ""), str) else ""
        self._brief_sources = data.get("sources", []) if isinstance(data.get("sources", []), list) else []
        self.briefChanged.emit()

    @Slot()
    @safe_slot
    def clearBrief(self) -> None:  # noqa: N802
        """Скрыть карточку брифа (запоздалый ответ старое не вернёт)."""
        self._brief_generation += 1
        self._brief_text = ""
        self._brief_sources = []
        self.briefChanged.emit()

    @Slot(str, str, int, str)
    @safe_slot
    def runSearch(self, query: str, speaker: str = "", days: int = 0, kind: str = "") -> None:  # noqa: N802
        """Умный поиск по прошлым созвонам — в фоне: чтение всего архива не должно вешать окно.

        Результат приходит в searchResults; ответы на запросы, которые человек уже сменил, выбрасываем.
        """
        self._search_generation += 1
        generation = self._search_generation
        self._searching = True
        self.searchingChanged.emit()

        def work() -> None:
            try:
                results = [
                    {
                        "file": str(match.file),
                        "title": match.title,
                        "when": match.when,
                        "stamp": match.stamp,
                        "speaker": match.speaker,
                        "text": match.text,
                        "translation": match.translation,
                        "tags": list(match.tags),
                    }
                    for match in self.controller.search_calls(
                        query.strip(), speaker=speaker.strip(), days=days,
                        kind=kind.strip().lower() if isinstance(kind, str) else "")
                ]
                self._search_in.emit(generation, results, "")
            except Exception:  # noqa: BLE001 — человек должен узнать, что поиск не случился
                log.exception("Поиск не выполнился")
                self._search_in.emit(generation, [], "Не получилось выполнить поиск: подробности в журнале govorilka.log")

        threading.Thread(target=work, name="search-calls", daemon=True).start()

    def _on_search_done(self, generation: int, results: object, error: str) -> None:
        if generation != self._search_generation:
            return  # ответ на запрос, который человек уже сменил, — не показываем
        self._searching = False
        self.searchingChanged.emit()
        if error:
            self.toast.emit(error, "error")
            return
        self._search_results = results  # type: ignore[assignment]
        self.searchResultsChanged.emit()

    @Slot()
    @safe_slot
    def clearSearchResults(self) -> None:  # noqa: N802
        self._search_generation += 1  # поздний ответ фонового поиска не вернёт старое
        self._searching = False
        self.searchingChanged.emit()
        self._search_results = []
        self.searchResultsChanged.emit()

    @Slot(str)
    @safe_slot
    def openCallFile(self, file: str) -> None:  # noqa: N802
        """Клик по строке поиска: открыть файл этого созвона."""
        try:
            found = self.controller.open_call(file)
        except Exception:  # noqa: BLE001 — программа по умолчанию могла не запуститься (нет xdg-open и т.п.)
            log.exception("Файл созвона не открылся")
            self.toast.emit("Не получилось открыть файл созвона", "error")
            return
        if not found:
            self.toast.emit("Файл созвона не нашёлся", "error")

    @Slot(int, int, int, int)
    @safe_slot
    def copySelection(self, start_row: int, start_pos: int, end_row: int, end_pos: int) -> None:  # noqa: N802
        """Ctrl+C (⌘C) или «Копировать» в ленте: выделенный мышью текст в буфер обмена."""
        text = self._model.selection_text(start_row, start_pos, end_row, end_pos)
        if text:
            QGuiApplication.clipboard().setText(text)

    @Slot()
    @safe_slot
    def copyTranscript(self) -> None:  # noqa: N802
        text = self.controller.plain_text()
        if not text:
            self.toast.emit("Пока нечего копировать", "info")
            return
        QGuiApplication.clipboard().setText(text)
        self.toast.emit("Транскрипт скопирован", "success")

    @Slot(str)
    @safe_slot
    @Slot(str, str)
    def saveAs(self, url: str, name_filter: str = "") -> None:  # noqa: N802
        try:
            path = to_path(url)
            chosen = name_filter.lower() if isinstance(name_filter, str) else ""
            if "*.pdf" in chosen:  # волна 3 (Q6): PDF рендерит Qt (QPdfWriter) из markdown контроллера
                suffix, obsidian, pdf = ".pdf", False, True
            elif "docx" in chosen:
                suffix, obsidian, pdf = ".docx", False, False
            elif "*.zip" in chosen:  # пакет созвона: собирает контроллер по расширению
                suffix, obsidian, pdf = ".zip", False, False
            elif "*.srt" in chosen:  # этап 3: субтитры SubRip — контроллер по расширению
                suffix, obsidian, pdf = ".srt", False, False
            elif "*.vtt" in chosen:  # этап 3: субтитры WebVTT
                suffix, obsidian, pdf = ".vtt", False, False
            elif "*.txt" in chosen:
                suffix, obsidian, pdf = ".txt", False, False
            elif "obsidian" in chosen or "notion" in chosen:  # Markdown для баз знаний: тот же .md, другая начинка
                suffix, obsidian, pdf = ".md", True, False
            else:
                suffix, obsidian, pdf = ".md", False, False
            if path.suffix.lower() != suffix:  # выбран формат — расширение ему и следует, даже если диалог дописал другое
                path = path.with_suffix(suffix)
            if pdf:
                from govorilka.qt import pdf_export  # лениво: QPdfWriter нужен только здесь, а не всему окну при старте

                pdf_export.write_pdf(path, self.controller.markdown_for_export())
                self.toast.emit(f"Сохранено: {path}", "success")
            elif obsidian:  # обычный save_as один аргумент: obsidian-вариант просим явно
                self.toast.emit(self.controller.save_as(path, obsidian=True), "success")
            else:
                self.toast.emit(self.controller.save_as(path), "success")
        except ValueError as exc:  # наши тексты по-русски («Пока нечего сохранять»)
            self.toast.emit(f"Не сохранил: {exc}", "error")
        except OSError as exc:  # английский errno ОС — только в журнал
            log.warning("Не сохранил файл %s: %s", path, exc)
            self.toast.emit("Не сохранил: проверьте место на диске и что папка доступна для записи", "error")

    @Slot("QVariantMap", bool)
    @safe_slot
    def applySettings(self, data: dict[str, object], autostart_on: bool) -> None:  # noqa: N802
        settings = map_to_settings(self.controller.settings, data)
        problems = self.controller.update_settings(settings, autostart_on)
        self.settingsChanged.emit()
        for problem in problems:
            self.toast.emit(problem, "error")
        if not problems:
            self.toast.emit("Настройки сохранены", "success")

    @Slot(str, "QVariant")
    @safe_slot
    def setOption(self, name: str, value: object) -> None:  # noqa: N802
        """Быстрые переключатели в главном окне: микрофон, звук компьютера, эхо, голоса."""
        settings = map_to_settings(self.controller.settings, {name: value})
        for problem in self.controller.update_settings(settings):
            self.toast.emit(problem, "error")
        self.settingsChanged.emit()

    @Slot(str)
    @safe_slot
    def resetPermission(self, service: str) -> None:  # noqa: N802
        failure = self.controller.reset_permission(service)
        if failure:
            self.toast.emit(f"Не получилось сбросить разрешение: {failure}", "error")
            return
        self.toast.emit("Готово. Откройте Говорилку заново и разрешите доступ.", "success")
        QTimer.singleShot(1500, QGuiApplication.quit)

    @Slot(int, str, result=bool)
    @safe_slot
    def editMark(self, row: int, text: str) -> bool:  # noqa: N802
        """Подписать отметку своими словами. Пустой текст возвращает прежнюю подпись «Отметка».

        True — лист можно закрывать; False — отметка уже ушла, лист остаётся и контроллер уже всё объяснил."""
        item = self._mark_at(row)
        if item is None:
            return False
        changed, saved = self.controller.edit_mark(item, text.strip() or "Отметка")
        if changed:
            self._refresh()  # сразу: следующая правка должна видеть уже новую строку, а не прежнюю
            if saved:  # не записалось в файл — ошибку уже показал контроллер, вторым тостом не врём
                self.toast.emit("Отметка обновлена, в файле тоже", "success")
        else:
            self._refresh()
        return changed

    @Slot(int, result=bool)
    @safe_slot
    def deleteMark(self, row: int) -> bool:  # noqa: N802
        item = self._mark_at(row)
        if item is None:
            return False
        changed, saved = self.controller.edit_mark(item, None)
        if changed:
            self._refresh()
            if saved:
                self.toast.emit("Отметка убрана", "success")
        else:
            self._refresh()
        return changed

    @Slot(int, str, result=bool)
    @safe_slot
    def editSpeech(self, row: int, text: str) -> bool:  # noqa: N802
        """Поправить реплику вручную: текст меняется в ленте и в файле транскрипта.

        True — лист можно закрывать; False — пустой текст или реплика уже изменилась (лист остаётся)."""
        rows = self._model.rows
        if not 0 <= row < len(rows) or rows[row].kind == "partial":
            return False
        text = text.strip()
        if not text:
            self.toast.emit("Пустой текст не сохранить", "error")
            return False
        old_text = rows[row].text  # до правки: по диффу учим словарь, как учит fixWord (волна 3, Q6)
        changed, saved = self.controller.edit_utterance(rows[row].key, text)
        if changed:
            self._refresh()
            if saved:  # не записалось в файл — ошибку уже показал контроллер, вторым тостом не врём
                self.toast.emit("Реплика обновлена, в файле тоже", "success")
                for heard, fixed in self.controller.word_fix_pairs(old_text, text):
                    if self.controller.remember_word_fix(heard, fixed):
                        self.toast.emit(f"«{heard}» → «{fixed}» — запомнил в словаре написаний", "success")
        else:  # реплика уже изменилась: контроллер объяснил причину, окно покажет актуальную
            self._refresh()
        return changed

    # ---------- подсветка неуверенных мест ----------

    @Slot(int, int, result="QVariantMap")
    @safe_slot
    def wordInfo(self, row: int, pos: int) -> dict:  # noqa: N802
        """Слово в позиции клика и замены из словаря: что показать в подсказке по сомнительному месту."""
        rows = self._model.rows
        if not 0 <= row < len(rows) or rows[row].kind != "speech":
            return {}
        text = rows[row].text
        hit = next(((s, e, w) for s, e, w in confidence.word_spans(text) if s <= pos < e), None)
        if hit is None:
            return {}
        start, end, word = hit
        mark = next((m for m in rows[row].marks if m["start"] <= pos < m["end"]), None)
        suggestions = []
        own = self.controller.word_fix_suggestion(word)  # прошлая своя правка — раньше словарной
        if own and own != word:
            suggestions.append(own)
        fix = words.correction(word)
        if fix and fix != word and fix not in suggestions:
            suggestions.append(fix)
        for cand in words.candidates(word):
            if cand != word and cand not in suggestions:
                suggestions.append(cand)
        return {"word": word, "start": start, "end": end, "suggestions": suggestions,
                "reason": mark["reason"] if mark else ""}

    @Slot(int, int, int, str)
    @safe_slot
    def fixWord(self, row: int, start: int, end: int, word: str) -> None:  # noqa: N802
        """Заменить слово в реплике: правка уходит и в файл транскрипта, а после второй правки
        того же слова — и в словарь написаний («Свои пары Говорилка запоминает и сама — когда вы правите слово дважды»)."""
        rows = self._model.rows
        if not 0 <= row < len(rows) or rows[row].kind != "speech":
            return
        text = rows[row].text
        if not (0 <= start < end <= len(text)):
            return
        old_word = text[start:end]
        if old_word == word:
            return
        changed, saved = self.controller.edit_utterance(rows[row].key, text[:start] + word + text[end:])
        if not changed:  # реплика уже изменилась: контроллер объяснил причину, окно покажет актуальную
            self._refresh()
            return
        if changed:
            self._refresh()
            if not saved:  # в файл правка не легла: словарь по ней не учим и успехом не хвастаемся
                return
            # правит дважды — пара осела в словаре написаний (счётчик общий с правкой реплики целиком)
            if self.controller.remember_word_fix(old_word, word):
                self.toast.emit(f"«{old_word}» → «{word}» — запомнил в словаре написаний", "success")
            else:
                self.toast.emit(f"«{old_word}» → «{word}»", "success")

    def _mark_at(self, row: int) -> object | None:
        rows = self._model.rows
        if not 0 <= row < len(rows) or rows[row].kind != "mark":
            return None
        return rows[row].key

    @Slot(str, str, result=bool)
    @safe_slot
    def renameSpeaker(self, voice_id: str, name: str) -> bool:  # noqa: N802
        """Подписать говорящего именем: во всех его репликах и, если включена память голосов, навсегда.

        True — лист можно закрывать (имя встало или уже стояло); False — говорящего уже нет."""
        if not name.strip():
            return False
        changed, saved = self.controller.rename_speaker(voice_id, name)
        self._schedule_refresh()
        self.settingsChanged.emit()
        if changed and saved:  # не записалось в файл — ошибку уже показал контроллер, счётчик не врём
            self.toast.emit(f"«{name.strip()}»: подписано реплик — {changed}", "success")
        transcript = self.controller.transcript
        already = transcript is not None and transcript.display_name(voice_id) == name.strip()
        return changed > 0 or already

    @Slot()
    @safe_slot
    def forgetVoices(self) -> None:  # noqa: N802
        count = self.controller.forget_voices()
        self.settingsChanged.emit()
        self.toast.emit(f"Забыл голосов: {count}" if count else "Память голосов и так пуста", "success" if count else "info")

    knownVoices = Property(int, lambda self: len(self.controller.known_voices()), notify=settingsChanged)  # noqa: N815

    @Slot(bool)
    @safe_slot
    def setTourActive(self, on: bool) -> None:  # noqa: N802
        """Тренировка в инструкции: клавиша всегда открывает меню, а выбор в нём ничего не запускает."""
        self._tour_active = on

    @Slot()
    @safe_slot
    def finishTour(self) -> None:  # noqa: N802
        self._tour_active = False
        if not self.controller.settings.tour_done:
            self.controller.update_settings(map_to_settings(self.controller.settings, {"tour_done": True}))
            self.settingsChanged.emit()

    accessChanged = Signal()  # noqa: N815

    def _get_access(self) -> list[dict[str, object]]:
        if sys.platform != "darwin":
            return []
        if self._access_status is None:  # спрашиваем macOS один раз на обновление, а не на каждую привязку в окне
            self._access_status = permissions.access_status()
        status = self._access_status
        # Статус строкой, а не True/False/None: None внутри списка для QML PySide превращает в обёртку Python-объекта,
        # и на macOS чтение такой строки из QML портило память — окно настроек падало через пару секунд
        return [
            {"id": key, "pane": pane, "label": label, "hint": hint, "state": access_state(status.get(key))}
            for key, pane, label, hint in permissions.ACCESS_ROWS
        ]

    access = Property("QVariantList", _get_access, notify=accessChanged)
    accessAvailable = Property(bool, lambda self: sys.platform == "darwin", constant=True)  # noqa: N815

    @Slot()
    @safe_slot
    def refreshAccess(self) -> None:  # noqa: N802
        """Таймер в окне: статус изменился — перерисовать строки. Не изменился — не трогать (строки не пересоздаются)."""
        if sys.platform != "darwin":
            return
        fresh = permissions.access_status()
        if fresh == self._access_status:
            return
        self._access_status = fresh
        self.accessChanged.emit()

    liveFlags = Property(str, lambda self: os.environ.get("GOVORILKA_LIVE_FLAGS", ""), constant=True)  # noqa: N815 — поиск сбоев в CI

    _access_done = Signal(str)

    @Slot(str)
    @safe_slot
    def requestAccess(self, key: str) -> None:  # noqa: N802
        """Кнопка «Разрешить»: показать системный запрос (если macOS ещё не спрашивала), затем, если доступа так и нет,
        открыть нужный раздел настроек. Запрос ждёт ответа человека, поэтому идёт в фоне."""
        if key not in {row[0] for row in permissions.ACCESS_ROWS} or key in self._access_busy:
            return  # неизвестная служба или запрос уже идёт (двойной щелчок)
        self._access_busy.add(key)
        first = key not in self._access_asked
        self._access_asked.add(key)
        # Запись экрана и мониторинг ввода macOS спрашивает один раз за всю жизнь программы: после отказа своего
        # запроса уже не будет, и без раздела настроек кнопка «Разрешить» выглядела бы сломанной
        refused_before = permissions.access_status().get(key) is False

        if refused_before and key in ("screen", "input"):
            token = f"open:{key}"
        else:
            token = key if first else f"open:{key}"
        if key not in ("microphone", "automation"):
            # Запросы экрана, клавиатуры и универсального доступа — вызовы macOS внутри программы: только из главного
            # потока (из фонового они шли одновременно с опросом клавиш и роняли программу). Они не ждут ответа.
            if first and not refused_before:
                permissions.request(key)
            QTimer.singleShot(0, lambda: self._on_access_done(token))
            return

        def work() -> None:  # микрофон и автоматизация ждут ответа человека: через отдельные программы, в фоне
            if first:
                permissions.request(key)
            self._access_done.emit(token)

        threading.Thread(target=work, name=f"access-{key}", daemon=True).start()

    def _on_access_done(self, token: str) -> None:
        key = token.removeprefix("open:")
        self._access_busy.discard(key)
        self._access_status = None  # человек мог только что выдать доступ: перечитать
        self.accessChanged.emit()
        status = permissions.access_status().get(key)
        # первый щелчок только показывает системный запрос (раздел настроек поверх него мешал бы ответить);
        # второй, или первый после отказа, открывает нужный раздел
        if status is not True and (token.startswith("open:") or status is False and key in ("microphone", "automation")):
            pane = next(row[1] for row in permissions.ACCESS_ROWS if row[0] == key)
            QDesktopServices.openUrl(QUrl(permissions.privacy_link(pane)))

    @Slot(str)
    @safe_slot
    def openPrivacy(self, pane: str) -> None:  # noqa: N802
        """Открывает нужный раздел «Конфиденциальность и безопасность»: человеку не надо искать его самому."""
        if pane in {p for _k, p, *_ in permissions.ACCESS_ROWS}:
            QDesktopServices.openUrl(QUrl(permissions.privacy_link(pane)))

    @Slot()
    @safe_slot
    def resetAllPermissions(self) -> None:  # noqa: N802
        """Для переустановки: macOS помнит прежнюю копию. Сбрасываем всё, закрываемся, при новом запуске система спросит заново."""
        if not permissions.can_reset():
            self.toast.emit("Сброс разрешений работает только в установленном приложении на Mac", "info")
            return
        problems = permissions.reset_all()
        if problems:
            self.toast.emit("Не всё получилось сбросить: " + "; ".join(problems), "error")
            return
        self.toast.emit("Разрешения сброшены, Говорилка закроется. Откройте её снова: система спросит о каждом доступе", "success")
        QTimer.singleShot(1800, self.quit)

    quittingChanged = Signal()  # noqa: N815
    quitting = Property(bool, lambda self: self._quitting, notify=quittingChanged)

    def begin_quit(self) -> None:
        """Cmd+Q и «Выйти» в Dock: закрытие окна в этот момент должно завершить программу, а не спрятать окно в трей."""
        self._quitting = True
        self.quittingChanged.emit()
        QTimer.singleShot(1500, self._end_quit)  # если выход кто-то отменил, флаг не должен залипнуть

    def _end_quit(self) -> None:
        self._quitting = False
        self.quittingChanged.emit()

    @Slot(bool)
    @safe_slot
    def setTrayMode(self, hidden: bool) -> None:  # noqa: N802
        """Окно спрятано в трей — на Mac это приложение строки меню без значка в Dock; окно показано — обычное."""
        self._window_hidden = hidden
        if sys.platform == "darwin" and QGuiApplication.platformName() == "cocoa":
            mac_overlay.set_activation_policy(accessory=hidden)

    @Slot(QObject)
    @safe_slot
    def hideFromCapture(self, window: QObject) -> None:  # noqa: N802
        """Плашки записи и диктовки видите только вы: в демонстрации экрана и записи экрана их нет."""
        # только на настоящей платформе: в тестах (offscreen) winId() — не настоящее окно системы
        if QGuiApplication.platformName() in ("windows", "cocoa") and isinstance(window, QWindow):
            capture_guard.protect(int(window.winId()), True)

    def _protect_for_recording_start(self) -> None:
        """Перед стартом с видео: свои окна — вне кадра (FR-3); «только звук» из пикера не прячем зря."""
        if not getattr(self.controller.settings, "record_screen", False):
            return
        if getattr(self.controller, "_screen_source_pending", None) is False:
            return
        self._own_windows_protected(True)

    def _own_windows_protected(self, hidden: bool) -> None:
        """FR-3 (M1 шаг 5): окна Говорилки не попадают в её же запись экрана (windows/cocoa; X11 не умеет — честно)."""
        if QGuiApplication.platformName() not in ("windows", "cocoa"):
            return
        try:
            windows = list(QGuiApplication.topLevelWindows())
        except Exception:  # noqa: BLE001 — защита окна не должна ронять старт записи
            log.exception("Не перечислил окна для защиты от захвата")
            return
        for window in windows:
            if not isinstance(window, QWindow):
                continue
            try:
                wid = int(window.winId())
            except Exception:  # noqa: BLE001 — одно окно без id не должно ронять остальные
                log.debug("Не получил id окна для защиты от захвата", exc_info=True)
                continue
            if hidden and wid not in self._capture_protected:
                capture_guard.protect(wid, True)
                self._capture_protected.add(wid)
            elif not hidden and wid in self._capture_protected:
                capture_guard.protect(wid, False)
                self._capture_protected.discard(wid)

    @Slot(QObject)
    @safe_slot
    def prepareOverlay(self, window: QObject) -> None:  # noqa: N802
        """Круговое меню и плашка записи должны появляться над полноэкранными приложениями (macOS)."""
        # только на настоящей платформе macOS: в тестах (offscreen) winId() — не вид NSView, и обращение к нему упадёт
        if sys.platform == "darwin" and QGuiApplication.platformName() == "cocoa" and isinstance(window, QWindow):
            mac_overlay.apply(int(window.winId()))

    @Slot(QObject)
    @safe_slot
    def bringToFront(self, window: QObject) -> None:  # noqa: N802
        if sys.platform == "win32" and isinstance(window, QWindow):
            bring_to_front(int(window.winId()))

    @Slot(str)
    @safe_slot
    def radialAction(self, name: str) -> None:  # noqa: N802
        if self._tour_active:
            self.practiced.emit(name)
            return
        actions = {
            "record": self.controller.toggle_recording,
            "pause": self.togglePause,  # через слот: без записи пауза объясняет себя, а не молчит
            "stop": self.controller.stop_recording,
            "mark": self.addMark,
            "claude": self.sendToAi,
            "transcript": self.openTranscript,
            "window": self.windowRequested.emit,
            "settings": self.settingsRequested.emit,
        }
        action = actions.get(name)
        if action:
            action()

    @Slot(float, float, int, float, result=int)
    def radialSector(self, dx: float, dy: float, count: int, dead_zone: float) -> int:  # noqa: N802
        return sector_for(dx, dy, count, dead_zone)

    @Slot(result=str)
    @safe_slot
    def recordedTitle(self) -> str:  # noqa: N802
        return self._transcript.title if self._transcript else ""

    # ---------- запись новой комбинации ----------

    # ---------- диктовка ----------

    dictationPhase = Property(str, lambda self: self._dictation_phase, notify=dictationChanged)  # noqa: N815
    dictationNote = Property(str, lambda self: self._dictation_note, notify=dictationChanged)  # noqa: N815
    dictationLevel = Property(float, lambda self: self._dictation_level, notify=dictationLevelChanged)  # noqa: N815

    def _on_dictation(self, phase: str) -> None:
        self._dictation_phase = phase
        if phase != "listening":
            self._dictation_level = 0.0
            self.dictationLevelChanged.emit()
        self.dictationChanged.emit()
        if phase == "" and self._vox_listening and not self._vox_expect:
            # захват закончился без текста (отпустили до речи): слушать больше нечего
            self._vox_listening = False
            self._vox_from_wake = False
            self.voxChanged.emit()

    def _dictation_notice(self, text: str, ms: int = 3500) -> None:
        """Короткая подпись в плашке диктовки: окно Говорилки в этот момент обычно спрятано, тост не увидят."""
        self._dictation_note = text
        self.dictationChanged.emit()

        def clear() -> None:
            if self._dictation_note == text:
                self._dictation_note = ""
                self.dictationChanged.emit()

        QTimer.singleShot(ms, clear)

    def _on_dictation_text(self, text: str) -> None:
        if self._vox_listening or self._vox_expect:  # волна 2 (Q5): фраза — команда, а не текст в буфер
            self._vox_listening = False
            self._vox_from_wake = False
            self._vox_expect = False
            if not text.strip():
                self._vox_answer = "Не расслышал команду."
                self.voxChanged.emit()
                return
            self._run_vox(text)
            return
        if not text.strip():
            self._dictation_notice("Не расслышал. Говорите, пока держите клавиши", 2500)
            return
        clipboard = QGuiApplication.clipboard()
        saved = copy_mime(clipboard.mimeData())
        clipboard.setText(text)
        QTimer.singleShot(PASTE_DELAY_MS, lambda: self._paste_dictation(text, saved))

    def _paste_dictation(self, text: str, saved: QMimeData | None) -> None:
        paste = "⌘V" if sys.platform == "darwin" else "Ctrl+V"
        try:
            autopaste.paste_at_cursor()
        except autopaste.NoPermissionError:
            self._dictation_notice(f"Текст в буфере: нажмите {paste}. Чтобы вставлялось само, включите «Универсальный доступ»", 6000)
            return
        except Exception as exc:  # noqa: BLE001 — не вставилось: текст хотя бы в буфере
            log.warning("Диктовка не вставилась: %s", exc)
            self._dictation_notice(f"Текст в буфере: нажмите {paste}")
            return

        # прежнее содержимое возвращаем, если человек за это время ничего не скопировал сам
        self._clipboard_saved = saved
        self._clipboard_text = text
        self._restore_timer.start(RESTORE_CLIPBOARD_MS)

    def _restore_clipboard(self) -> None:
        clipboard = QGuiApplication.clipboard()
        if self._clipboard_saved is not None and clipboard.text() == self._clipboard_text:
            clipboard.setMimeData(self._clipboard_saved)
        self._clipboard_saved = None

    captureTarget = Property(str, lambda self: self._capture_target, notify=captureChanged)  # noqa: N815

    @Slot()
    @safe_slot
    def startDictationCapture(self) -> None:  # noqa: N802
        """«Изменить…» у диктовки: следующая нажатая комбинация станет комбинацией диктовки."""
        self.startCapture()
        if self._capturing:
            self._capture_target = "dictation"
            self.captureChanged.emit()

    @Slot()
    @safe_slot
    def startCapture(self) -> None:  # noqa: N802
        self._capture_target = "hotkey"
        try:
            self._get_keyboard().snapshot()
        except Exception as exc:  # noqa: BLE001
            log.warning("Не получилось читать клавиши: %s", exc)
            self.toast.emit("Не получилось читать клавиши: система не дала доступ к клавиатуре. "
                            "Проверьте разрешения Говорилки в настройках системы", "error")
            return
        self.controller.hotkeys.pause()  # старая комбинация не должна срабатывать, пока задают новую
        self._recorder = ChordRecorder()
        self._capture_deadline = time.monotonic() + CAPTURE_TIMEOUT_S
        self._capturing = True
        self.captureChanged.emit()

    @Slot()
    @safe_slot
    def stopCapture(self) -> None:  # noqa: N802
        if self._recorder is not None:
            self._recorder = None
            self.controller.hotkeys.resume()
        self._capturing = False
        self.captureChanged.emit()

    @Slot(str, bool)
    @safe_slot
    def watchKeys(self, owner: str, on: bool) -> None:  # noqa: N802
        """Показываем, какие клавиши Говорилка видит прямо сейчас, пока это нужно хоть одному окну
        (настройкам, знакомству). Каждое окно включает и выключает только своё: закрытие одного
        не гасит подсветку в другом."""
        if on:
            self._key_watchers.add(owner)
            self._capture_timer.start()
            return
        self._key_watchers.discard(owner)
        if owner == "settings":
            self.stopCapture()  # запись новой комбинации живёт только в настройках
        if not self._key_watchers:
            self._capture_timer.stop()

    capturedHotkey = Signal(str, str, str)  # noqa: N815 — строка для настроек, подпись, предупреждение

    def _get_keyboard(self) -> Keyboard:
        if self._keyboard is None:
            self._keyboard = system_keyboard()
        return self._keyboard

    def _tick_hotkeys(self) -> None:
        self.controller.hotkeys.tick()

    def _check_reminder(self) -> None:
        """Напоминание о записи: раз в двадцать секунд сверяем время с настройками, в трей и в окно."""
        settings = self.controller.settings
        now = datetime.now()
        if not reminder_due(settings.reminder_time, settings.reminder_days, now, self._reminder_fired):
            return
        slot = _reminder_slot(settings.reminder_time)
        if slot is None:
            return
        self._reminder_fired = f"{now.date()} {slot[0]:02d}:{slot[1]:02d}"
        if self.state in ("recording", "paused"):  # запись и так идёт — будить незачем, слот закрыт
            return
        text = (f"В {settings.reminder_time} встреча. Нажмите большую кнопку или горячую клавишу — "
                "Говорилка начнёт писать разговор.")
        self.trayNotice.emit("Пора начать запись", text)
        self.toast.emit(text, "info")

    def _start_hotkey_timer(self) -> None:
        # Mac: горячую клавишу опрашиваем из главного потока — из фонового macOS прерывает программу.
        # Таймер без запаса на «примерно»: зажатие длиной в четверть секунды видно всегда.
        # Отдельным методом, чтобы проверка интерфейса выполняла эти вызовы на любом сервере: ветка живёт
        # только на Mac, и несуществующий у PySide6 метод ронял запуск прямо там, где проверить было нечем.
        self._hotkey_timer = _repeating(self, HOTKEY_TICK_MS, self._tick_hotkeys)
        self._hotkey_timer.setTimerType(Qt.PreciseTimer)
        self._hotkey_timer.start()

    def _tick_capture(self) -> None:
        if "nocapture" in os.environ.get("GOVORILKA_LIVE_FLAGS", ""):  # поиск сбоя в CI: без опроса клавиш в настройках
            return
        try:
            snap = self._get_keyboard().snapshot()
        except Exception as exc:  # noqa: BLE001 — сырой текст ОС в настройках не показываем: только в журнал
            log.warning("Не получилось читать клавиши: %s", exc)
            self._live_keys = "клавиши не читаются (подробности в журнале govorilka.log)"
            self.liveKeysChanged.emit()
            return
        text = format_snapshot(snap)
        if text != self._live_keys:
            self._live_keys = text
            self.liveKeysChanged.emit()
        if self._recorder is None:
            return
        chord = self._recorder.feed(snap)
        if chord is not None:
            warning = ""
            if conflicts_with_language_switch(chord, windows_language_switch()):
                warning = "Это же сочетание переключает язык ввода — лучше выбрать другое."
            other = getattr(self.controller.settings, "hotkey" if self._capture_target == "dictation" else "dictation_hotkey")
            if chord_to_string(chord) == other:
                warning = "Эта комбинация уже занята: у записи и диктовки они должны быть разными."
            captured = self.capturedDictationHotkey if self._capture_target == "dictation" else self.capturedHotkey
            captured.emit(chord_to_string(chord), format_chord(chord), warning)
            self.stopCapture()
        elif time.monotonic() > self._capture_deadline:
            self.stopCapture()
            self.toast.emit("Комбинацию не нажали — оставил прежнюю", "info")

    # ---------- события контроллера (уже в потоке окна) ----------

    def _on_state(self, _state: str) -> None:
        recording = self.controller.state in (AppState.RECORDING, AppState.PAUSED)
        if recording and not self._elapsed_timer.isActive():
            self._elapsed_timer.start()
        elif not recording:
            self._elapsed_timer.stop()
        # FR-3 вдогонку за стартом по хоткею: рекордер уже идёт — прячем окна; кончилась запись — возвращаем
        if recording and getattr(self.controller.session, "_recorder", None) is not None:
            self._own_windows_protected(True)
        if self.controller.state == AppState.IDLE:
            if self._capture_protected:
                self._own_windows_protected(False)
            self._partials.clear()
            self._update_live_text()
            self._schedule_refresh()
        self._tick_elapsed()
        self.stateChanged.emit()

    loadChanged = Signal()  # noqa: N815
    loading = Property(bool, lambda self: self._loading, notify=loadChanged)
    loadFraction = Property(float, lambda self: self._load_fraction, notify=loadChanged)  # noqa: N815 — -1: неизвестно

    def _track_loading(self, text: str) -> None:
        """Скачивание и загрузка моделей — по строкам статуса: «Скачиваю …: 120 из 852 МБ (14%)», «Загружаю модели…»."""
        loading, fraction = False, -1.0
        if text.startswith("Скачиваю"):
            loading = True
            match = re.search(r"\((\d+)%\)", text)
            fraction = int(match.group(1)) / 100 if match else -1.0
        elif text == LOADING:
            loading = True
        if (loading, fraction) != (self._loading, self._load_fraction):
            self._loading, self._load_fraction = loading, fraction
            self.loadChanged.emit()

    def _set_status(self, text: str) -> None:
        self._track_loading(text)
        self._status = text
        self.statusChanged.emit()
        if _is_screen_permission_failure(text):  # FR-11: уведомление с действием — лист разрешений экрана
            self._ask_permission(text, "ScreenCapture", permissions.can_reset())

    liveTextChanged = Signal()  # noqa: N815
    liveText = Property(str, lambda self: self._live_text, notify=liveTextChanged)  # noqa: N815 — последняя недосказанная фраза

    def _on_text(self, event: TextEvent) -> None:
        if event.kind == "partial":
            self._partials[event.source] = event
        else:
            self._partials.pop(event.source, None)
        self._update_live_text()
        self._schedule_refresh()

    def _on_translation(self, _utterance: object) -> None:
        """LT-1 шаг 5: фоновый перевод дошёл — лента покажет вторую строку (или снимет «перевожу…»)."""
        self._schedule_refresh()

    def _on_recognition_latency(self, seconds: float) -> None:
        """Волна 0 шаг 3: контроллер измерил задержку «сказал → текст» — обновить подпись под таймером."""
        if seconds != self._recognition_latency:
            self._recognition_latency = seconds
            self.recognitionLatencyChanged.emit()

    @Slot(int)
    @safe_slot
    def retryTranslation(self, row: int) -> None:  # noqa: N802
        """Повтор перевода по клику на плашку ошибки в ленте (LT-1 шаг 5)."""
        rows = self._model.rows
        if not isinstance(row, int) or not 0 <= row < len(rows):
            return
        item = rows[row].key
        session = getattr(self.controller, "session", None)
        if session is not None and isinstance(item, Utterance):
            session.retry_translation(item)
            self._schedule_refresh()

    def _update_live_text(self) -> None:
        latest = sorted(self._partials.values(), key=lambda e: e.start)
        text = latest[-1].text if latest else ""
        if text != self._live_text:
            self._live_text = text
            self.liveTextChanged.emit()

    def _on_level(self, source: str, level: float) -> None:
        if source == "dictation":
            self._dictation_level = min(1.0, level * 6)
            self.dictationLevelChanged.emit()
            return
        if source in self._levels:
            self._levels[source] = max(self._levels[source], min(1.0, level * 3))

    def _on_transcript(self, transcript: Transcript, path: Path) -> None:
        self._stop_summary_speech()  # волна 3: новый разговор — читаем уже не про него
        self._transcript = transcript
        try:  # M2 шаг 1: видео ищем по sidecar рядом с файлом транскрипта; мусором — видео нет
            self._video_transcript_path = Path(path) if path else None
        except (TypeError, ValueError):
            self._video_transcript_path = None
        self._refresh_video()
        self.summaryChanged.emit()
        self._partials.clear()
        self._update_live_text()
        self._model.clear()
        self.transcriptInfoChanged.emit()

    def _on_progress(self, value: float) -> None:
        self._progress = value
        job = self.controller.file_job
        self._file_name = job.source_path.name if job else ""
        self.progressChanged.emit()

    def _on_error(self, text: str) -> None:
        self._set_status(text)
        self.toast.emit(text, "error")
        if self._window_hidden:
            # окно спрятано: плашку никто не увидит, а ошибки сюда приходят фоновые (старт и стоп
            # записи, расшифровка файла, диктовка) — о причине сообщаем в трей, длинную обрезаем
            note = text.strip()
            if len(note) > 250:
                note = note[:249] + "…"
            self.trayNotice.emit("Ошибка", note)

    def _ask_permission(self, text: str, service: str, can_reset: bool) -> None:
        """Лист разрешений в окне — и уведомление в трей, если окно спрятано.

        Лист «Нужен доступ» живёт Popup-ом в главном окне: спрятано окно — отказ в разрешении
        (запись не началась из-за микрофона или записи экрана) не виден вообще."""
        self.permissionRequested.emit(text, service, can_reset)
        if self._window_hidden:
            note = text.strip()
            if len(note) > 250:
                note = note[:249] + "…"
            self.trayNotice.emit("Нужен доступ", note)

    def _on_permission(self, error: PermissionDeniedError) -> None:
        self._set_status(str(error))
        self._ask_permission(str(error), error.service, self.controller.can_reset_permission())

    def _on_hotkey(self) -> None:
        if self.controller.settings.hotkey_action == "record" and not self._tour_active:
            self.controller.toggle_recording()
            return
        position = QCursor.pos()
        self.radialRequested.emit(position.x(), position.y())

    def _on_finished(self, path: Path | None, message: str) -> None:
        self._set_status(message)
        self._progress = 0.0
        self._file_name = ""
        self.progressChanged.emit()
        if path:  # M2 шаг 1: только что записанный созвон мог оставить видео рядом с транскриптом
            try:
                self._video_transcript_path = Path(path)
            except (TypeError, ValueError):
                pass
            self._refresh_video()
        self.transcriptInfoChanged.emit()
        self.toast.emit(message, "success" if path else "info")
        if path and self._window_hidden:
            # окно спрятано в трей: статус и плашку не видно, а работа долгая — о завершении в трей
            self.trayNotice.emit("Сохранено", message)

    # ---------- видео рядом с транскриптом (M2 шаг 1, FR-14) ----------

    def _refresh_video(self) -> None:
        """Перечитать sidecar текущего транскрипта: видео доступно, только если mp4 на месте (AC-14.3)."""
        self._video_file = None
        self._video_offset = 0.0
        if self._video_transcript_path is not None:
            try:
                info = read_sidecar(self._video_transcript_path)
            except Exception:  # noqa: BLE001 — sidecar мусором: просто нет видео, окно не падаем
                log.exception("Не прочитал описание видео рядом с транскриптом")
                info = None
            if info is not None and info.path.is_file():
                self._video_file = info.path
                self._video_offset = _finite_or(info.offset_s, 0.0)
        if self._current_video_row != -1:
            self._current_video_row = -1
            self.currentVideoRowChanged.emit()
        self.videoChanged.emit()

    def _get_video_available(self) -> bool:
        return self._video_file is not None

    videoAvailable = Property(bool, _get_video_available, notify=videoChanged)  # noqa: N815

    def _get_video_source(self) -> str:
        return self._video_file.as_uri() if self._video_file is not None else ""

    videoSource = Property(str, _get_video_source, notify=videoChanged)  # noqa: N815

    def _get_current_video_row(self) -> int:
        return self._current_video_row

    currentVideoRow = Property(int, _get_current_video_row, notify=currentVideoRowChanged)  # noqa: N815

    def _get_video_offset(self) -> float:
        return self._video_offset

    videoOffset = Property(float, _get_video_offset, notify=videoChanged)  # noqa: N815 — M2 шаг 3: момент превью реплики

    @Slot(int)
    @safe_slot
    def seekToRow(self, row: int) -> None:  # noqa: N802 — имя зовёт QML по клику на реплику
        """Клик по строке: видео на момент строки (AC-14.1). QML-плеер играет с этой позиции."""
        if self._video_file is None:
            return
        try:
            index = int(row)
        except (TypeError, ValueError, OverflowError):
            return
        rows = getattr(self._model, "rows", [])
        if not 0 <= index < len(rows):
            return
        start = getattr(rows[index], "start", -1.0)
        if _finite_or(start, -1.0) < 0:
            return
        self._video_seek_ms = int(round(video_moment(start, self._video_offset) * 1000))
        self.videoSeekRequested.emit(self._video_seek_ms)

    @Slot(int)
    @safe_slot
    def setVideoPosition(self, position_ms: int) -> None:  # noqa: N802 — зовёт QML-плеер по ходу воспроизведения
        """Позиция видео → текущая строка ленты (AC-14.2): сигнал только при смене строки."""
        if self._video_file is None:
            return
        try:
            position_s = int(position_ms) / 1000.0
        except (TypeError, ValueError, OverflowError):
            return
        starts = [getattr(row, "start", -1.0) for row in getattr(self._model, "rows", [])]
        row = video_row_at(starts, position_s, self._video_offset)
        if row != self._current_video_row:
            self._current_video_row = row
            self.currentVideoRowChanged.emit()

    # ---------- таймеры ----------

    def _schedule_refresh(self) -> None:
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _refresh(self) -> None:
        transcript = self._transcript
        utterances = transcript.utterances if transcript else []
        names = transcript.display_name if transcript else (lambda voice: voice)
        pending = failed = None
        session = getattr(self.controller, "session", None)
        if session is not None:  # LT-1 шаг 5: состояния перевода для второй строки реплики
            try:
                pending = session.pending_translation_ids()
                failed = {id(u) for u in session.translation_failures()}
            except Exception:  # noqa: BLE001 — состояние перевода не должно ронять ленту
                pending = failed = None
        self._model.update(utterances, list(self._partials.values()), names, pending, failed, self._feed_filter)

    def _tick_levels(self) -> None:
        changed = False
        for source, incoming in self._levels.items():
            shown = max(self._shown_levels[source] * LEVEL_DECAY, incoming)
            if abs(shown - self._shown_levels[source]) > 0.002:
                self._shown_levels[source] = shown
                changed = True
            self._levels[source] = 0.0
        if changed:
            self.levelsChanged.emit()

    def _tick_elapsed(self) -> None:
        text = format_offset(self.controller.elapsed())
        if text != self._elapsed:
            self._elapsed = text
            self.elapsedChanged.emit()


class _Relay(Listener):
    """Принимает события контроллера в любом потоке и пересылает сигналами в поток окна."""

    def __init__(self, backend: Backend) -> None:
        self._b = backend

    def on_state(self, state: AppState) -> None:
        self._b._state_in.emit(state.value)

    def on_status(self, text: str) -> None:
        self._b._status_in.emit(text)

    def on_text(self, event: TextEvent) -> None:
        self._b._text_in.emit(event)

    def on_translation(self, utterance: Utterance) -> None:
        self._b._translation_in.emit(utterance)

    def on_recognition_latency(self, seconds: float) -> None:
        self._b._recognition_latency_in.emit(seconds)

    def on_level(self, source: str, level: float) -> None:
        self._b._level_in.emit(source, level)

    def on_transcript(self, transcript: Transcript, path: Path) -> None:
        self._b._transcript_in.emit(transcript, path)

    def on_file_progress(self, value: float) -> None:
        self._b._progress_in.emit(value)

    def on_error(self, text: str) -> None:
        self._b._error_in.emit(text)

    def on_permission(self, error: PermissionDeniedError) -> None:
        self._b._permission_in.emit(error)

    def on_hotkey(self) -> None:
        self._b._hotkey_in.emit()

    def on_hotkey_release(self) -> None:
        self._b._release_in.emit()

    def on_dictation(self, phase: str) -> None:
        self._b._dictation_in.emit(phase)

    def on_assistant(self, kind: str, text: str) -> None:
        self._b._assistant_in.emit(kind, text)

    def on_dictation_text(self, text: str) -> None:
        self._b._dictation_text_in.emit(text)

    def on_wake_word(self) -> None:
        self._b._wake_word_in.emit()

    def on_wake_command(self, text: str) -> None:
        self._b._wake_command_in.emit(text)

    def on_wake_expired(self) -> None:
        self._b._wake_expired_in.emit()

    def on_models_unloaded(self) -> None:
        pass  # веса освобождаются сами, как только на них не остаётся ссылок: явная сборка мусора не нужна

    def on_update(self, info: object | None, error: str | None, manual: bool) -> None:
        self._b._update_in.emit(info, error or "", manual)

    def on_finished(self, path: Path | None, message: str) -> None:
        self._b._finished_in.emit(path, message)

    def on_disk_low(self, free_bytes: int) -> bool:
        # M1 шаг 7: рекордер ждёт в своём потоке, окно отвечает через _disk_ask_in/answerDiskLow
        try:
            return self._b._ask_disk_low(free_bytes)
        except Exception:  # noqa: BLE001 — диалог не состоялся: рекордер остановит видео сам
            return False


def _repeating(parent: QObject, interval: int, slot) -> QTimer:  # noqa: ANN001
    timer = QTimer(parent)
    timer.setInterval(interval)
    timer.timeout.connect(slot)
    return timer


def _single_shot(parent: QObject, interval: int, slot) -> QTimer:  # noqa: ANN001
    timer = QTimer(parent)
    timer.setSingleShot(True)
    timer.setInterval(interval)
    timer.timeout.connect(slot)
    return timer
