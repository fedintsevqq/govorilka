#!/usr/bin/env python3
"""Нарезка созвонов в Whisper-датасет: аудио-сегменты по таймкодам расшифровок (tools/FINETUNE.md).

Транскрипт Говорилки хранит начало каждой реплики, но не её конец: конец реплики —
начало следующей строки (следующей реплики или служебной строки ★/↪). Служебные строки
границами служат, сегментами — нет. Нарезка идёт ffmpeg'ом (должен быть в PATH; на Windows
уже приходит с Говорилкой): wav 16 кГц моно + manifest.jsonl для обучения.

Запуск:
    python tools/prepare_whisper_dataset.py "C:\\…\\Govorilka" --paired папка_с_mp4 --out finetune-data/whisper
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

_STAMP = re.compile(r"^[*_]*\[(\d+):(\d{2})(?::(\d{2}))?\]")

# почты, телефоны и токены-секреты в обучающие транскрипты не пишем (тот же набор, что в export_summary_dataset)
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+7|8)?\s*\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)")
_SECRET = re.compile(
    r"\bsk-[A-Za-z0-9_\-]{16,}\b|\bgh[pousr]_[A-Za-z0-9_]{20,}\b|\bgithub_pat_\S{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"
    r"|\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b|\b[0-9a-fA-F]{32,}\b"
)


def redact(text: str) -> str:
    """Почты, телефоны и похожие на секреты токены — заглушками; имена и суммы не трогаем."""
    text = _SECRET.sub("[secret]", text)
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub("[phone]", text)


def _seconds(g1: str, g2: str, g3: str | None) -> float:
    if g3 is not None:  # h:mm:ss
        return int(g1) * 3600 + int(g2) * 60 + int(g3)
    return int(g1) * 60 + int(g2)


def parse_talk(text: str) -> list[tuple[float, str, str, bool]]:
    """Строки «Разговора»: (секунды, говорящий, текст, служебная?).

    Форматы Говорилки (transcript.format_line): реплика «**[mm:ss] Имя:** текст»,
    отметка «**[mm:ss] ★ текст**», заметка «_[mm:ss] текст_». Отметки и заметки —
    служебные: сегментами не становятся, но границей реплики служат.
    """
    rows: list[tuple[float, str, str, bool]] = []
    in_talk = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped == "## Разговор":
            in_talk = True
            continue
        if stripped.startswith("## ") and in_talk:
            break
        if not in_talk:
            continue
        stamp = _STAMP.match(stripped)
        if not stamp:
            continue  # перевод «> EN: …», пустые строки и главы сегмента не дают
        seconds = _seconds(stamp.group(1), stamp.group(2), stamp.group(3))
        rest = stripped[stamp.end():].strip()
        if rest.startswith("★") or stripped.startswith("_"):
            rows.append((seconds, "", rest.lstrip("★").strip(), True))
            continue
        speaker, sep, body = rest.partition(":**")
        if sep:
            rows.append((seconds, speaker.strip(), body.strip(), False))
        else:
            rows.append((seconds, "", rest, True))  # незнакомый формат — граница, не сегмент
    return rows


def plan_segments(rows: list[tuple[float, str, str, bool]]) -> list[dict]:
    """Сегменты-реплики: служебные строки пропускаем, но границей они служат."""
    indexes = [i for i, row in enumerate(rows) if not row[3] and row[2].strip()]
    segments: list[dict] = []
    for index in indexes:
        following = rows[index + 1] if index + 1 < len(rows) else None
        if following is None:  # последняя реплика: длительность оцениваем по длине текста
            end = rows[index][0] + max(2.0, len(rows[index][2]) / 13.0)
        else:
            end = following[0]
        start = rows[index][0]
        if end > start:
            segments.append({"start": start, "end": end, "speaker": rows[index][1], "text": redact(rows[index][2])})
    return segments


def cut_segments(audio: Path, segments: list[dict], out_dir: Path) -> list[dict]:
    """ffmpeg-нарезка wav 16k mono; возвращает записи manifest'а с путями."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        raise SystemExit("ffmpeg не найден в PATH (на Windows он идёт с Говорилкой; в WSL поставьте: sudo apt install ffmpeg)")
    manifest: list[dict] = []
    existing = [int(match.group(1)) for path in out_dir.glob("seg-*.wav")
                if (match := re.fullmatch(r"seg-(\d+)\.wav", path.name))]
    start_index = (max(existing) + 1) if existing else 0  # вторая партия не перезаписывает сегменты первой
    for offset, segment in enumerate(segments):
        i = start_index + offset
        target = out_dir / f"seg-{i:05d}.wav"
        duration = segment["end"] - segment["start"]
        subprocess.run(
            [ffmpeg, "-y", "-v", "error", "-ss", str(segment["start"]), "-t", str(duration),
             "-i", str(audio), "-ar", "16000", "-ac", "1", str(target)],
            check=True,
        )
        manifest.append({"audio_filepath": str(target), "text": segment["text"], "duration": duration})
    return manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="Папка архива расшифровок Говорилки")
    parser.add_argument("--paired", required=True, help="Папка с записями созвонов (.mp4/.mkv/.wav), имя файла = имени .md")
    parser.add_argument("--out", default="finetune-data/whisper", help="Куда писать сегменты и manifest.jsonl")
    args = parser.parse_args(argv)
    out_dir = Path(args.out)
    manifest_all: list[dict] = []
    for md_path in sorted(Path(args.folder).glob("*.md")):
        audio = next((Path(args.paired) / (md_path.stem + ext) for ext in (".mp4", ".mkv", ".mov", ".wav")), None)
        if audio is None or not audio.is_file():
            continue  # без пары сказано честно в логе вызывающего — здесь просто пропускаем
        rows = parse_talk(md_path.read_text(encoding="utf-8-sig"))
        segments = plan_segments(rows)
        if not segments:
            continue
        print(f"{md_path.name}: сегментов {len(segments)}")
        manifest_all += cut_segments(audio, segments, out_dir)
    manifest_path = out_dir / "manifest.jsonl"
    out_dir.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in manifest_all) + ("\n" if manifest_all else ""),
        encoding="utf-8",
    )
    print(f"Всего сегментов: {len(manifest_all)} → {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
