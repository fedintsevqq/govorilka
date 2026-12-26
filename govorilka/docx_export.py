"""Сохранение разговора в Word (.docx): обычный zip с XML внутри, без лишних библиотек.

Файл открывается в Word, «Pages» и «Google Документах». Пишется то же, что и в Markdown:
заголовки разделов, реплики со временем, выделенные отметки и списки из итогов.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

ROOT_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""

DOCUMENT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
<w:body>{body}<w:sectPr><w:pgSz w:w="11906" w:h="16838"/></w:sectPr></w:body>
</w:document>"""


# Символы, запрещённые в XML 1.0: escape() их не убирает, а Word такой файл не открывает
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _runs(text: str, *, bold: bool = False, italic: bool = False, size: int | None = None) -> str:
    """Текст с **выделением** — в куски Word: нечётные куски между звёздочками становятся жирными."""
    out = []
    for index, raw_piece in enumerate(re.split(r"\*\*(.+?)\*\*", text)):
        piece = _ILLEGAL_XML.sub(" ", raw_piece)
        if not piece:
            continue
        props = ""
        if bold or index % 2 == 1:
            props += "<w:b/>"
        if italic:
            props += "<w:i/>"
        if size is not None:
            props += f'<w:sz w:val="{size}"/>'
        run_props = f"<w:rPr>{props}</w:rPr>" if props else ""
        out.append(f"<w:r>{run_props}<w:t xml:space=\"preserve\">{escape(piece)}</w:t></w:r>")
    return "".join(out)


def _paragraph(line: str) -> str:
    """Строка Markdown — абзац Word: заголовки крупнее и жирнее, списки с точкой, заметки — курсивом."""
    text, size, italic = line, None, False
    if line.startswith("# "):
        text, size = line[2:], 32  # полуторный кегль: заголовок разговора
    elif line.startswith("## "):
        text, size = line[3:], 28
    elif line.startswith("### "):
        text, size = line[4:], 26
    elif line.startswith("> "):
        text, italic = line[2:], True  # перевод реплики: цитата в Markdown — курсив в Word
    elif line.startswith(("- ", "* ")):
        text = "• " + line[2:]
    if text.startswith("_") and text.endswith("_") and len(text) > 1:  # пауза и заметка в транскрипте
        text, italic = text[1:-1], True
    return f"<w:p>{_runs(text, italic=italic, size=size)}</w:p>"


def _document(markdown: str) -> str:
    body = "".join(_paragraph(line) if line.strip() else "<w:p/>" for line in markdown.splitlines())
    return DOCUMENT.format(body=body)


def document_bytes(markdown: str) -> bytes:
    """Готовый .docx байтами (для пакета созвона): те же части, что пишет write(), но в памяти."""
    if not isinstance(markdown, str):  # не текст — пустой документ, а не AttributeError
        markdown = ""
    markdown = markdown.encode("utf-8", "replace").decode("utf-8")  # lone surrogate из JSON провайдера ронял сборку XML
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", CONTENT_TYPES)
        archive.writestr("_rels/.rels", ROOT_RELS)
        archive.writestr("word/document.xml", _document(markdown))
    return buffer.getvalue()


def write(path: Path, markdown: str) -> None:
    """Пишет .docx через временный файл: читатель не увидит половину документа."""
    try:
        path = Path(path)  # путь строкой от вызывающего — нормализуем
    except (TypeError, ValueError) as exc:
        raise ValueError("Не указан файл для сохранения документа") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".part")
    temp.write_bytes(document_bytes(markdown))
    temp.replace(path)
