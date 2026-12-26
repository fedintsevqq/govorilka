"""Запись звука на Linux: микрофон и всё, что играет в колонках (монитор динамиков).

Захват идёт через PulseAudio — он же работает под PipeWire, поэтому покрывает почти все
современные дистрибутивы. Звук читается готовым 16 кГц моно: сервер сам пересчитывает
и сводит каналы, лишних библиотек не нужно. Источники ищем утилитой `pactl`, а сами
честные потоки открываем через libpulse-simple.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import queue
import subprocess
import threading
import time

from govorilka.audio_base import CHUNK_SECONDS, AudioChunk, AudioError, DeviceInfo, int16_to_mono
from govorilka.config import SAMPLE_RATE

log = logging.getLogger(__name__)

NO_PULSE = "Не нашёл звуковую систему PulseAudio или PipeWire — запись недоступна"

PA_STREAM_RECORD = 2
PA_SAMPLE_S16LE = 3

_FRAMES = int(SAMPLE_RATE * CHUNK_SECONDS)
STOP_WAIT_S = 2.0  # сколько ждём поток чтения при остановке: обычное чтение возвращается за кусок (~0,1 с)


class _SampleSpec(ctypes.Structure):
    _fields_ = [("format", ctypes.c_int), ("rate", ctypes.c_uint32), ("channels", ctypes.c_uint8)]


def _load_pulse() -> ctypes.CDLL:
    """libpulse-simple: путь ищем сами, библиотека есть в каждом десктопном Linux."""
    name = ctypes.util.find_library("pulse-simple") or "libpulse-simple.so.0"
    try:
        lib = ctypes.CDLL(name)
    except OSError as exc:
        log.warning("Не загрузил libpulse-simple: %s", exc)  # английский текст загрузчика — только в журнал
        raise AudioError(NO_PULSE) from exc
    lib.pa_simple_new.restype = ctypes.c_void_p
    lib.pa_simple_new.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_char_p,
        ctypes.POINTER(_SampleSpec), ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int),
    ]
    lib.pa_simple_read.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_int)]
    lib.pa_simple_read.restype = ctypes.c_int
    lib.pa_simple_free.argtypes = [ctypes.c_void_p]
    return lib


def _pactl(*args: str) -> str:
    """Ответ pactl; LC_ALL=C, чтобы разбор не зависел от языка системы."""
    try:
        # окружение наследуем целиком: pactl находит сокет звуковой системы по XDG_RUNTIME_DIR / PULSE_SERVER,
        # и затирание окружения оставило бы программу без устройств; LC_ALL=C — чтобы разбор не зависел от языка
        result = subprocess.run(["pactl", *args], capture_output=True, text=True, timeout=5, check=False,
                                env=dict(os.environ, LC_ALL="C"))
    except FileNotFoundError as exc:  # pactl может быть не установлен — это не падение, а понятная ошибка
        raise AudioError(f"{NO_PULSE}: утилита pactl не найдена") from exc
    except subprocess.TimeoutExpired as exc:
        raise AudioError(f"pactl {args[0]} не ответил за 5 секунд") from exc
    if result.returncode != 0:
        raise AudioError(f"pactl {args[0]} не ответил: {result.stderr.strip() or result.returncode}")
    return result.stdout


def _default_from_info() -> tuple[str | None, str | None]:
    """«Default Source: …» и «Default Sink: …» из pactl info (для старых версий без get-default-*)."""
    source = sink = None
    for line in _pactl("info").splitlines():
        key, _, value = line.partition(":")
        if key.strip() == "Default Source":
            source = value.strip()
        elif key.strip() == "Default Sink":
            sink = value.strip()
    return source, sink


def _default_names() -> tuple[str, str]:
    """(микрофон, динамики) — имена источника и тракта по умолчанию."""
    source: str | None
    sink: str | None
    try:
        source = _pactl("get-default-source").strip()
        sink = _pactl("get-default-sink").strip()
        if source and sink:
            return source, sink
    except (AudioError, OSError, subprocess.SubprocessError):
        pass
    try:
        source, sink = _default_from_info()
    except (AudioError, OSError, subprocess.SubprocessError):
        source = sink = None  # и старый pactl молчит — значит звуковой системы нет
    if not source or not sink:
        raise AudioError(NO_PULSE)
    return source, sink


def _source_info(name: str) -> tuple[int, int, int]:
    """(номер, частота, каналы) источника из `pactl list short sources`; не нашлось — 16 кГц моно."""
    index, rate, channels = 0, SAMPLE_RATE, 1
    try:
        for line in _pactl("list", "short", "sources").splitlines():
            fields = line.split("\t")
            if len(fields) >= 4 and fields[1] == name:
                index = int(fields[0])
                spec = fields[3]  # например «s16le 2ch 44100Hz»
                for part in spec.split():
                    if part.endswith("Hz"):
                        rate = int(part[:-2])
                    elif part.endswith("ch"):
                        channels = int(part[:-2])
                break
    except (AudioError, OSError, ValueError, subprocess.SubprocessError):
        pass
    return index, rate, channels


class AudioSystem:
    """Интерфейс тот же, что в audio_windows и audio_mac."""

    def __init__(self) -> None:
        self._pulse: ctypes.CDLL | None = None  # грузим лениво: только когда дошло до записи

    def close(self) -> None:
        self._pulse = None

    def default_mic(self) -> DeviceInfo:
        name, _sink = _default_names()
        index, rate, channels = _source_info(name)
        return DeviceInfo(index=index, name=name, rate=rate, channels=channels)

    def default_loopback(self) -> DeviceInfo:
        _source, sink = _default_names()
        monitor = f"{sink}.monitor"  # звук компьютера — это монитор динамиков
        index, rate, channels = _source_info(monitor)
        return DeviceInfo(index=index, name=monitor, rate=rate, channels=channels)

    def open_capture(self, device: DeviceInfo, out: "queue.Queue[AudioChunk]") -> "Capture":
        if self._pulse is None:
            self._pulse = _load_pulse()
        return Capture(self._pulse, device, out)

    @staticmethod
    def default_signature() -> tuple[str, str] | None:
        """Меняется, когда в системе выбрали другие микрофон или динамики."""
        try:
            return _default_names()
        except Exception as exc:  # noqa: BLE001 — проверка не должна ронять запись
            log.warning("Не узнал устройства по умолчанию: %s", exc)
            return None


class Capture:
    """Поток с устройства: фоновый поток читает куски звука и складывает их в очередь."""

    def __init__(self, pulse: ctypes.CDLL, device: DeviceInfo, out: "queue.Queue[AudioChunk]") -> None:
        self.device = device
        self._pulse = pulse
        self._out = out
        self._stop = threading.Event()
        self._alive = True
        spec = _SampleSpec(PA_SAMPLE_S16LE, SAMPLE_RATE, 1)  # сервер сам пересчитает и сведёт каналы
        error = ctypes.c_int(0)
        handle = pulse.pa_simple_new(
            None, b"govorilka", PA_STREAM_RECORD, device.name.encode("utf-8"), b"govorilka capture",
            ctypes.byref(spec), None, None, ctypes.byref(error),
        )
        if not handle:
            raise AudioError(f"Не открыл устройство «{device.name}» (код {error.value})")
        self._handle = handle
        self._thread = threading.Thread(target=self._run, name="capture-linux", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        size_bytes = _FRAMES * 2  # int16
        buffer = ctypes.create_string_buffer(size_bytes + 1)
        while not self._stop.is_set():
            error = ctypes.c_int(0)
            if self._pulse.pa_simple_read(self._handle, buffer, size_bytes, ctypes.byref(error)) < 0:
                log.warning("Чтение %s остановилось (код %s)", self.device.name, error.value)
                self._alive = False
                break
            samples = int16_to_mono(buffer.raw[:size_bytes], 1)
            try:
                self._out.put_nowait(AudioChunk(samples, time.monotonic() - CHUNK_SECONDS))
            except queue.Full:
                log.warning("Очередь звука переполнена, кусок пропущен (%s)", self.device.name)

    def is_alive(self) -> bool:
        return self._alive

    def stop(self) -> None:
        self._stop.set()
        # ждём поток, но не бесконечно: если сервер звука завис или пропал посреди чтения,
        # pa_simple_read может не вернуться, и остановка записи подвесила бы всё приложение
        self._thread.join(timeout=STOP_WAIT_S)
        if self._handle is not None:  # повторная остановка (сессия зовёт и то и другое) не должна падать
            if self._thread.is_alive():
                # освобождать handle под живым чтением нельзя: поток обратится к освобождённой памяти
                log.error("Поток звука «%s» не остановился за %.0f с: оставляю устройство открытым", self.device.name, STOP_WAIT_S)
                return
            self._pulse.pa_simple_free(self._handle)
            self._handle = None
