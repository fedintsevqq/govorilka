"""Запись экрана в видео рядом с расшифровкой: кадры, рекордер в .mp4 и синхронизация с репликами.

Фаза 1 — фундамент: общий интерфейс источника кадров (`ScreenSource`), рекордер, который
кодирует кадры в mp4 через PyAV (ffmpeg уже в зависимостях ради чтения видео), и метаданные
синхронизации (`RecordingInfo` + боковой файл *.video.json рядом с транскриптом): время реплики
в транскрипте — секунды от начала записи звука, а у видео — от его первого кадра; `offset_s`
связывает две шкалы, поэтому клик по реплике открывает видео в нужном месте и наоборот.

M1 шаг 1: рекордер пишет и звук — микс микрофона и колонок, который сессия отдаёт отводом от
очередей захвата (`feed_audio`); pts аудио и видео считаются от одного нуля (`session_t0`).

Источники кадров: Qt (`QtScreenSource`, таймер в GUI-потоке — запасной путь фазы 1) плюс
нативные бэкенды M1 шага 5 в `govorilka/screen_backends.py` за тот же интерфейс: macOS —
Swift-хелпер ScreenCaptureKit (`mac/audiotap.swift --source screen`), Windows — DXGI
Desktop Duplication, Linux/X11 — Xlib. Wayland — PipeWire-портал последним (пока честный
русский отказ, AC-2.2); фабрика там — `default_screen_source`.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import queue
import shutil
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

DEFAULT_FPS = 5  # кадров в секунду для записи экрана созвона: текст на экране — слайды, а не кино
VIDEO_DISK_LOW_MIN = 200 * 1024 * 1024  # ниже этого места на диске видео нечестно продолжать (M1 шаг 7, FR-9)
RECOVERY_MIN_AGE_S = 120.0  # .part моложе этого могли писать прямо сейчас: восстановление их не трогает (M1 шаг 9)
DISK_CHECK_S = 10.0  # как часто пробовать остаток места во время записи экрана


class ScreenError(RuntimeError):
    """Что-то мешает записать экран: нет доступа, не нашёлся экран, не закодировалось видео."""


def _seconds_or(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _disk_low_or(value: object) -> int:
    """Порог остатка места мусором — VIDEO_DISK_LOW_MIN (M1 шаг 7, FR-9); bool и неположительное — тоже."""
    if isinstance(value, bool):
        return VIDEO_DISK_LOW_MIN
    try:
        number = int(float(value))  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return VIDEO_DISK_LOW_MIN
    return number if number > 0 else VIDEO_DISK_LOW_MIN


def _check_interval_or(value: object) -> float:
    """Интервал проверки места мусором — DISK_CHECK_S; не конечный и неположительный — тоже."""
    number = _seconds_or(value, DISK_CHECK_S)
    return number if number > 0 else DISK_CHECK_S


def _default_free_space(folder: Path) -> int:
    """Свободное место на диске папки видео; исключение пробника ловит вызывающий."""
    return shutil.disk_usage(folder).free


def _fps_or(value: object) -> int:
    try:
        fps = int(float(value))  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return DEFAULT_FPS
    return min(30, max(1, fps))


def sanitize_fps(value: object) -> int:
    """Допустимые fps записи экрана: 5/15/30 (M1 шаг 2, AC-5.1).

    Мусор, bool и неположительное — умолчание 30; прочие числа — к ближайшему порогу:
    меньше 10 — 5, меньше 22 — 15, иначе 30.
    """
    if isinstance(value, bool):
        return 30
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return 30
    if not math.isfinite(number) or number <= 0:
        return 30
    if number < 10:
        return 5
    return 15 if number < 22 else 30


def sanitize_resolution(value: object) -> str:
    """Потолок разрешения видео одной строкой: native/1080/720; числа 1080/720 годятся, остальное — native."""
    text = str(value).strip().lower() if isinstance(value, (str, int)) and not isinstance(value, bool) else ""
    return text if text in ("native", "1080", "720") else "native"


def target_size(width: object, height: object, resolution: object) -> tuple[int, int]:
    """Размер видео для кадра: потолок разрешения с сохранением сторон, без растягивания вверх.

    Стороны чётные (h264/yuv420p); мусор в размерах — минимальный кадр 2x2, а не падение.
    """
    w = max(2, int(_seconds_or(width)) // 2 * 2)
    h = max(2, int(_seconds_or(height)) // 2 * 2)
    box = {"1080": (1920, 1080), "720": (1280, 720)}.get(sanitize_resolution(resolution))
    if box is None or (w <= box[0] and h <= box[1]):
        return w, h
    scale = min(box[0] / w, box[1] / h)
    return max(2, int(w * scale) // 2 * 2), max(2, int(h * scale) // 2 * 2)


def auto_preset(cores: object, ram_gb: object) -> tuple[int, str]:
    """Авто-пресет качества видео по железу (M1 шаг 2, AC-5.2): слабый компьютер — ниже, сильный — умолчания.

    Слабый: ядер ≤ 4 или памяти < 8 ГБ → 15 fps, 720p. Средний: ядер ≤ 8 или памяти < 16 ГБ → 30 fps, 1080p.
    Не узнали железо — умолчания спеки (30 fps, native), а не догадки.
    """
    count = int(_seconds_or(cores))
    ram = _seconds_or(ram_gb)
    if count <= 0 and ram <= 0:
        return 30, "native"
    if (0 < count <= 4) or (0 < ram < 8):
        return 15, "720"
    if (0 < count <= 8) or (0 < ram < 16):
        return 30, "1080"
    return 30, "native"


@dataclass(frozen=True)
class Frame:
    """Один кадр экрана: RGB24 без паддинга строк, момент съёмки — time.monotonic()."""

    rgb: bytes
    width: int
    height: int
    taken_at: float

    def __post_init__(self) -> None:
        # поля мусором: приведены к безопасным, рекордер такие кадры просто отбрасывает по длине
        object.__setattr__(self, "rgb", self.rgb if isinstance(self.rgb, (bytes, bytearray)) else b"")
        object.__setattr__(self, "width", int(_seconds_or(self.width)))
        object.__setattr__(self, "height", int(_seconds_or(self.height)))
        object.__setattr__(self, "taken_at", _seconds_or(self.taken_at))


class ScreenSource(Protocol):
    """Источник кадров экрана: start() зовёт on_frame на каждый кадр, stop() останавливает."""

    def start(self, on_frame: object) -> None:  # noqa: ANN001 — Callable[[Frame], None] у каждого свой
        ...

    def stop(self) -> None:
        ...


def _qimage_rgb(image: object) -> bytes | None:
    """QImage в RGB24 без паддинга: строки могут быть длиннее width*3 — лишнее отрезаем."""
    try:
        from PySide6.QtGui import QImage

        converted = image.convertToFormat(QImage.Format.Format_RGB888)  # type: ignore[attr-defined]
        width, height, stride = converted.width(), converted.height(), converted.bytesPerLine()
        bits = converted.bits()
        if stride == width * 3:
            return bytes(bits)
        return b"".join(bytes(bits[row * stride : row * stride + width * 3]) for row in range(height))
    except Exception:  # noqa: BLE001 — картинка битая/неожиданная: кадра просто нет
        log.exception("Не прочитал кадр экрана")
        return None


def list_screens() -> list[object]:
    """Экраны главного приложения для пикера источника (M1 шаг 4); приложения ещё нет — пусто."""
    try:
        from PySide6.QtGui import QGuiApplication

        app = QGuiApplication.instance()
        return list(app.screens()) if app is not None else []
    except Exception:  # noqa: BLE001 — перечисление экранов не должно ронять окно
        log.exception("Не перечислил экраны для пикера")
        return []


class QtScreenSource:
    """Кадры с главного экрана через Qt: таймер в GUI-потоке (grabWindow только оттуда).

    start()/stop() звать из главного потока приложения: там живёт цикл событий Qt.
    """

    def __init__(self, fps: float = DEFAULT_FPS, screen: object = None) -> None:
        self._fps = _fps_or(fps)
        self._screen_arg = screen  # QScreen или None — главный экран при старте
        self._timer: object = None
        self._on_frame: object = None

    def start(self, on_frame: object) -> None:  # noqa: ANN001
        from PySide6.QtCore import QTimer
        from PySide6.QtGui import QGuiApplication

        if QGuiApplication.instance() is None:
            raise ScreenError("Нет доступа к экрану: интерфейс программы ещё не запущен")
        screen = self._screen_arg or QGuiApplication.primaryScreen()
        if screen is None:
            raise ScreenError("Не нашёл экран для записи")
        self._screen = screen
        self._on_frame = on_frame
        self._timer = QTimer()
        self._timer.setInterval(max(1, round(1000 / self._fps)))
        self._timer.timeout.connect(self._grab)
        self._timer.start()

    def _grab(self) -> None:
        try:
            image = self._screen.grabWindow(0)
        except Exception:  # noqa: BLE001 — один кадр не удался: следующий снимем
            log.exception("Не снял кадр экрана")
            return
        if image.isNull():
            return
        rgb = _qimage_rgb(image)
        if rgb is None or self._on_frame is None:
            return
        self._on_frame(Frame(rgb=rgb, width=image.width(), height=image.height(), taken_at=time.monotonic()))

    def stop(self) -> None:
        timer, self._timer = self._timer, None
        if timer is not None:
            timer.stop()
            timer.deleteLater()


@dataclass(frozen=True)
class RecordingInfo:
    """Что записалось и как его связать с транскриптом: offset_s = первый кадр минус начало звука."""

    path: Path
    width: int
    height: int
    fps: float
    frames_written: int
    frames_dropped: int
    started_at: float  # unix-время первого кадра — для подписи файла человеку
    offset_s: float = 0.0
    has_audio: bool = False  # в mp4 есть звуковая дорожка с содержимым (M1 шаг 1): микс микрофона и колонок
    recovered: bool = False  # M1 шаг 9: файл восстановлен из .part после сбоя — честная пометка в sidecar

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "path", Path(self.path))
        except (TypeError, ValueError):
            object.__setattr__(self, "path", Path(""))
        object.__setattr__(self, "width", int(_seconds_or(self.width)))
        object.__setattr__(self, "height", int(_seconds_or(self.height)))
        object.__setattr__(self, "fps", _fps_or(self.fps))
        object.__setattr__(self, "frames_written", max(0, int(_seconds_or(self.frames_written))))
        object.__setattr__(self, "frames_dropped", max(0, int(_seconds_or(self.frames_dropped))))
        object.__setattr__(self, "started_at", _seconds_or(self.started_at))
        object.__setattr__(self, "offset_s", _seconds_or(self.offset_s))
        object.__setattr__(self, "has_audio", bool(self.has_audio))

    def video_time(self, utterance_start: float) -> float:
        """Момент в видео для времени реплики: та же шкала плюс сдвиг начала записи."""
        return max(0.0, _seconds_or(utterance_start) + self.offset_s)

    def utterance_time(self, video_time: float) -> float:
        """Время реплики для момента в видео (обратно video_time)."""
        return max(0.0, _seconds_or(video_time) - self.offset_s)


def sidecar_path(transcript_path: Path) -> Path:
    """Боковой файл с метаданными видео рядом с транскриптом: call.video.json."""
    path = Path(transcript_path)
    return path.with_name(path.stem + ".video.json")


def video_path_for(transcript_path: Path) -> Path:
    """Имя видео рядом с транскриптом: тот же корень, расширение .mp4."""
    try:
        return Path(transcript_path).with_suffix(".mp4")
    except (TypeError, ValueError):
        return Path("")


def write_sidecar(transcript_path: Path, info: RecordingInfo) -> Path:
    """Сохраняет метаданные записи рядом с транскриптом; возвращает путь к боковому файлу."""
    from govorilka.transcript import write_atomic

    target = sidecar_path(transcript_path)
    data = {
        "video": info.path.name,
        "offset_s": info.offset_s,
        "started_at": info.started_at,
        "width": info.width,
        "height": info.height,
        "fps": info.fps,
        "frames": info.frames_written,
    }
    if getattr(info, "recovered", False) is True:  # M1 шаг 9: пометка пишется только у восстановленных
        data["recovered"] = True
    write_atomic(target, json.dumps(data, ensure_ascii=False, indent=2))
    return target


def read_sidecar(transcript_path: Path) -> RecordingInfo | None:
    """Метаданные записи видео из бокового файла; битый/отсутствующий файл — None, а не падение."""
    try:
        raw = json.loads(sidecar_path(transcript_path).read_text(encoding="utf-8-sig"))
    except (OSError, TypeError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    name = raw.get("video")
    if not isinstance(name, str) or not name or Path(name).name != name:
        return None  # имя с папками/выносом наружу — не наш файл
    return RecordingInfo(
        path=Path(transcript_path).parent / name,
        width=raw.get("width", 0),
        height=raw.get("height", 0),
        fps=raw.get("fps", DEFAULT_FPS),
        frames_written=raw.get("frames", 0),
        frames_dropped=0,
        started_at=raw.get("started_at", 0.0),
        offset_s=raw.get("offset_s", 0.0),
        recovered=raw.get("recovered") is True,  # M1 шаг 9: пометка восстановления переживает перезапуск
    )


def _probe_video(path: Path) -> RecordingInfo | None:
    """Годится ли файл как видео: открывается, есть видеопоток и декодируется хотя бы один кадр.

    Метаданные — из контейнера; начало записи считаем от метки изменения файла минус длительность.
    Любой сбой пробы — None (файл не трогаем), а не исключение наружу.
    """
    try:
        import av
    except Exception:  # noqa: BLE001 — без PyAV восстановление невозможно, но и падать некуда
        log.exception("Не смог проверить недописанное видео %s: нет PyAV", path)
        return None
    try:
        with av.open(str(path)) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                return None
            packets = sum(1 for packet in container.demux(stream) if packet.size)
            if packets == 0:
                return None
            container.seek(0)
            if next(container.decode(stream), None) is None:
                return None  # пакеты есть, а кадр не декодируется: плеер такой файл не откроет
            codec = stream.codec_context
            width = int(getattr(codec, "width", 0) or 0)
            height = int(getattr(codec, "height", 0) or 0)
            rate = getattr(stream, "average_rate", None) or getattr(stream, "base_rate", None)
            try:
                fps = float(rate) if rate else 0.0
            except (TypeError, ValueError):
                fps = 0.0
            duration = float(container.duration) / 1_000_000 if container.duration else 0.0
            has_audio = any(s.type == "audio" for s in container.streams)
            mtime = path.stat().st_mtime
            return RecordingInfo(
                path=path, width=width, height=height, fps=fps or DEFAULT_FPS,
                frames_written=packets, frames_dropped=0,
                started_at=max(0.0, mtime - duration) if duration else mtime,
                offset_s=0.0, has_audio=has_audio, recovered=True,
            )
    except Exception:  # noqa: BLE001 — битый файл молча не теряем: он остаётся на месте для человека
        log.exception("Недописанное видео %s восстановить не получилось", path)
        return None


def recover_incomplete_videos(directory: object) -> int:
    """Восстановление после краша (M1 шаг 9, FR-16/AC-16.2): наши осиротевшие *.part.mp4 — в финальные.

    Берём только свои корни (плоские и в папках созвонов), только не свежие файлы (свежие, возможно,
    пишет прямо сейчас активная запись) и только те, что проба признала открываемым видео. Финальный
    файл на месте — не перезаписываем. Успех — переименование плюс sidecar с пометкой восстановления;
    мусор и чужие файлы остаются как есть и никого не роняют. Возвращает, сколько видео восстановлено.
    """
    from govorilka.transcript import _is_our_stem

    try:
        root = Path(directory)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    if not root.is_dir():
        return 0
    try:
        parts = sorted(root.rglob("*.part.mp4"))
    except OSError:
        log.exception("Не прочитал папку записей для восстановления видео")
        return 0
    recovered = 0
    for part in parts:
        stem = part.name[: -len(".part.mp4")]
        parent = part.parent
        if parent != root and not (parent.name == stem and parent.parent == root):
            continue
        if not _is_our_stem(stem):
            continue
        final = parent / f"{stem}.mp4"
        if final.exists():
            continue  # финал уже есть: он главнее, недельный .part не перезаписывает
        try:
            age_s = time.time() - part.stat().st_mtime
        except OSError:
            continue
        if age_s < RECOVERY_MIN_AGE_S:
            continue  # это, возможно, пишущаяся прямо сейчас запись — не мешаем
        info = _probe_video(part)
        if info is None:
            continue
        try:
            part.replace(final)
        except OSError:
            log.exception("Не переименовал восстановленное видео %s", part)
            continue
        try:
            write_sidecar(final.with_suffix(".md"), replace(info, path=final))
        except Exception:  # noqa: BLE001 — видео уже на месте; sidecar допишется ничего, но файл не теряем
            log.exception("Не записал sidecar восстановленного видео %s", final)
        recovered += 1
    return recovered


class ScreenRecorder:
    """Пишет кадры источника в mp4 отдельным потоком: захват не ждёт кодирования.

    session_t0 — монотонный момент начала записи звука (Session._t0): по нему считается
    offset_s для синхронизации. Переполненная очередь отбрасывает самый старый кадр:
    свежесть важнее полноты, отстающее видео хуже бесполезного.
    """

    def __init__(self, source: object, target: Path, session_t0: float | None = None,
                 fps: float = DEFAULT_FPS, queue_size: int = 90,
                 with_audio: bool = False, audio_rate: int = 16000, resolution: object = "native",
                 on_disk_low: Callable[[int], bool] | None = None,
                 on_disk_stop: Callable[[], None] | None = None,
                 free_space: Callable[[Path], object] | None = None,
                 disk_check_s: float = DISK_CHECK_S, disk_low_bytes: int = VIDEO_DISK_LOW_MIN) -> None:
        if not callable(getattr(source, "start", None)) or not callable(getattr(source, "stop", None)):
            raise ScreenError("Не задан источник экрана для записи")
        try:
            self._target = Path(target)
        except (TypeError, ValueError) as exc:
            raise ScreenError("Не указан файл для записи экрана") from exc
        self._source = source
        self._session_t0 = _seconds_or(session_t0) if session_t0 is not None else None
        self._fps = _fps_or(fps)
        self._queue: queue.Queue[Frame] = queue.Queue(maxsize=max(1, int(_seconds_or(queue_size, 90))))
        self._audio_queue: queue.Queue = queue.Queue(maxsize=512)  # куски звука от врезки сессии (M1 шаг 1)
        self._resolution = sanitize_resolution(resolution)  # потолок разрешения видео (M1 шаг 2)
        self._with_audio = bool(with_audio)
        rate = int(_seconds_or(audio_rate, 16000))
        self._audio_rate = min(48000, max(8000, rate)) if rate else 16000
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._info: RecordingInfo | None = None
        self._lock = threading.Lock()
        self._dropped = 0
        self._paused = False
        # M1 шаг 7 (FR-9): watchdog места — ниже порога спрашиваем человека (on_disk_low),
        # отказ/нет диалога — штатно завершаем видео и зовём on_disk_stop уже после финализации
        self._on_disk_low = on_disk_low if callable(on_disk_low) else None
        self._on_disk_stop = on_disk_stop if callable(on_disk_stop) else None
        self._free_space = free_space if callable(free_space) else _default_free_space
        self._disk_check_s = _check_interval_or(disk_check_s)
        self._disk_low_bytes = _disk_low_or(disk_low_bytes)

    @property
    def started(self) -> bool:
        return self._thread is not None

    @property
    def frames_dropped(self) -> int:
        with self._lock:
            return self._dropped

    def set_paused(self, paused: object) -> None:
        """Пауза записи, как у звука: кадры не пишем, но шкала времени не плывёт (pts — от taken_at)."""
        self._paused = bool(paused)

    def feed_audio(self, samples: object, taken_at: object) -> None:
        """Кусок звука (моно, float32, частота рекордера) с монотонной меткой — в микс видео (M1 шаг 1).

        Зовётся из потока захвата звука: никогда не бросает и не ждёт; переполненная очередь
        отбрасывает самый старый кусок, как у видео. Мусор на входе — кусок пропущен, запись цела.
        Два источника (микрофон и колонки) суммируются в кодировщике по общей шкале времени.
        """
        if self._paused or self._thread is None:
            return
        try:
            import numpy as np

            arr = np.asarray(samples, dtype=np.float32)
        except Exception:  # noqa: BLE001 — кусок мусором: пропускаем, поток захвата не падаем
            return
        if arr.ndim == 2 and arr.shape[1] == 1:
            arr = arr.reshape(-1)
        if arr.ndim != 1 or arr.size == 0:
            return
        item = (arr.copy(), _seconds_or(taken_at))
        try:
            self._audio_queue.put_nowait(item)
        except queue.Full:
            try:
                self._audio_queue.get_nowait()  # выкидываем самый старый кусок: отставать нельзя
            except queue.Empty:
                pass
            with contextlib.suppress(queue.Full):
                self._audio_queue.put_nowait(item)

    def start(self) -> None:
        if self._thread is not None:  # повторный старт игнорируем: один рекордер — одна запись
            return
        self._thread = threading.Thread(target=self._encode_loop, name="screen-recorder", daemon=True)
        self._thread.start()
        try:
            self._source.start(self._on_frame)
        except ScreenError:
            self._stop.set()
            raise
        except Exception as exc:  # noqa: BLE001 — источник отказал при старте
            self._stop.set()
            raise ScreenError("Не получилось начать запись экрана") from exc

    def stop(self) -> RecordingInfo:
        if self._thread is None:
            raise ScreenError("Запись экрана не начата")
        try:
            self._source.stop()
        except Exception:  # noqa: BLE001 — источник мог уже остановиться сам
            log.exception("Источник экрана не остановился чисто")
        self._stop.set()
        if threading.current_thread() is not self._thread:  # колбэк о месте зовёт stop из нашего же потока
            self._thread.join(timeout=60)
        if self._error is not None:
            raise ScreenError("Не получилось записать видео экрана") from self._error
        if self._info is None:
            raise ScreenError("Экран не записался: ни одного кадра")
        return self._info

    def __enter__(self) -> ScreenRecorder:
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._thread is not None:
            self.stop()

    def _on_frame(self, frame: object) -> None:
        if self._paused:  # пауза — намеренная: не считаем такие кадры потерянными
            return
        if (not isinstance(frame, Frame) or frame.width < 2 or frame.height < 2
                or len(frame.rgb) != frame.width * frame.height * 3):
            self._drop()
            return
        try:
            self._queue.put_nowait(frame)
        except queue.Full:
            try:
                self._queue.get_nowait()  # выкидываем самый старый кадр: отставать нельзя
            except queue.Empty:
                pass
            self._drop()
            try:
                self._queue.put_nowait(frame)
            except queue.Full:
                self._drop()

    def _drop(self) -> None:
        with self._lock:
            self._dropped += 1

    def _disk_low_now(self) -> bool:
        """Места ниже порога прямо сейчас (M1 шаг 7, AC-9.1)? Мусорный пробник — «не мешаем писать»."""
        try:
            free = self._free_space(self._target.parent)
        except Exception:  # noqa: BLE001 — диск не узнали: честнее продолжать, чем ронять видео
            log.exception("Не узнал свободное место на диске")
            return False
        if isinstance(free, bool):
            return False
        try:
            free_bytes = int(free)  # type: ignore[arg-type]
        except (OverflowError, TypeError, ValueError):
            return False
        if free_bytes != free_bytes or free_bytes >= self._disk_low_bytes:  # NaN и норма — мимо
            return False
        if self._on_disk_low is None:
            return True  # диалога нет — видео останавливается само (AC-9.2)
        try:
            return self._on_disk_low(free_bytes) is not True  # «продолжить» — только явное True
        except Exception:  # noqa: BLE001 — диалог упал: безопаснее остановить видео, чем писать в пустоту
            log.exception("Диалог о месте на диске не состоялся")
            return True

    def _encode_loop(self) -> None:
        import av
        import numpy as np

        temp = self._target.with_name(self._target.stem + ".part.mp4")  # .mp4 в конце: av.open определяет формат по расширению
        container = None
        stream = None
        first_t: float | None = None
        started_unix = 0.0
        last_pts = -1
        written = 0
        width = height = 0
        out_w = out_h = 0  # фактический размер видео после потолка разрешения (M1 шаг 2)
        last_frame_t: float | None = None  # момент прошлого записанного кадра: прореживание до целевого fps
        # M1 шаг 1: аудио и видео — от одного нуля (начало записи звука); без session_t0 ноль по первому кадру
        zero = self._session_t0
        rate = self._audio_rate
        astream = None
        audio_buf = np.empty(0, dtype=np.float32)
        buf_start = 0  # абсолютный индекс сэмпла audio_buf[0] от нуля шкалы
        emit_pos = 0   # следующий сэмпл звука, которого ещё не видел кодер
        audio_sent = 0
        pending_audio: list[tuple] = []  # куски, пришедшие до известного нуля
        disk_stop = False  # M1 шаг 7 (FR-9): место кончилось — завершаем файл штатно и зовём сессию
        next_disk_check = time.monotonic() + self._disk_check_s

        def integrate(samples: object, taken_at: float) -> None:
            """Кусок в микс-буфер по абсолютной позиции: источники суммируются, дырки — тишина."""
            nonlocal audio_buf, buf_start
            if zero is None:
                if len(pending_audio) < 512:
                    pending_audio.append((samples, taken_at))
                return
            start = round((taken_at - zero) * rate)
            alpha = np.asarray(samples, dtype=np.float32).reshape(-1)
            floor = max(buf_start, emit_pos)
            if start < floor:  # кусок частично уже отдан кодеру (или пришёл из прошлого) — берём хвост
                if floor - start >= len(alpha):
                    return
                alpha, start = alpha[floor - start:], floor
            end = start + len(alpha)
            have = buf_start + len(audio_buf)
            if end > have:
                grown = np.zeros(max(end - buf_start, 2 * len(audio_buf), 16384), dtype=np.float32)
                grown[:len(audio_buf)] = audio_buf
                audio_buf = grown
            audio_buf[start - buf_start:end - buf_start] += alpha

        def drain_audio() -> None:
            while True:
                try:
                    chunk_samples, chunk_t = self._audio_queue.get_nowait()
                except queue.Empty:
                    return
                integrate(chunk_samples, chunk_t)

        def flush_audio(limit: int) -> None:
            """Отдаёт кодеру звук до абсолютного сэмпла limit (время текущего кадра видео)."""
            nonlocal audio_buf, buf_start, emit_pos, audio_sent
            if astream is None or container is None:
                return
            limit = min(limit, buf_start + len(audio_buf))
            while emit_pos < limit:
                take = min(1024, limit - emit_pos)
                piece = np.clip(audio_buf[emit_pos - buf_start:emit_pos - buf_start + take], -1.0, 1.0)
                audio = av.AudioFrame.from_ndarray(piece.reshape(1, -1).copy(), format="flt", layout="mono")
                audio.sample_rate = rate  # без частоты фильтр кодера не инициализируется (EINVAL)
                audio.pts, audio.time_base = emit_pos, astream.time_base
                for packet in astream.encode(audio):
                    container.mux(packet)
                emit_pos += take
                audio_sent += take
            if emit_pos - buf_start > 32768:  # урежем голову буфера: дальше только хвост
                audio_buf = audio_buf[emit_pos - buf_start:].copy()
                buf_start = emit_pos

        try:
            while True:
                try:
                    frame = self._queue.get(timeout=0.05)
                except queue.Empty:
                    frame = None
                drain_audio()
                if self._stop.is_set() and frame is None and self._queue.empty() and self._audio_queue.empty():
                    break
                now = time.monotonic()
                if not self._paused and now >= next_disk_check:  # на паузе видео и так не растёт
                    next_disk_check = now + self._disk_check_s
                    if self._disk_low_now():
                        disk_stop = True
                        break
                if frame is None:
                    continue
                if first_t is None:
                    first_t = frame.taken_at
                    started_unix = time.time()
                    if zero is None:
                        zero = first_t  # общего нуля от сессии нет: шкала — от первого кадра
                        for chunk_samples, chunk_t in pending_audio:
                            integrate(chunk_samples, chunk_t)
                        pending_audio.clear()
                    width, height = frame.width // 2 * 2, frame.height // 2 * 2  # h264/yuv420p: чётные стороны
                    out_w, out_h = target_size(frame.width, frame.height, self._resolution)
                    self._target.parent.mkdir(parents=True, exist_ok=True)
                    container = av.open(str(temp), mode="w")
                    stream = container.add_stream("libx264", rate=self._fps, options={"preset": "veryfast", "crf": "28"})
                    stream.width, stream.height, stream.pix_fmt = out_w, out_h, "yuv420p"
                    stream.time_base = Fraction(1, self._fps)  # иначе None до первого пакета: pts присвоить некуда
                    if self._with_audio:
                        astream = container.add_stream("aac", rate=rate)
                        astream.codec_context.format = "fltp"  # planar float: кадры flt кодер пересчитает сам
                        astream.codec_context.layout = "mono"
                        astream.time_base = Fraction(1, rate)
                if zero is None or stream is None or container is None:  # unreachable, для типов
                    continue
                if last_frame_t is not None and frame.taken_at - last_frame_t < 1.0 / self._fps - 0.001:
                    continue  # источник чаще целевого fps: прореживаем, отставание не копим (M1 шаг 2)
                last_frame_t = frame.taken_at
                flush_audio(round((frame.taken_at - zero) * rate))  # звук — до этого кадра, порядок в файле ровный
                image = np.frombuffer(frame.rgb, dtype=np.uint8).reshape(frame.height, frame.width, 3)
                video = av.VideoFrame.from_ndarray(image[:height, :width].copy(), format="rgb24")
                if (out_w, out_h) != (width, height):
                    video = video.reformat(width=out_w, height=out_h, format="yuv420p")
                pts = max(last_pts + 1, round((frame.taken_at - zero) * self._fps), 0)
                video.pts, video.time_base = pts, stream.time_base
                last_pts = pts
                for packet in stream.encode(video):
                    container.mux(packet)
                written += 1
            if container is not None and stream is not None and written:
                drain_audio()
                flush_audio(buf_start + len(audio_buf))  # хвост звука после последнего кадра — тоже в файл
                for packet in stream.encode():
                    container.mux(packet)
                if astream is not None:
                    for packet in astream.encode():
                        container.mux(packet)
                container.close()
                container = None
                temp.replace(self._target)
                self._info = RecordingInfo(
                    path=self._target,
                    width=out_w,
                    height=out_h,
                    fps=float(self._fps),
                    frames_written=written,
                    frames_dropped=self.frames_dropped,
                    started_at=started_unix,
                    offset_s=(first_t - self._session_t0) if (first_t is not None and self._session_t0 is not None) else 0.0,
                    has_audio=audio_sent > 0,
                )
            elif container is not None:
                container.close()
                temp.unlink(missing_ok=True)
        except Exception as exc:  # noqa: BLE001 — кодировщик умер: ошибка долетит до stop() по-русски
            log.exception("Запись экрана оборвалась")
            self._error = exc
            with contextlib.suppress(Exception):  # контейнер уже мог умереть вместе с кодировщиком
                if container is not None:
                    container.close()
            temp.unlink(missing_ok=True)
        if disk_stop and self._on_disk_stop is not None:
            # файл уже завершён выше; сессия по колбэку положит sidecar и скажет человеку (AC-9.2)
            with contextlib.suppress(Exception):
                self._on_disk_stop()
