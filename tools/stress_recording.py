"""Стресс-тест длинной записи: часы созвона за минуты, без микрофона и колонок.

Куски звука из файла крутятся в записи как настоящий микрофон и звук компьютера:
распознавание, разделение голосов, автосохранение и сторож устройств работают как обычно.
В конце печатается память программы — главный, ради чего тест и запускают: с длинным созвоном
она не должна расти с каждым часом.

Модели должны быть скачаны (первый запуск Говорилки их скачивает). Перед релизом:

    .venv/bin/python tools/stress_recording.py --minutes 120
"""

from __future__ import annotations

import argparse
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # noqa: E402 — запуск из любого каталога

import numpy as np  # noqa: E402

from govorilka.audio_base import CHUNK_SECONDS, AudioChunk, DeviceInfo, to_mono_16k  # noqa: E402
from govorilka.config import SAMPLE_RATE, Settings  # noqa: E402
from govorilka.engines import load_engines  # noqa: E402
from govorilka.pipeline import TextEvent  # noqa: E402
from govorilka import session as session_module  # noqa: E402

STEP_SIM_MIN = 15  # как часто печатаем память: каждые 15 минут «созвона»


def _load_chunks(path: Path) -> list[np.ndarray]:
    """Звуковой файл → куски по 0.1 с, моно 16 кГц, как от настоящего устройства."""
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2:
            raise SystemExit(f"Нужен файл 16-бит: {path}")
        raw = wf.readframes(wf.getnframes())
        mono = to_mono_16k(raw, wf.getnchannels(), wf.getframerate())
    step = int(SAMPLE_RATE * CHUNK_SECONDS)
    chunks = [mono[i : i + step] for i in range(0, len(mono) - step + 1, step)]
    if not chunks:
        raise SystemExit(f"В файле нет звука: {path}")
    return chunks


class _LoopCapture:
    """Отдаёт записи куски из файла, как микрофон: свой поток, свои метки времени."""

    def __init__(self, device: DeviceInfo, out: "queue.Queue[AudioChunk]", chunks: list[np.ndarray], speed: float) -> None:
        self.device = device
        self._out = out
        self._chunks = chunks
        self._speed = speed
        self._stop = threading.Event()
        self._sent = 0
        self._thread = threading.Thread(target=self._pump, name=f"stress-{device.name}", daemon=True)
        self._thread.start()

    def _pump(self) -> None:
        base = _FakeAudioSystem.base_t
        while not self._stop.is_set():
            chunk = self._chunks[self._sent % len(self._chunks)]
            self._out.put(AudioChunk(chunk, base + self._sent * CHUNK_SECONDS))
            self._sent += 1
            time.sleep(CHUNK_SECONDS / self._speed)

    def is_alive(self) -> bool:
        return not self._stop.is_set()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)


class _FakeAudioSystem:
    """Подмена устройства звука: вместо микрофона — файл, память и потоки настоящие."""

    chunks: list[np.ndarray] = []
    speed: float = 4.0
    base_t: float = 0.0

    def __init__(self) -> None:
        self._captures: list[_LoopCapture] = []

    def default_mic(self) -> DeviceInfo:
        return DeviceInfo(0, "стресс: микрофон", SAMPLE_RATE, 1)

    def default_loopback(self) -> DeviceInfo:
        return DeviceInfo(1, "стресс: звук компьютера", SAMPLE_RATE, 1)

    def open_capture(self, device: DeviceInfo, out: "queue.Queue[AudioChunk]") -> _LoopCapture:
        capture = _LoopCapture(device, out, type(self).chunks, type(self).speed)
        self._captures.append(capture)
        return capture

    @staticmethod
    def default_signature() -> tuple[str, str]:
        return ("стресс-файл", "стресс")  # устройства не меняются: сторожу переподключаться незачем

    def close(self) -> None:
        for capture in self._captures:
            capture.stop()


def _rss_mb() -> int | None:
    """Сколько памяти занимает процесс сейчас, в мегабайтах."""
    try:
        with open("/proc/self/statm", encoding="ascii") as f:
            pages = int(f.read().split()[1])
        return pages * os.sysconf("SC_PAGE_SIZE") // 1024**2
    except (OSError, ValueError, IndexError):
        pass
    try:
        out = subprocess.run(["ps", "-o", "rss=", "-p", str(os.getpid())], capture_output=True, text=True, check=False)
        return int(out.stdout.strip()) // 1024
    except (ValueError, OSError):
        return None


def _peak_mb() -> int | None:
    try:
        import resource
    except ImportError:  # Windows: пик не узнаем, хватит текущего
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // 1024**2 if sys.platform == "darwin" else peak // 1024  # на macOS байты, на Linux килобайты


def main() -> int:
    parser = argparse.ArgumentParser(description="Стресс-тест длинной записи на файле-заменителе микрофона")
    parser.add_argument("--minutes", type=float, default=120, help="сколько минут «созвона» проверить (по умолчанию 120)")
    parser.add_argument("--speed", type=float, default=4.0, help="во сколько раз быстрее настоящего времени (по умолчанию 4)")
    parser.add_argument("--fixture", default=str(ROOT / "tests" / "fixtures" / "speech_ru.wav"), help="звуковой файл-замена")
    args = parser.parse_args()

    fixture = Path(args.fixture)
    if not fixture.is_file():
        print(f"Нет файла: {fixture}", file=sys.stderr)
        return 1
    chunks = _load_chunks(fixture)
    _FakeAudioSystem.chunks = chunks
    _FakeAudioSystem.speed = max(args.speed, 0.5)

    out_dir = Path(tempfile.mkdtemp(prefix="govorilka-stress-"))
    settings = Settings(transcripts_dir=str(out_dir), echo_filter=False)  # эхо-фильтр мешал бы: он для настоящих колонок
    print(f"Гружу модели ({settings.model})…", flush=True)
    engines = load_engines(settings.model, lambda text: print(f"  {text}", flush=True))

    finals = {"count": 0}

    def on_text(event: TextEvent) -> None:
        if event.kind == "final" and event.text.strip():
            finals["count"] += 1

    session_module.AudioSystem = _FakeAudioSystem
    _FakeAudioSystem.base_t = time.monotonic()
    session = session_module.Session(
        settings, engines, "стресс-запись", on_text, lambda *_: None, lambda message: print(f"  {message}", flush=True)
    )
    print(f"Запись идёт {args.minutes:g} минут созвона в {args.speed:g} раз быстрее реального времени…", flush=True)
    session.start()

    start_rss = _rss_mb()
    started = time.monotonic()
    wall_budget = args.minutes * 60.0 / _FakeAudioSystem.speed
    next_report = STEP_SIM_MIN
    try:
        while time.monotonic() - started < wall_budget:
            time.sleep(5)
            sim_min = (time.monotonic() - started) * _FakeAudioSystem.speed / 60
            if sim_min >= next_report:
                print(f"  {sim_min:.0f} мин записи: реплик {finals['count']}, память {_rss_mb()} МБ", flush=True)
                next_report += STEP_SIM_MIN
    except KeyboardInterrupt:
        print("Прервали — останавливаю запись…", flush=True)
    path = session.stop()
    end_rss = _rss_mb()

    problems = []
    if path is None or not path.exists() or path.stat().st_size == 0:
        problems.append("файл записи пустой или не появился")
    if finals["count"] == 0:
        problems.append("ни одной реплики не распозналось")
    print()
    print(f"Готово: {args.minutes:g} минут созвона, финальных реплик: {finals['count']}, файл: {path}")
    print(f"Память: была {start_rss} МБ, стала {end_rss} МБ, пик {_peak_mb()} МБ")
    print("Смотрим на рост между «была» и «стала»: часы созвона не должны добавлять сотни мегабайт.")
    if problems:
        print(f"Плохо: {'; '.join(problems)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
