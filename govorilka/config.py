"""Настройки приложения: пути, параметры звука и модели, пользовательский конфиг."""

from __future__ import annotations

import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from pathlib import Path

from govorilka.hotkeys import DEFAULT_DICTATION_HOTKEY, DEFAULT_HOTKEY

log = logging.getLogger(__name__)

APP_DIR = Path(__file__).resolve().parent.parent
BUNDLE_ID = "io.github.fedintsevqq.govorilka"  # тот же, что в govorilka.spec: по нему macOS помнит разрешения
FROZEN = bool(getattr(sys, "frozen", False))  # запущены из собранного .exe / .app


def _user_data_dir() -> Path:
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Govorilka"
    if sys.platform.startswith("linux"):
        # принятое на Linux место: ~/.local/share (или XDG_DATA_HOME), а не короткая папка в $HOME
        return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "Govorilka"
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "Govorilka"


def downloads_dir() -> Path:
    """Папка «Загрузки» пользователя. На Windows её часто переносят на другой диск, поэтому спрашиваем систему."""
    if sys.platform == "win32":
        try:
            import ctypes

            class _Guid(ctypes.Structure):
                _fields_ = [("a", ctypes.c_ulong), ("b", ctypes.c_ushort), ("c", ctypes.c_ushort), ("d", ctypes.c_ubyte * 8)]

            folder_id = _Guid(0x374DE290, 0x123F, 0x4565, (ctypes.c_ubyte * 8)(0x91, 0x64, 0x39, 0xC4, 0x92, 0x5E, 0x46, 0x7B))
            path = ctypes.c_wchar_p()
            if ctypes.windll.shell32.SHGetKnownFolderPath(ctypes.byref(folder_id), 0, None, ctypes.byref(path)) == 0:  # type: ignore[attr-defined]
                try:
                    if path.value:
                        return Path(path.value)
                finally:
                    ctypes.windll.ole32.CoTaskMemFree(path)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — запасной путь ниже подойдёт в большинстве случаев
            log.exception("Не узнал папку Загрузки у системы")
    return Path.home() / "Downloads"


# В собранном приложении папка программы может быть только для чтения,
# поэтому модели и настройки лежат в папке пользователя. При запуске из исходников — рядом с кодом.
DATA_DIR = Path(os.environ["GOVORILKA_DATA_DIR"]) if "GOVORILKA_DATA_DIR" in os.environ else (
    _user_data_dir() if FROZEN else APP_DIR
)
RESOURCE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))
MODELS_DIR = DATA_DIR / "models"
SETTINGS_FILE = DATA_DIR / "settings.json"
# Транскрипты по умолчанию лежат в Загрузках, в своей папке, чтобы не мешаться с остальными файлами
DEFAULT_TRANSCRIPTS_DIR = downloads_dir() / "Govorilka"
OLD_DEFAULT_TRANSCRIPTS_DIRS = (Path.home() / "Documents" / "Govorilka", APP_DIR / "transcripts")  # до версии 0.2
SETTINGS_VERSION = 3  # 3: плашка «● Запись» по умолчанию выключена
PACKAGE_DIR = RESOURCE_DIR / "govorilka" if FROZEN else Path(__file__).resolve().parent
QML_DIR = PACKAGE_DIR / "qml"  # окна интерфейса
ASSETS_DIR = PACKAGE_DIR / "assets"  # иконки
AUDIOTAP_PATH = RESOURCE_DIR / "bin" / "govorilka-audiotap"  # помощник системного звука для macOS

# Модель распознавания работает на 16 кГц моно
SAMPLE_RATE = 16_000

# Модели GigaAM (Сбер) в ONNX. e2e-версии сразу ставят пунктуацию и заглавные буквы.
MODELS = {
    "gigaam-v3-e2e-rnnt": "GigaAM v3 RNNT — точнее (по умолчанию)",
    "gigaam-v3-e2e-ctc": "GigaAM v3 CTC — чуть быстрее",
}
DEFAULT_MODEL = "gigaam-v3-e2e-rnnt"

SPEAKER_ME = "Я"
SPEAKER_OTHERS = "Собеседник"
SPEAKER_FILE = "Спикер"

SOURCE_MIC = "mic"
SOURCE_SYSTEM = "system"
SOURCE_FILE = "file"
SOURCE_MARK = "mark"  # то же, что transcript.SOURCE_MARK
SOURCE_NOTE = "note"  # то же, что transcript.SOURCE_NOTE

OLD_DEFAULT_PROMPT = (  # запрос до 0.3: говорил про файл, а в веб-чат уходит не файл, а текст
    "В этом файле транскрипт рабочего созвона: {file}. "
    "Прочитай его и сделай: короткое резюме, принятые решения, "
    "задачи с ответственными и сроками, открытые вопросы, риски для тестирования. "
    "Если созвон ещё идёт, файл дописывается — перечитай его, когда я попрошу."
)
DEFAULT_PROMPT = (
    "Транскрипт рабочего созвона: {file}. "
    "Прочитай его и сделай: короткое резюме, принятые решения, "
    "задачи с ответственными и сроками, открытые вопросы, риски для тестирования."
)


# поля с ограниченным списком значений: мусор из файла настроек не должен падать в выпадающие списки пустыми
CHOICES = {
    "theme": ("system", "dark", "light"),
    "hotkey_action": ("menu", "record"),
    "ai_open_in": ("auto", "browser"),
    "assistant_source": ("local", "api"),
    "translate_engine": ("local", "cloud"),  # LT-2: живой перевод локально или облаком по ключу
    "translate_direction": ("ru-en", "en-ru"),  # LT-2: направление живого перевода
    "summary_length": ("short", "standard", "detailed"),  # волна 3: длина итогов
    "record_resolution": ("native", "1080", "720"),  # потолок разрешения видео (M1 шаг 2)
    "record_keep_days": (0, 30, 90, 365),  # срок хранения видео в днях; 0 — никогда не удалять (M1 шаг 7)
}


def sanitize_keep_days(value: object) -> int:
    """Срок хранения видео мусором — год по умолчанию (M1 шаг 7, AC-8.1); валидны только 0/30/90/365."""
    if isinstance(value, bool):
        return 365
    try:
        days = int(value)  # type: ignore[call-overload]  # намеренно: мусор отсекается исключением ниже
    except (TypeError, ValueError, OverflowError):
        return 365
    return days if days in (0, 30, 90, 365) else 365


@dataclass(frozen=True)
class Settings:
    """Пользовательские настройки, лежат в settings.json рядом с приложением."""

    model: str = DEFAULT_MODEL
    transcripts_dir: str = str(DEFAULT_TRANSCRIPTS_DIR)
    claude_workdir: str = ""  # пусто — запускать Claude Code в папке транскриптов
    claude_prompt: str = DEFAULT_PROMPT  # что попросить у нейросети ({file} — транскрипт)
    ai_open_in: str = "auto"  # auto — в приложении ChatGPT/Claude, если оно установлено; browser — всегда в браузере
    ai_target: str = "clipboard"  # куда отправлять разговор: см. govorilka/ai.py
    capture_mic: bool = True
    capture_system: bool = True
    echo_filter: bool = True  # убирать из микрофона звук колонок
    noise_suppression: bool = False  # шумоподавление перед распознаванием: улица, клавиатура, кафе (волна 1)
    record_screen: bool = False  # писать экран в .mp4 рядом с транскриптом; синхронизация — в .video.json
    record_fps: int = 30  # частота кадров видео: 5/15/30; мусор отсекается при загрузке, дальше — sanitize_fps
    record_resolution: str = "native"  # native/1080/720: потолок разрешения видео (M1 шаг 2)
    record_screen_always_main: bool = False  # пикер не показываем: всегда главный экран (M1 шаг 4, AC-1.4)
    record_keep_days: int = 365  # видео старше этого срока автоудаляется при запуске/старте записи (M1 шаг 7)
    video_cleanup_on: str = ""  # день последней автоочистки видео (ISO): не чаще раза в сутки (AC-8.2)
    translate_enabled: bool = False  # живой перевод реплик второй строкой в ленте (LT-1/LT-2)
    translate_engine: str = "local"  # движок живого перевода: local — модель на компьютере, cloud — провайдер по ключу (LT-2)
    translate_direction: str = "ru-en"  # направление живого перевода: ru-en или en-ru (LT-2)
    translate_cloud_warned: bool = False  # предупреждение «текст реплик уйдёт провайдеру» уже показывали (LT-2, FR-T7)
    split_speakers: bool = True  # различать собеседников по голосу: «Собеседник 1», «Собеседник 2»
    participants: str = ""  # имена участников созвона через запятую: реплики подписываются сразу
    hotkey_enabled: bool = True  # старт и стоп записи по комбинации клавиш, когда окно свёрнуто
    hotkey: str = DEFAULT_HOTKEY  # «ctrl+shift», «alt+cmd», «ctrl+alt+r»
    show_indicator: bool = False  # маленькая плашка «● Запись» поверх окон (видна только вам, не в демонстрации)
    reminder_time: str = ""  # «10:00» — напоминание о записи в выбранные дни; пусто — выключено
    reminder_days: str = "12345"  # дни напоминания: 1 — понедельник … 7 — воскресенье
    hotkey_action: str = "menu"  # menu — круговое меню у курсора, record — сразу старт/стоп записи
    dictation_enabled: bool = True  # диктовка в любое поле: зажал комбинацию, сказал, отпустил — текст у курсора
    vox_wake_enabled: bool = False  # wake-word «Вокс»: в простое Говорилка слушает микрофон ради слова «вокс» (выключено: микрофон в фоне — только по явному согласию)
    voice_commands_enabled: bool = False  # команды «Вокс» со слов пользователя в микрофон во время записи: отметка, задача голосом, подсказка (см. voice_commands.py; безопасный дефолт — выключено)
    project_glossary: str = ""  # этап 3: термины проекта через запятую («Р7-Офис, TestIT, YouTrack»): фонетическая правка ASR + подсказка итогам (см. project_glossary.py)
    dictation_hotkey: str = DEFAULT_DICTATION_HOTKEY
    assistant_voice: bool = False  # озвучивать ответы подсказок голосом (Piper, см. govorilka/tts.py)
    assistant_voice_id: str = "dmitri"  # голос: dmitri (мужской) или irina (женский)
    summary_model: str = ""  # локальная модель итогов: пусто — по памяти компьютера (см. govorilka/summary.py)
    summary_model_path: str = ""  # своя GGUF-модель итогов файлом (например, дообученная на своём архиве): важнее выбора выше; пусто — каталог
    summary_template: str = ""  # шаблон итогов: "", standup, one_on_one, client (см. govorilka/summary.py)
    summary_length: str = "standard"  # длина итогов: short / standard / detailed (волна 3, Q6)
    summary_cloud: bool = False  # считать итоги нейросетью по ключу API: быстрее и точнее, но разговор уходит провайдеру
    # подсказки в звонке (govorilka/assistant.py): отдельная функция, выключена по умолчанию
    assistant_enabled: bool = False
    assistant_source: str = "local"  # local — модель на компьютере, api — провайдер по ключу (ключ — в хранилище паролей)
    assistant_api_preset: str = "openai"
    assistant_api_url: str = ""  # для «Своего адреса»
    assistant_api_model: str = ""  # пусто — модель провайдера по умолчанию
    assistant_profile: str = ""  # что нейросети знать о вас и теме
    assistant_auto: bool = True  # отвечать сразу, как прозвучал вопрос (иначе — только по кнопке «Ответить»)
    assistant_hide: bool = True  # окно подсказок не видно при демонстрации экрана
    autostart_initialized: bool = False  # при первой установке автозапуск включается один раз; дальше решает человек
    last_seen_version: str = ""  # версия, на которой показывали «Что нового»
    signing_id: str = ""  # Mac: чем подписана программа; сменилась подпись — разрешения macOS надо дать заново
    reduce_motion: bool = False  # вместо движения — короткое растворение
    theme: str = "system"  # system / dark / light
    check_updates: bool = True  # раз в сутки спрашивать у GitHub, не вышла ли новая версия
    skipped_update: str = ""  # версию, от которой человек отказался, не предлагаем снова
    unload_after_min: int = 10  # через сколько минут без записи выгружать модели из памяти (0 — никогда)
    preload_models: bool = True  # волна 0: выбранную модель грузить в память сразу при старте (если уже скачана)
    hw_preset_done: bool = False  # волна 0: авто-пресет железа при первом запуске уже применён (один раз)
    tour_done: bool = False  # инструкцию при первом запуске уже прошли или пропустили
    folders_migrated: bool = False  # плоские записи разложены по папкам созвонов (M1 шаг 3); дальше — только новые
    remember_voices: bool = False  # запоминать голоса знакомых и узнавать их (биометрия: по желанию, локально)
    settings_version: int = SETTINGS_VERSION

    @property
    def transcripts_path(self) -> Path:
        # пустая папка (битый файл настроек) — прежнее умолчание, а не текущая папка «.»
        raw = self.transcripts_dir if isinstance(self.transcripts_dir, str) else ""
        path = Path(raw) if raw.strip() else DEFAULT_TRANSCRIPTS_DIR
        if path.is_file():  # папкой указан существующий файл: запись падала бы позже и непонятно где
            return DEFAULT_TRANSCRIPTS_DIR
        return path

    @property
    def participant_names(self) -> tuple[str, ...]:
        """Имена участников созвона, которые человек ввёл в настройках."""
        text = self.participants if isinstance(self.participants, str) else ""
        return tuple(name.strip() for name in text.split(",") if name.strip())

    @property
    def claude_path(self) -> Path:
        workdir = self.claude_workdir if isinstance(self.claude_workdir, str) else ""
        return Path(workdir) if workdir else self.transcripts_path


RECOVERED: list[Path] = []  # куда отложен испорченный файл настроек: окно скажет об этом при запуске


def _recover(path: Path, reason: object) -> Settings:
    """Файл настроек испорчен: откладываем его (вдруг человек захочет восстановить) и работаем как у прежнего
    пользователя, а не как при первой установке — без нового знакомства и без самовольного включения автозапуска."""
    log.warning("Не прочитал %s, беру настройки по умолчанию: %s", path, reason)
    backup = path.with_name(f"{path.name}.bad-{datetime.now():%Y%m%d-%H%M%S}")
    try:
        path.replace(backup)
        RECOVERED.append(backup)
    except OSError:
        log.exception("Не отложил испорченный файл настроек")
    return replace(Settings(), tour_done=True, autostart_initialized=True)


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    """Читает настройки; битый или чужой файл не должен мешать запуску."""
    try:
        path = Path(path)  # путь строкой принимаем, а мусор — как отсутствующий файл
    except (TypeError, ValueError):
        return Settings()
    if not path.exists():
        return Settings()
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))  # utf-8-sig: Блокнот добавляет BOM
    except OSError as exc:  # файл не открыть (занят, нет прав): ничего не трогаем
        log.warning("Не прочитал %s, беру настройки по умолчанию: %s", path, exc)
        return replace(Settings(), tour_done=True, autostart_initialized=True)
    except ValueError as exc:  # битый JSON или не UTF-8
        return _recover(path, exc)
    if not isinstance(data, dict):
        return _recover(path, "в файле не объект настроек")
    defaults = Settings()
    stored_version = data.get("settings_version", 1)
    if not isinstance(stored_version, int) or isinstance(stored_version, bool):
        stored_version = 1  # в файле мусор вместо номера версии: считаем самой старой, но не падаем
    if stored_version < 3:
        data.pop("show_indicator", None)  # плашка записи стала выключенной по умолчанию: прежнее «включено» не выбирали
    if _same_path(data.get("transcripts_dir"), OLD_DEFAULT_TRANSCRIPTS_DIRS) and stored_version < 2:
        data.pop("transcripts_dir")  # папку никто не выбирал, это был прежний вариант по умолчанию: берём «Загрузки»
    # берём только известные поля нужного типа: строка вместо флага не должна доезжать до окна
    def _type_ok(key: str, value: object) -> bool:
        expected = type(getattr(defaults, key))
        if expected is int and isinstance(value, bool):
            return False  # в JSON true — это bool, но не число: в счётчике минут он бы чудил
        return isinstance(value, expected)

    known = {
        key: value
        for key, value in data.items()
        if key in Settings.__dataclass_fields__ and _type_ok(key, value)
        and (key not in CHOICES or value in CHOICES[key])
    }
    settings = replace(defaults, **known)
    if settings.claude_prompt == OLD_DEFAULT_PROMPT:  # запрос никто не менял — берём новый, подходящий и для чатов
        settings = replace(settings, claude_prompt=DEFAULT_PROMPT)
    from govorilka import asr_models  # здесь, а не наверху: asr_models сам читает константы из config

    if not asr_models.is_valid(settings.model):
        settings = replace(settings, model=DEFAULT_MODEL)
    # миграции выполнены: номер версии свежий, иначе выбранную потом папку «Документы» мигрировали бы снова
    return replace(settings, settings_version=SETTINGS_VERSION)


def _same_path(value: object, candidates: tuple[Path, ...]) -> bool:
    if not isinstance(value, str):
        return False
    normalized = os.path.normcase(os.path.normpath(value))
    return any(normalized == os.path.normcase(os.path.normpath(str(c))) for c in candidates)


def save_settings(settings: Settings, path: Path = SETTINGS_FILE) -> bool:
    """False — не сохранились (нет места, нет прав): окно должно об этом сказать."""
    from govorilka.transcript import write_atomic  # через временный файл: сбой посреди записи не портит настройки

    if not isinstance(settings, Settings):
        return False  # сохранять нечего: окно честно скажет, что настройки не записаны
    try:
        write_atomic(path, json.dumps(asdict(settings), ensure_ascii=False, indent=2))
    except (OSError, TypeError, ValueError) as exc:  # путь мусором — тот же отказ, а не TypeError наружу
        log.error("Не сохранил настройки в %s: %s", path, exc)
        return False
    return True
