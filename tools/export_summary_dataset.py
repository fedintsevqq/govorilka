#!/usr/bin/env python3
"""Архив Говорилки — в SFT-датасет для дообучения модели итогов (tools/FINETUNE.md).

Каждый файл расшифровки с готовыми «Итогами» превращается в пример:
system (промпт шаблона) + user («Разговор:» + формат, как в рантайме) + assistant (итоги как есть).
Шаблон определяется по характерным заголовкам итогов. Файлы без итогов пропускаются.

Запуск (Windows или WSL2, нужен только Python из Говорилки):
    python tools/export_summary_dataset.py "C:\\Users\\Вы\\Downloads\\Govorilka" --out finetune-data/train.jsonl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from govorilka import summary  # noqa: E402

# почты, телефоны и похожие на секреты токены в обучающий датасет не попадают:
# jsonl может уехать в логи/шару, а на обучение «anna@corp.ru» и ключи только вредят
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_PHONE = re.compile(r"(?<!\d)(?:\+7|8)?\s*\(?\d{3}\)?[\s\-]?\d{3}[\s\-]?\d{2}[\s\-]?\d{2}(?!\d)")
_SECRET = re.compile(
    r"\bsk-[A-Za-z0-9_\-]{16,}\b|\bgh[pousr]_[A-Za-z0-9_]{20,}\b|\bgithub_pat_\S{20,}"
    r"|\bAKIA[0-9A-Z]{16}\b|\bxox[baprs]-[A-Za-z0-9\-]{10,}\b"
    r"|\beyJ[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\b|\b[0-9a-fA-F]{32,}\b"
)


def redact(text: str) -> str:
    """Вырезать из текста почты, телефоны и токены, похожие на секреты (имена и числа-суммы не трогаем)."""
    text = _SECRET.sub("[secret]", text)
    text = _EMAIL.sub("[email]", text)
    return _PHONE.sub("[phone]", text)


_TEMPLATE_HINTS = (
    ("standup", ("### Сделано", "### Блокеры")),
    ("one_on_one", ("### Ключевые темы", "### Сильные стороны")),
    ("client", ("### Задача клиента",)),
    ("deal", ("### Резюме сделки",)),
    ("team", ("### Что обсудили",)),
)


def detect_template(summary_text: str) -> str:
    """Шаблон по характерным заголовкам итогов; не узнан — общий формат ("")."""
    for key, hints in _TEMPLATE_HINTS:
        if any(hint in summary_text for hint in hints):
            return key
    return ""


def split_sections(text: str) -> tuple[str, str]:
    """(итоги, разговор) из Markdown транскрипта; пусто там, чего в файле нет."""
    lines = text.splitlines()
    summary_lines: list[str] = []
    talk_lines: list[str] = []
    mode: str | None = None
    for line in lines:
        stripped = line.strip()
        if stripped == "## Итоги":
            mode = "summary"
            continue
        if stripped == "## Разговор":
            mode = "talk"
            continue
        if stripped.startswith("## [") and mode == "talk":
            continue  # заголовок главы внутри разговора: в промпт итогов он не идёт
        if stripped.startswith("## ") and mode is not None:
            mode = None
            continue
        if mode == "summary":
            summary_lines.append(line)
        elif mode == "talk":
            talk_lines.append(line)
    return "\n".join(summary_lines).strip(), "\n".join(talk_lines).strip()


def records_from_file(path: Path) -> list[dict]:
    """Один файл архива — ноль или один SFT-пример (messages + шаблон + источник)."""
    try:
        text = Path(path).read_text(encoding="utf-8-sig")
    except OSError:
        return []
    summary_text, talk = split_sections(text)
    if not summary_text or len(talk) < 20:
        return []  # без итогов учить не на чем; совсем крошечный разговор — шум, а не пример
    summary_text, talk = redact(summary_text), redact(talk)
    template = detect_template(summary_text)
    fmt = summary.template_format(template)
    return [{
        "messages": [
            {"role": "system", "content": summary.template_system(template)},
            {"role": "user", "content": f"Разговор:\n\n{talk}\n\n{fmt}"},
            {"role": "assistant", "content": summary_text},
        ],
        "template": template,
        "source": str(path),
    }]


def collect(folder: Path) -> list[dict]:
    """Все примеры архива (плоская папка и подпапки созвонов)."""
    records: list[dict] = []
    for path in sorted({*Path(folder).glob("*.md"), *Path(folder).glob("*/*.md")}):
        records += records_from_file(path)
    return records


def split_train_val(records: list[dict], val_ratio: float) -> tuple[list[dict], list[dict]]:
    """Деление по файлу-источнику (хэш пути): один созвон целиком в train или в val, не кусками."""
    train: list[dict] = []
    val: list[dict] = []
    for record in records:
        digest = int(hashlib.sha256(str(record.get("source", "")).encode()).hexdigest()[:8], 16)
        (val if digest % 1000 < val_ratio * 1000 else train).append(record)
    return train, val


def write_jsonl(records: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="Папка архива расшифровок Говорилки (Downloads\\Govorilka)")
    parser.add_argument("--out", default="finetune-data/train.jsonl", help="Куда писать обучающую выборку")
    parser.add_argument("--val-out", default="finetune-data/val.jsonl", help="Куда писать отложенную выборку")
    parser.add_argument("--val-ratio", type=float, default=0.08, help="Доля отложенных файлов (0–1)")
    args = parser.parse_args(argv)
    records = collect(Path(args.folder))
    train, val = split_train_val(records, args.val_ratio)
    write_jsonl(train, Path(args.out))
    write_jsonl(val, Path(args.val_out))
    print(f"Примеров с итогами: {len(records)} (обучение {len(train)}, проверка {len(val)})")
    print(f"Train: {args.out}\nVal:   {args.val_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
