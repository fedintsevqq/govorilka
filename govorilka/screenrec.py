"""Запись экрана в видео рядом с расшифровкой: кадры, рекордер в .mp4 и синхронизация с репликами.

Фаза 1 — фундамент: общий интерфейс источника кадров (`ScreenSource`), рекордер, который
кодирует кадры в mp4 через PyAV (ffmpeg уже в зависимостях ради чтения видео), и метаданные
синхронизации (`RecordingInfo` + боковой файл *.video.json рядом с транскриптом): время реплики
в транскрипте — секунды от начала записи звука, а у видео — от его первого кадра; `offset_s`
связывает две шкалы, поэтому клик по реплике открывает видео в нужном месте и наоборот.

Источники кадров: сейчас один — Qt (`QtScreenSource`, таймер в GUI-потоке, главный экран):
работает на всех трёх системах, но снимает программно и не так плавно, как нативные пути.
Нативные бэкенды подключаются следующими фазами за тот же интерфейс: macOS — расширение
Swift-хелпера ScreenCaptureKit (`mac/audiotap.swift` уже пишет системный звук тем же путём),
Windows — DXGI Desktop Duplication, Linux/Wayland — PipeWire-портал.
"""

from __future__ import annotations

import contextlib
import json
import logging
import math
import queue
import threading
import time
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

DEFAULT_FPS = 5  # кадров в секунду для записи экрана созвона: текст на экране — слайды, а не кино


class ScreenError(RuntimeError):
    """Что-то мешает записать экран: нет доступа, не нашёлся экран, не закодировалось видео."""


def _seconds_or(value: object, default: float = 0.0) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _fps_or(value: object) -> int:
    try:
        fps = int(float(value))  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return DEFAULT_FPS
    return min(30, max(1, fps))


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
    )


class ScreenRecorder:
    """Пишет кадры источника в mp4 отдельным потоком: захват не ждёт кодирования.

    session_t0 — монотонный момент начала записи звука (Session._t0): по нему считается
    offset_s для синхронизации. Переполненная очередь отбрасывает самый старый кадр:
    свежесть важнее полноты, отстающее видео хуже бесполезного.
    """

    def __init__(self, source: object, target: Path, session_t0: float | None = None,
                 fps: float = DEFAULT_FPS, queue_size: int = 90) -> None:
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
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self._info: RecordingInfo | None = None
        self._lock = threading.Lock()
        self._dropped = 0
        self._paused = False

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
        try:
            while True:
                try:
                    frame = self._queue.get(timeout=0.1)
                except queue.Empty:
                    if self._stop.is_set():
                        break
                    continue
                if first_t is None:
                    first_t = frame.taken_at
                    started_unix = time.time()
                    width, height = frame.width // 2 * 2, frame.height // 2 * 2  # h264/yuv420p: чётные стороны
                    self._target.parent.mkdir(parents=True, exist_ok=True)
                    container = av.open(str(temp), mode="w")
                    stream = container.add_stream("libx264", rate=self._fps, options={"preset": "veryfast", "crf": "28"})
                    stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
                    stream.time_base = Fraction(1, self._fps)  # иначе None до первого пакета: pts присвоить некуда
                if first_t is None or stream is None or container is None:  # unreachable, для типов
                    continue
                image = np.frombuffer(frame.rgb, dtype=np.uint8).reshape(frame.height, frame.width, 3)
                video = av.VideoFrame.from_ndarray(image[:height, :width].copy(), format="rgb24")
                pts = max(last_pts + 1, round((frame.taken_at - first_t) * self._fps))
                video.pts, video.time_base = pts, stream.time_base
                last_pts = pts
                for packet in stream.encode(video):
                    container.mux(packet)
                written += 1
            if container is not None and stream is not None and written:
                for packet in stream.encode():
                    container.mux(packet)
                container.close()
                container = None
                temp.replace(self._target)
                self._info = RecordingInfo(
                    path=self._target,
                    width=width,
                    height=height,
                    fps=float(self._fps),
                    frames_written=written,
                    frames_dropped=self.frames_dropped,
                    started_at=started_unix,
                    offset_s=(first_t - self._session_t0) if (first_t is not None and self._session_t0 is not None) else 0.0,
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
