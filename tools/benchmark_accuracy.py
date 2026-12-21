"""Замер точности распознавания: CER и WER моделей на своих записях.

Рядом с каждым `.wav` лежит `.txt` с правильной расшифровкой — что должно было получиться.
Программа прогоняет записи через выбранные модели и печатает таблицу: меньше — точнее.
Числа пригодятся для сайта и обзоров, если считать их на одинаковом наборе записей.

    .venv/bin/python tools/benchmark_accuracy.py папка-с-записями --model gigaam-v3-e2e-rnnt

Модели должны быть скачаны (первый запуск Говорилки их скачивает).
"""

from __future__ import annotations

import argparse
import re
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # noqa: E402 — запуск из любого каталога

import numpy as np  # noqa: E402

from govorilka.audio_base import to_mono_16k  # noqa: E402
from govorilka.config import DEFAULT_MODEL  # noqa: E402
from govorilka.recognizer import Recognizer  # noqa: E402


def normalize(text: str) -> str:
    """Одинаковая запись у эталона и распознанного: строчные буквы, ё как е, без знаков препинания."""
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^\w\s]+", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def _distance(left: list, right: list) -> int:
    """Расстояние Левенштейна: сколько одиночных правок, чтобы одно стало другим."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for i, char in enumerate(left, 1):
        current = [i]
        for j, other in enumerate(right, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (char != other)))
        previous = current
    return previous[-1]


def cer(reference: str, hypothesis: str) -> float:
    """Доля символов, которые пришлось поправить. Пустой эталон с непустым ответом — ошибка целиком."""
    if not reference:
        return 0.0 if not hypothesis else 1.0
    return _distance(list(reference), list(hypothesis)) / len(reference)


def wer(reference: str, hypothesis: str) -> float:
    """Доля слов, которые пришлось поправить."""
    ref_words, hyp_words = reference.split(), hypothesis.split()
    if not ref_words:
        return 0.0 if not hyp_words else 1.0
    return _distance(ref_words, hyp_words) / len(ref_words)


def _read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2:
            raise SystemExit(f"Нужен 16-битный wav: {path}")
        raw = wf.readframes(wf.getnframes())
        return to_mono_16k(raw, wf.getnchannels(), wf.getframerate())


def _percent(value: float) -> str:
    return f"{value * 100:.1f}".replace(".", ",") + "%"


def benchmark(folder: Path, model_names: list[str]) -> int:
    pairs: list[tuple[Path, Path]] = []
    missing: list[Path] = []
    for audio in sorted(folder.rglob("*.wav")):
        reference = audio.with_suffix(".txt")
        if reference.is_file():
            pairs.append((audio, reference))
        else:
            missing.append(audio)
    if missing:
        names = ", ".join(str(path.relative_to(folder)) for path in missing[:5])
        print(f"Рядом с этими записями нет расшифровок .txt: {names}", file=sys.stderr)
        print("Положите рядом файл с правильным текстом — без него точность не измерить.", file=sys.stderr)
        return 1
    if not pairs:
        print(f"В папке нет записей .wav: {folder}", file=sys.stderr)
        return 1

    print(f"Записей: {len(pairs)}. Считаю, подождите — на полном наборе уходит несколько минут.")
    print(f"{'Модель':<28} {'CER':>8} {'WER':>8} {'Время':>9}")
    for name in model_names:
        try:
            recognizer = Recognizer(name)
        except Exception as exc:  # noqa: BLE001 — модель не скачалась или не открылась: печ причину и идём дальше
            print(f"{name:<28} не открылась: {exc}", file=sys.stderr)
            continue
        started = time.monotonic()
        cer_num = cer_den = wer_num = wer_den = 0
        for audio, reference in pairs:
            hypothesis = normalize(recognizer.transcribe(_read_wav(audio)) or "")
            truth = normalize(reference.read_text(encoding="utf-8"))
            cer_num += cer(truth, hypothesis) * max(len(truth), 1)
            cer_den += max(len(truth), 1)
            wer_num += wer(truth, hypothesis) * max(len(truth.split()), 1)
            wer_den += max(len(truth.split()), 1)
        seconds = int(time.monotonic() - started)
        print(f"{name:<28} {_percent(cer_num / cer_den):>8} {_percent(wer_num / wer_den):>8} {seconds:>7} с")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CER и WER моделей распознавания на записях с расшифровками")
    parser.add_argument("folder", help="папка с .wav и такими же по имени .txt")
    parser.add_argument("--model", action="append", help="модель из каталога; можно указать несколько раз")
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Нет такой папки: {folder}", file=sys.stderr)
        return 1
    return benchmark(folder, args.model or [DEFAULT_MODEL])


if __name__ == "__main__":
    sys.exit(main())
