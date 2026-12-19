"""Запись звука на Linux: заглушка с тем же интерфейсом, что у Windows и Mac.

Говорилка записывает созвоны на Windows и macOS. На Linux (например, в CI или на сервере)
программа запускается, итоги и поиск работают с готовыми расшифровками, а любая попытка
записи вежливо объясняет, что нужна другая система.
"""

from __future__ import annotations

import queue

from govorilka.audio_base import AudioChunk, AudioError, Capture, DeviceInfo

UNSUPPORTED = "Запись созвонов пока работает только на Windows и macOS"


class AudioSystem:
    """Интерфейс тот же, что в audio_windows и audio_mac, но устройства не открываются."""

    def __init__(self) -> None:
        pass

    def close(self) -> None:
        pass

    def default_mic(self) -> DeviceInfo:
        raise AudioError(UNSUPPORTED)

    def default_loopback(self) -> DeviceInfo:
        raise AudioError(UNSUPPORTED)

    def open_capture(self, device: DeviceInfo, out: "queue.Queue[AudioChunk]") -> Capture:
        raise AudioError(UNSUPPORTED)

    @staticmethod
    def default_signature() -> tuple[str, str] | None:
        """На Linux нет отслеживания смены устройств — подпись не меняется."""
        return None
