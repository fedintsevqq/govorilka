"""Экспорт созвона в Markdown для баз знаний (Obsidian, Notion): YAML-frontmatter и [[wikilinks]].

Обычный .md (Transcript.to_markdown) остаётся как был: его читают поиск по архиву и правка
реплик. Этот вариант — для заметок: дата и участники в frontmatter, говорящие — ссылки
[[Имя]], чтобы созвоны связывались в граф базы знаний.
"""

from __future__ import annotations

import re
import zipfile
from datetime import datetime
from pathlib import Path

from govorilka import docx_export
from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, format_line, format_offset

_SERVICE_SOURCES = (SOURCE_MARK, SOURCE_NOTE)  # служебные строки (паузы, отметки): без говорящего и ссылок


def _one_line(text: object) -> str:
    """Одна строка без переводов строки и лишних пробелов; не-строка — пусто (как в transcript)."""
    return " ".join(text.split()) if isinstance(text, str) else ""


def _link_name(name: object) -> str:
    """Имя для [[wikilink]]: одна строка, скобки (разорвут ссылку) заменены пробелами."""
    cleaned = _one_line(name).replace("[", " ").replace("]", " ")
    return " ".join(cleaned.split())


def _yaml_string(text: str) -> str:
    """Строка в двойных кавычках для YAML: кавычки, обратные слэши и управляющие символы не ломают frontmatter."""
    escaped = re.sub(r"[\x00-\x1f\x7f]", " ", text)
    escaped = escaped.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _participants(utterances: list[object]) -> list[str]:
    """Говорящие для frontmatter: уникальные, в порядке первого появления, служебные строки — мимо."""
    names: list[str] = []
    for utterance in utterances:
        if getattr(utterance, "source", "") in _SERVICE_SOURCES:
            continue
        name = _link_name(getattr(utterance, "speaker", ""))
        if name and name not in names:
            names.append(name)
    return names


def _line(utterance: object) -> str:
    """Строка реплики как в обычном Markdown, но говорящий — [[wikilink]] (Obsidian свяжет заметки)."""
    if getattr(utterance, "source", "") in _SERVICE_SOURCES:
        return format_line(utterance, markdown=True)  # type: ignore[arg-type]  # служебные строки — прежний формат
    stamp = f"[{format_offset(getattr(utterance, 'start', 0.0))}]"
    name = _link_name(getattr(utterance, "speaker", ""))
    label = f"[[{name}]]" if name else "—"  # без имени — тире, а не пустая ссылка, как в format_line
    line = f"**{stamp} {label}:** {_one_line(getattr(utterance, 'text', ''))}"
    translated = _one_line(getattr(utterance, "translation", ""))  # живой перевод второй строкой, как в обычном .md
    if translated:
        tag = "RU" if getattr(utterance, "translation_lang", "") == "ru" else "EN"
        line += f"\n> {tag}: {translated}"
    return line


def obsidian_markdown(transcript: object) -> str:
    """Markdown для Obsidian/Notion: frontmatter (тема, дата, участники) + разговор с wikilinks.

    Мусор вместо разговора — пустая строка, а не падение: экспорт зовут из UI с любыми данными.
    """
    utterances = getattr(transcript, "utterances", None)
    if utterances is None:
        return ""
    try:
        items = list(utterances)
    except (AttributeError, TypeError, ValueError):
        return ""
    started = getattr(transcript, "started_at", None)
    if not isinstance(started, datetime):
        started = datetime.now()  # битое время начала — сейчас, как в Transcript
    title = _one_line(getattr(transcript, "title", "")) or "Созвон"  # пустая тема — «Созвон», как в обычном .md
    lines = [
        "---",
        f"title: {_yaml_string(title)}",
        f"date: {started:%Y-%m-%d}",
        f"created: {started:%Y-%m-%d %H:%M}",
    ]
    participants = _participants(items)
    if participants:  # пустой список в frontmatter не нужен никому
        lines.append("participants:")
        lines += [f"  - {_yaml_string(f'[[{name}]]')}" for name in participants]
    lines += ["source: Говорилка", "tags:", "  - созвон", "---", "", f"# {title}", ""]
    summary_text = getattr(transcript, "summary", "")
    summary_text = summary_text.strip() if isinstance(summary_text, str) else ""
    if summary_text:  # итоги наверху — как в обычном .md, ради них файл чаще всего и открывают
        lines += ["## Итоги", "", summary_text, "", "## Разговор", ""]
    try:
        for utterance in items:
            lines.append(_line(utterance))
            lines.append("")
    except (AttributeError, TypeError, ValueError):
        return ""
    return "\n".join(lines)


def _existing_video(video_path: object) -> Path | None:
    """Видео для пакета: только существующий файл; мусор и отсутствие — пакет просто без видео."""
    try:
        path = Path(video_path)  # type: ignore[arg-type]  # путь может прийти чем угодно от вызывающего
    except (TypeError, ValueError):
        return None
    return path if path.is_file() else None


def write_package(target: Path, transcript: object, video_path: object = None) -> None:
    """Пакет созвона (.zip) для отправки людям: транскрипт с итогами (.md), Word (.docx) и видео, если есть.

    Видео пишется потоком с диска без пережатия (оно уже сжато, а весить может гигабайты).
    Разговора нет — русская ValueError; файл собирается через временный: читатель не увидит половину пакета.
    """
    try:
        target = Path(target)  # путь строкой от вызывающего — нормализуем
    except (TypeError, ValueError) as exc:
        raise ValueError("Не указан файл для сохранения пакета") from exc
    try:
        markdown = transcript.to_markdown()  # type: ignore[attr-defined]  # разговор приходит duck-typed
        stem = Path(transcript.default_filename()).stem  # type: ignore[attr-defined]
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("Пока нечего собирать в пакет") from exc
    if not isinstance(markdown, str):
        raise ValueError("Пока нечего собирать в пакет")
    video = _existing_video(video_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".part")
    with zipfile.ZipFile(temp, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{stem}.md", markdown)
        archive.writestr(f"{stem}.docx", docx_export.document_bytes(markdown))
        if video is not None:
            archive.write(video, arcname=video.name, compress_type=zipfile.ZIP_STORED)
    temp.replace(target)
