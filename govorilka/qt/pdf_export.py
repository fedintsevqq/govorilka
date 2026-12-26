"""Транскрипт в PDF для отправки людям: рендер Markdown через Qt (QPdfWriter), без новых зависимостей.

Живёт в Qt-слое осознанно: страницам нужен шрифт и печать QTextDocument — ядру без GUI это не нужно.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtGui import QPageSize, QPdfWriter, QTextDocument


def write_pdf(path: Path, markdown: str) -> None:
    """Пишет PDF через временный файл: читатель не увидит половину документа (как docx_export)."""
    try:
        path = Path(path)  # путь строкой от вызывающего — нормализуем
    except (TypeError, ValueError) as exc:
        raise ValueError("Не указан файл для сохранения PDF") from exc
    if not isinstance(markdown, str):  # не текст — пустой документ, а не TypeError в setMarkdown
        markdown = ""
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".part")
    document = QTextDocument()
    document.setMarkdown(markdown)
    writer = QPdfWriter(str(temp))
    writer.setPageSize(QPageSize(QPageSize.A4))
    document.print_(writer)
    del writer  # конец записи и освобождение файла — иначе Windows не даст replace (файл ещё открыт писателем)
    temp.replace(path)
