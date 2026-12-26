"""Общие типы и преобразования звука для всех платформ."""

from __future__ import annotations

from dataclasses import dataclass
from math import gcd
from typing import Protocol

import numpy as np
from scipy.signal import resample_poly

from govorilka.config import SAMPLE_RATE

CHUNK_SECONDS = 0.1


@dataclass(frozen=True)
class AudioChunk:
    samples: np.ndarray  # float32, моно, 16 кГц
    t: float  # time.monotonic() начала куска


@dataclass(frozen=True)
class DeviceInfo:
    index: int
    name: str
    rate: int
    channels: int


class AudioError(RuntimeError):
    pass


class PermissionDeniedError(AudioError):
    """macOS не дала доступ к звуку. service — имя службы для `tccutil reset`: ScreenCapture или Microphone."""

    def __init__(self, service: str, message: str) -> None:
        super().__init__(message)
        self.service = service


class Capture(Protocol):
    device: DeviceInfo

    def is_alive(self) -> bool: ...

    def stop(self) -> None: ...


def resample_mono(data: np.ndarray, rate: int) -> np.ndarray:
    """float32 моно любой частоты -> 16 кГц."""
    if not isinstance(rate, (int, float)) or isinstance(rate, bool) or rate <= 0:  # битая частота — понятная ошибка вместо TypeError изнутри
        raise AudioError(f"Устройство звука сообщило непонятную частоту дискретизации: {rate}")
    try:
        rate = int(rate)  # NaN/inf проходят проверку выше (сравнения с ними False), но int() их не берёт
    except (OverflowError, ValueError):
        raise AudioError(f"Устройство звука сообщило непонятную частоту дискретизации: {rate}") from None
    if data is None:  # asarray(None) дал бы [nan]: звука не пришло — пусто честно
        return np.zeros(0, dtype=np.float32)
    try:
        data = np.asarray(data, dtype=np.float32).reshape(-1)
    except (TypeError, ValueError):
        return np.zeros(0, dtype=np.float32)  # мусор вместо звука — пусто, а не AttributeError на astype
    if rate == SAMPLE_RATE:
        return data
    g = gcd(rate, SAMPLE_RATE)
    return np.asarray(resample_poly(data, SAMPLE_RATE // g, rate // g), dtype=np.float32)


class StreamResampler:
    """Пересчёт в 16 кГц потоком (soxr): фильтр помнит хвост прошлого куска, поэтому на стыках нет искажений.

    Раньше каждый кусок по 0.1 с пересчитывался отдельно, и 10 раз в секунду на стыке появлялась
    ошибка до −36 дБ. Фильтр придерживает около 33 мс звука до следующего куска; для живой речи это незаметно.
    Один экземпляр на один поток звука.
    """

    def __init__(self, rate: int) -> None:
        import soxr

        if isinstance(rate, bool):
            raise AudioError(f"Устройство звука сообщило непонятную частоту дискретизации: {rate}")
        try:
            rate = int(rate)  # OverflowError — у бесконечной частоты, как и NaN у ValueError выше
        except (OverflowError, TypeError, ValueError):
            raise AudioError(f"Устройство звука сообщило непонятную частоту дискретизации: {rate}") from None
        if rate <= 0:
            raise AudioError(f"Устройство звука сообщило непонятную частоту дискретизации: {rate}")
        self.rate = rate
        self._stream = None if rate == SAMPLE_RATE else soxr.ResampleStream(rate, SAMPLE_RATE, 1, dtype="float32")

    def process(self, mono: np.ndarray) -> np.ndarray:
        if mono is None:
            return np.zeros(0, dtype=np.float32)
        try:
            samples = np.asarray(mono, dtype=np.float32).reshape(-1)
        except (TypeError, ValueError):
            return np.zeros(0, dtype=np.float32)  # кусок не массивом — пустой, как и None выше
        if self._stream is None:
            return samples
        return np.asarray(self._stream.resample_chunk(samples), dtype=np.float32)


def int16_to_mono(raw: bytes, channels: int) -> np.ndarray:
    """int16 interleaved -> float32 моно той же частоты. Обрубок кадра от звуковой карты не должен ронять поток."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        return np.zeros(0, dtype=np.float32)  # звука нет — пусто, а не TypeError на len
    try:
        channels = int(channels)
    except (TypeError, ValueError, OverflowError):  # Inf числом каналов: int() на нём — OverflowError
        channels = 1
    frames = len(raw) // 2 // max(1, channels)
    data = np.frombuffer(raw, dtype=np.int16, count=frames * max(1, channels)).astype(np.float32) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data


def to_mono_16k(raw: bytes, channels: int, rate: int) -> np.ndarray:
    """int16 interleaved -> float32 моно 16 кГц."""
    return resample_mono(int16_to_mono(raw, channels), rate)
