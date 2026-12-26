"""Модель ленты транскрипта для QML.

Строки: реплики, отметки ★, служебные пометки (пауза) и черновики фраз в конце. Подряд идущие
реплики одного говорящего группируются: имя показывается только у первой. Цвет говорящего —
номер в палитре (QML сам берёт цвет под светлую или тёмную тему).

Обновляется только изменившийся хвост: при обычном дописывании в ListView вставляется одна
строка, а не перерисовывается весь созвон.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QObject, Qt, Signal

from govorilka.config import SOURCE_MIC, SPEAKER_ME
from govorilka.pipeline import TextEvent
from govorilka.search import TAGS, classify, entities
from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, Utterance, format_offset

ME = -1  # номер цвета «Я»


@dataclass(frozen=True)
class Row:
    kind: str  # speech / mark / note / partial
    time: str
    speaker: str
    text: str
    color: int  # -1 — «Я», 0.. — номер собеседника в палитре
    first: bool  # первая реплика в группе одного говорящего
    key: object  # чем строка отличается от соседей: сама реплика или черновик источника
    voice_id: str = ""  # стабильный ярлык голоса: по нему переименовываем и красим, даже если показано имя
    marks: tuple = ()  # сомнительные слова: {"start", "end", "score", "reason"} для подсветки в ленте
    translation: str = ""  # живой перевод реплики (LT-1 шаг 5): вторая строка карточки
    translation_state: str = ""  # "" / "pending" (переводим…) / "ready" / "failed" (плашка с повтором)
    translation_lang: str = ""  # LT-2 шаг 3: язык перевода («ru» — подпись RU:, иначе EN:)
    start: float = -1.0  # M2 шаг 1: секунда начала строки от нуля транскрипта; <0 — неизвестно (видео ищет кадр по ней)
    tags: tuple = ()  # волна 3 (Q4): смысловые сорта реплики (decision/deadline/money) — фильтр ленты
    entities: tuple = ()  # волна 3 (Q4): сущности для подсветки: {"start", "end", "kind"} в тексте строки


ROLES = {
    Qt.ItemDataRole.UserRole + 1: b"kind",
    Qt.ItemDataRole.UserRole + 2: b"time",
    Qt.ItemDataRole.UserRole + 3: b"speaker",
    Qt.ItemDataRole.UserRole + 4: b"text",
    Qt.ItemDataRole.UserRole + 5: b"colorIndex",
    Qt.ItemDataRole.UserRole + 6: b"first",
    Qt.ItemDataRole.UserRole + 7: b"voiceId",
    Qt.ItemDataRole.UserRole + 8: b"marks",
    Qt.ItemDataRole.UserRole + 9: b"translation",
    Qt.ItemDataRole.UserRole + 10: b"translationState",
    Qt.ItemDataRole.UserRole + 11: b"start",  # M2 шаг 1: секунда начала строки для видео
    Qt.ItemDataRole.UserRole + 12: b"translationLang",  # LT-2 шаг 3: язык перевода реплики
    Qt.ItemDataRole.UserRole + 13: b"tags",  # волна 3 (Q4): смысловые сорта реплики
    Qt.ItemDataRole.UserRole + 14: b"entities",  # волна 3 (Q4): сущности для подсветки
}
_FIELDS = {role: name.decode() for role, name in ROLES.items()}
_ATTR = {"kind": "kind", "time": "time", "speaker": "speaker", "text": "text", "colorIndex": "color", "first": "first",
        "voiceId": "voice_id", "marks": "marks", "translation": "translation",
        "translationState": "translation_state", "start": "start", "translationLang": "translation_lang",
        "tags": "tags", "entities": "entities"}


class SpeakerColors:
    """Номер цвета по порядку появления говорящего: первый собеседник всегда один и тот же цвет."""

    def __init__(self) -> None:
        self._order: dict[str, int] = {}

    def index(self, speaker: str, source: str) -> int:
        if speaker == SPEAKER_ME or source == SOURCE_MIC:
            return ME
        if speaker not in self._order:
            self._order[speaker] = len(self._order)
        return self._order[speaker]

    def reset(self) -> None:
        self._order.clear()


def _mark_dicts(marks: tuple) -> tuple:
    """confidence.Mark → словари для QML: роли отдают только простые типы."""
    return tuple({"start": m.start, "end": m.end, "score": round(m.score, 3), "reason": m.reason} for m in marks)


def build_rows(
    utterances: list[Utterance],
    partials: list[TextEvent],
    colors: SpeakerColors,
    names: Callable[[str], str] = lambda voice: voice,
    pending: object = None,
    failed: object = None,
    feed_filter: str = "",
) -> list[Row]:
    """names — как показывать ярлык голоса недосказанной фразы (имя, если человека уже подписали).

    pending/failed — id реплик с переводом в работе/сбоем (LT-1 шаг 5): из них строка ленты
    узнаёт своё состояние; мусором — просто без состояний, а не падение окна.

    feed_filter (волна 3, Q4) — смысловой сорт из search.TAGS: лента показывает только реплики
    этого сорта; сорт мусором — без фильтра. Реплики несут теги и сущности (подсветка в QML).
    """
    if not isinstance(utterances, (list, tuple)):
        utterances = []  # реплики мусором: строк нет, а не TypeError всего окна
    if not isinstance(partials, (list, tuple)):
        partials = []
    if not isinstance(colors, SpeakerColors):
        colors = SpeakerColors()  # цвета мусором: свежие, а не AttributeError на index
    pending_ids = set(pending) if isinstance(pending, (set, frozenset, list, tuple)) else set()
    failed_ids = set(failed) if isinstance(failed, (set, frozenset, list, tuple)) else set()
    wanted = feed_filter.strip().lower() if isinstance(feed_filter, str) else ""
    if wanted not in TAGS:
        wanted = ""  # сорт мусором — лента как обычно, а не пустая
    rows: list[Row] = []
    previous_speaker: str | None = None
    for u in utterances:
        if not isinstance(u, Utterance):
            continue  # реплика не от транскрипта: пропускаем строку, а не падаем на source
        if u.source == SOURCE_MARK:
            if wanted:
                previous_speaker = None
                continue  # фильтр ленты: отметки и паузы в сортированную выборку не входят
            rows.append(Row("mark", format_offset(u.start), "", u.text, 0, True, u, start=_start_or(u.start)))
            previous_speaker = None
        elif u.source == SOURCE_NOTE:
            if wanted:
                previous_speaker = None
                continue
            rows.append(Row("note", format_offset(u.start), "", u.text, 0, True, u, start=_start_or(u.start)))
            previous_speaker = None
        else:
            tags = classify(u.text)
            if wanted and wanted not in tags:
                continue  # реплика другого сорта фильтру не отвечает; группу не рвём
            voice = u.voice_id or u.speaker
            first = voice != previous_speaker
            if u.translation:
                state = "ready"
            elif id(u) in pending_ids:
                state = "pending"
            elif id(u) in failed_ids:
                state = "failed"
            else:
                state = ""
            rows.append(Row("speech", format_offset(u.start), u.speaker, u.text, colors.index(voice, u.source), first, u, voice,
                            _mark_dicts(u.marks), u.translation, state, start=_start_or(u.start),
                            translation_lang=getattr(u, "translation_lang", "") or "",
                            tags=tags, entities=entities(u.text)))
            previous_speaker = voice
    partials = [e for e in partials if isinstance(e, TextEvent)]  # черновики не от конвейера пропускаем целиком
    for event in sorted(partials, key=lambda e: e.start):
        if not event.text:
            continue
        partial_tags = classify(event.text)
        if wanted and wanted not in partial_tags:
            continue  # недосказанная фраза фильтру пока не отвечает — прячем, как в записи не годится
        rows.append(
            Row(
                "partial",
                format_offset(event.start),
                names(event.speaker) if callable(names) else event.speaker,
                event.text,
                colors.index(event.speaker, event.source),
                True,
                ("partial", event.source, event.text),
                event.speaker,
                start=_start_or(event.start),
                tags=partial_tags,
                entities=entities(event.text),
            )
        )
    return rows


def common_prefix(old: list[Row], new: list[Row]) -> int:
    """Сколько первых строк совпадает целиком (та же реплика, та же группа, тот же цвет)."""
    if not isinstance(old, (list, tuple)) or not isinstance(new, (list, tuple)):
        return 0  # списки мусором: общего начала нет, а не TypeError на переборе
    count = 0
    for a, b in zip(old, new, strict=False):  # короткий список и задаёт конец общего начала
        if a != b:  # строки неизменяемые: равенство учитывает и реплику, и группу, и цвет
            break
        count += 1
    return count


def _start_or(value: object) -> float:
    """Секунда начала строки мусором — −1 (неизвестно): видео такие строки пропускает (M2 шаг 1)."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return -1.0
    return number if math.isfinite(number) and number >= 0 else -1.0


def _int_or(value: object, fallback: int) -> int:
    try:
        return int(value)  # type: ignore[arg-type] — значение приходит от мыши/вызывающих любым
    except (OverflowError, TypeError, ValueError):
        return fallback


class TranscriptModel(QAbstractListModel):
    countChanged = Signal()  # noqa: N815 — имя для QML

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._rows: list[Row] = []
        self._colors = SpeakerColors()

    # ---------- для QML ----------

    def roleNames(self) -> dict[int, QByteArray]:  # noqa: N802
        return {role: QByteArray(name) for role, name in ROLES.items()}

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802, B008
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        field = _FIELDS.get(role)
        if field is None:
            return None
        return getattr(self._rows[index.row()], _ATTR[field])

    # ---------- обновление ----------

    def clear(self) -> None:
        self.beginResetModel()
        self._rows = []
        self._colors.reset()
        self.endResetModel()
        self.countChanged.emit()

    def update(
        self, utterances: list[Utterance], partials: list[TextEvent], names: Callable[[str], str] = lambda v: v,
        pending: object = None, failed: object = None, feed_filter: str = "",
    ) -> None:
        new = build_rows(utterances, partials, self._colors, names, pending, failed, feed_filter)
        keep = common_prefix(self._rows, new)
        if keep < len(self._rows):
            self.beginRemoveRows(QModelIndex(), keep, len(self._rows) - 1)
            self._rows = self._rows[:keep]
            self.endRemoveRows()
        if keep < len(new):
            self.beginInsertRows(QModelIndex(), keep, len(new) - 1)
            self._rows = new
            self.endInsertRows()
        else:
            self._rows = new
        self.countChanged.emit()

    @property
    def rows(self) -> list[Row]:
        return list(self._rows)

    def selection_text(self, start_row: int, start_pos: int, end_row: int, end_pos: int) -> str:
        """Текст выделения в ленте: от символа start_pos строки start_row до символа end_pos строки end_row.

        Внутри одной реплики — сам кусок текста. Через несколько строк — по строке на реплику, с временем и говорящим,
        как в «Скопировать весь разговор»: иначе в чате не понять, кто что сказал.
        """
        if not self._rows:
            return ""
        start_row, end_row = _int_or(start_row, 0), _int_or(end_row, _int_or(start_row, 0))
        start_pos, end_pos = _int_or(start_pos, 0), _int_or(end_pos, 0)  # позиции мусором — от начала строки
        last = len(self._rows) - 1
        start_row, end_row = max(0, min(start_row, last)), max(0, min(end_row, last))
        if (end_row, end_pos) < (start_row, start_pos):
            start_row, start_pos, end_row, end_pos = end_row, end_pos, start_row, start_pos
        if start_row == end_row:
            row = self._rows[start_row]
            return row.text[max(0, start_pos):max(0, end_pos)] if row.kind in ("speech", "partial") else row_line(row)
        lines = []
        for number in range(start_row, end_row + 1):
            row = self._rows[number]
            if row.kind not in ("speech", "partial"):
                lines.append(row_line(row))
                continue
            text = row.text
            if number == start_row:
                text = text[max(0, start_pos):]
            if number == end_row:
                text = text[:max(0, end_pos)]
            if text.strip():
                lines.append(row_line(row, text.strip()))
        return "\n".join(lines)


def row_line(row: Row, text: str | None = None) -> str:
    """Строка ленты в том же виде, что и в скопированном разговоре: «[00:05] Собеседник 1: текст»."""
    if not isinstance(row, Row):  # строка мусором: только заданный текст, а не AttributeError на kind/text
        return "" if text is None else str(text)
    body = row.text if text is None else text
    if row.kind == "mark":
        return f"[{row.time}] ★ {body}"
    if row.kind == "note":
        return f"[{row.time}] {body}"
    return f"[{row.time}] {row.speaker}: {body}"
