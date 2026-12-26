"""Миниатюры кадров записи экрана для ленты реплик (M2 шаг 3, FR-15).

Провайдер `image://thumbs/<секунда видео>`: кадр извлекает PyAV (seek к ключевому
кадру и декодирование до нужного момента), уменьшает до THUMB_WIDTH пикселей и кэширует
по (файл видео, полусекундная корзина). QML запрашивает превью только у видимых строк
и в своём потоке загрузки картинок, поэтому открытие транскрипта не ждёт все кадры
сразу (AC-15.2). Видео не выбрано или кадр не извлёкся — пустая картинка: QML прячет
элемент, лента выглядит как прежде (AC-15.1).
"""

from __future__ import annotations

import logging
import math
import threading
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage
from PySide6.QtQuick import QQuickImageProvider

log = logging.getLogger(__name__)

THUMB_WIDTH = 320  # ширина превью в ленте: на экране стрипа достаточно, файл не толстый
_MAX_DECODE = 4000  # кадров вперёд от ключевого — предохранитель от бесконечного декодирования


def extract_frame(path: Path, at_s: float, width: int = THUMB_WIDTH) -> QImage | None:
    """Кадр видео на момент `at_s` секунд, уменьшенный до `width` пикселей по ширине.

    None — не нашлось: нет PyAV, файл не открывается, видеопотока нет, декодировать нечего.
    Момент за концом файла отдаёт последний кадр (превью хоть какое-то лучше никакого).
    """
    try:
        import av
    except Exception:  # noqa: BLE001 — без PyAV миниатюр нет, но падаем не мы
        log.exception("Не смог открыть видео для миниатюры %s: нет PyAV", path)
        return None
    try:
        with av.open(str(path)) as container:
            stream = next((item for item in container.streams if item.type == "video"), None)
            if stream is None:
                return None
            base = float(stream.time_base) if stream.time_base else 0.0
            if base > 0:
                with _suppress_seek_errors():
                    container.seek(int(at_s / base), stream=stream)
            chosen = None
            for index, frame in enumerate(container.decode(stream)):
                if index > _MAX_DECODE:
                    break
                chosen = frame
                moment = frame.time
                if moment is not None and moment >= at_s - 1e-6:
                    break
            if chosen is None:
                return None
            array = chosen.to_ndarray(format="rgb24")
    except Exception:  # noqa: BLE001 — битое видео: превью нет, лента живёт дальше
        log.exception("Не извлёк кадр из %s на %.2f с", path, at_s)
        return None
    height, width_px = int(array.shape[0]), int(array.shape[1])
    image = QImage(array.tobytes(), width_px, height, width_px * 3, QImage.Format.Format_RGB888).copy()
    if width and width_px > width:
        image = image.scaled(width, max(1, round(width * height / width_px)),
                             Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
    return image


class _suppress_seek_errors:
    """Seek мимо — не фатально: декодирование с начала найдёт нужный кадр (дольше, но верно)."""

    def __enter__(self) -> None:
        return None

    def __exit__(self, exc_type: object, _exc: object, _tb: object) -> bool:
        return exc_type is not None


class VideoThumbProvider(QQuickImageProvider):
    """Кадры текущего видео бэкенда по секунде от его начала; запросы идут из потоков загрузки QML."""

    def __init__(self, backend: object) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._backend = backend  # состояние видео (файл) живёт в бэкенде; здесь только читаем
        self._cache: dict[tuple[str, int], QImage] = {}
        self._lock = threading.Lock()

    def requestImage(self, image_id: str, size: QSize, _requested_size: QSize) -> QImage:  # noqa: N802 — имя зовёт Qt
        path = getattr(self._backend, "_video_file", None)
        if path is None:
            return QImage()
        try:
            at_s = float(image_id)
        except (TypeError, ValueError):
            return QImage()
        if not math.isfinite(at_s) or at_s < 0:
            return QImage()
        key = (str(path), round(at_s * 4))  # корзина в четверть секунды: соседние моменты делят кадр
        with self._lock:
            cached = self._cache.get(key)
        if cached is not None:
            _report_size(size, cached)
            return cached
        image = extract_frame(Path(path), at_s)
        if image is None or image.isNull():
            return QImage()
        with self._lock:
            self._cache[key] = image
        _report_size(size, image)
        return image


def _report_size(size: QSize, image: QImage) -> None:
    """Сообщить Qt размер картинки (контракт провайдера); его капризы не должны ронять запрос."""
    try:
        size.setWidth(image.width())
        size.setHeight(image.height())
    except (AttributeError, TypeError, RuntimeError):
        pass
