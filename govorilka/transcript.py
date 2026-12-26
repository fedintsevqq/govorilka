"""Транскрипт созвона: реплики, Markdown и автосохранение на диск."""

from __future__ import annotations

import contextlib
import errno
import logging
import math
import os
import re
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from govorilka import textclean

if TYPE_CHECKING:  # только для типов: confidence импортирует transcript, живой импорт дал бы цикл
    from govorilka.chapters import Chapter
    from govorilka.confidence import Mark

log = logging.getLogger(__name__)

SOURCE_MARK = "mark"  # отметка момента («тут обсуждали баг»)
SOURCE_NOTE = "note"  # служебная строка: пауза, продолжение записи


@dataclass(frozen=True)
class Utterance:
    speaker: str
    start: float  # секунды от начала записи
    text: str
    end: float = -1.0  # -1 — конец неизвестен, считаем равным началу
    source: str = ""  # откуда звук: mic, system или file (см. config.SOURCE_*)
    voice_id: str = ""  # стабильный ярлык голоса («Собеседник 2»); speaker — то, что показываем (может быть именем)
    marks: tuple[Mark, ...] = ()  # сомнительные слова — где распознавание могло напутать
    translation: str = ""  # живой перевод реплики (LT-1): пусто — перевода нет
    translation_lang: str = ""  # LT-2: язык перевода («en»/«ru»); пусто — перевод LT-1, язык английский

    def __post_init__(self) -> None:
        # поля мусором: числа и строки приведены к безопасным — сравнение end < start не должно падать
        object.__setattr__(self, "start", _seconds_or(self.start, 0.0))
        object.__setattr__(self, "end", _seconds_or(self.end, -1.0))
        for field in ("speaker", "text", "source", "voice_id", "translation", "translation_lang"):
            if not isinstance(getattr(self, field), str):
                object.__setattr__(self, field, "")
        if self.translation_lang not in ("en", "ru"):
            object.__setattr__(self, "translation_lang", "")  # мусорный язык — как отсутствие: писатель берёт EN
        if not isinstance(self.marks, tuple):
            object.__setattr__(self, "marks", tuple(self.marks) if isinstance(self.marks, list) else ())
        if self.end < self.start:
            object.__setattr__(self, "end", self.start)


def _seconds_or(value: object, default: float) -> float:
    try:
        # время реплики приходит любым от вызывающих
        number = float(value)  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def format_offset(seconds: float) -> str:
    total = max(0, int(seconds)) if math.isfinite(seconds) else 0  # битое время — начало ленты, а не падение
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:d}:{minutes:02d}:{secs:02d}" if hours else f"{minutes:02d}:{secs:02d}"


WINDOWS_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_filename(title: str) -> str:
    if not isinstance(title, str):
        return ""
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", title).strip().strip(".")
    cleaned = re.sub(r"\s+", "_", cleaned)[:60]
    head, dot, tail = cleaned.partition(".")
    if head.upper() in WINDOWS_RESERVED:
        # Windows не создаст файл с именем устройства — и с расширением тоже («CON.md» запрещено так же, как «CON», аудит B-06)
        cleaned = head + "_" + (dot + tail if dot else "")
    return cleaned


_WORD_RE = re.compile(r"\w+")


def _remap_marks(old_text: str, new_text: str, marks: tuple[Mark, ...]) -> tuple[Mark, ...]:
    """Переносит метки на те же слова после чистки текста.

    Слово, которое сама чистка изменила («Олга» → «Ольга»), метку теряет. Остальные слова не должны
    терять подсветку из-за заглавной буквы в начале или словарями поправленного соседа слева.
    """
    if not marks:
        return ()
    old_spans = [(m.start(), m.end(), m.group().casefold().replace("ё", "е")) for m in _WORD_RE.finditer(old_text)]
    new_spans = [(m.start(), m.end(), m.group().casefold().replace("ё", "е")) for m in _WORD_RE.finditer(new_text)]
    matcher = SequenceMatcher(a=[w for _, _, w in old_spans], b=[w for _, _, w in new_spans], autojunk=False)
    moved: dict[int, int] = {}
    for tag, i1, i2, j1, _j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(i2 - i1):
                moved[i1 + offset] = j1 + offset
    remapped: list[Mark] = []
    for mark in marks:
        covered = [i for i, (start, stop, _w) in enumerate(old_spans) if start < mark.end and stop > mark.start]
        if not covered or any(i not in moved for i in covered):
            continue
        first, last = moved[covered[0]], moved[covered[-1]]
        start, end = new_spans[first][0], new_spans[last][1]
        remapped.append(type(mark)(start, end, mark.score, mark.reason))
    return tuple(sorted(remapped, key=lambda m: m.start))


class Transcript:
    """Потокобезопасный список реплик, отсортированный по времени."""

    def __init__(self, started_at: datetime, title: str = "", names: Iterable[str] = ()) -> None:
        self.started_at = started_at if isinstance(started_at, datetime) else datetime.now()  # битое время начала — сейчас, а не падение при сохранении
        self.title = title
        # имена участников из настроек: известны до первого «меня зовут»; битое значение — пусто,
        # а одна строка — одно имя, а не кортеж букв
        given = (names,) if isinstance(names, str) else names
        try:
            self.names = tuple(name for name in given if isinstance(name, str))
        except TypeError:  # не итерируется вовсе — имён нет
            self.names = ()
        self._items: list[Utterance] = []
        self.aliases: dict[str, str] = {}  # ярлык голоса -> имя, которое дал пользователь или узнала память голосов
        self.centroids: dict[str, np.ndarray] = {}  # ярлык голоса -> усреднённый отпечаток (для памяти голосов)
        self.user_named: set[str] = set()  # ярлыки, которым имя дал пользователь (а не угадала память голосов)
        self.summary = ""  # итоги созвона (Markdown), если их составили
        self.chapters: tuple[Chapter, ...] = ()  # волна 3 (Q5): разделы длинного файла, ставит FileJob
        self._lock = threading.Lock()

    def add(self, utterance: Utterance) -> Utterance | None:
        """Добавляет реплику и возвращает сохранённый объект (после чистки текста/имени).

        Если говорящего уже назвали, новая реплика сразу приходит с его именем.
        Текст приводится к читаемому виду: запинки и паразиты убираются, числа и даты пишутся цифрами,
        имена и термины — в правильном написании. Возвращённый объект нужен потоку перевода (LT-1):
        привязывать перевод надо к тому, что лежит в списке, а не к исходному событию.
        """
        if not isinstance(utterance, Utterance):
            return None  # мусор вместо реплики молча пропускаем: звуковой поток из-за него не должен вставать
        with self._lock:
            name = self.aliases.get(utterance.voice_id) if utterance.voice_id else None
            if name and utterance.speaker != name:
                utterance = replace(utterance, speaker=name)
            text = textclean.tidy(utterance.text, [*self.aliases.values(), *self.names])
            if text != utterance.text:
                # метки переносим на неизменённые слова: изменённое слово подсветку теряет,
                # а соседние из-за него — нет
                utterance = replace(utterance, text=text, marks=_remap_marks(utterance.text, text, utterance.marks))
            self._items = sorted([*self._items, utterance], key=lambda u: u.start)
            return utterance

    def edit_utterance(self, old: Utterance, text: str) -> bool:
        """Меняет текст реплики вручную — в отличие от edit_note, подходит и для реплик людей."""
        if not isinstance(text, str):
            return False  # текст мусором в реплику не пишем: остался бы не-текст, и экспорт упал бы позже
        with self._lock:
            for index, item in enumerate(self._items):
                if item is old or item == old:
                    self._items[index] = replace(item, text=text, marks=(), translation="", translation_lang="")  # метки и перевод привязаны к старому тексту
                    return True
        return False

    def set_translation(self, utterance: Utterance, translation: str, lang: object = "") -> Utterance | None:
        """Привязывает живой перевод к уже добавленной реплике (поток перевода в сессии).

        Возвращает обновлённую реплику или None (реплики нет — её убрали как эхо или правкой).
        Реплика заморожена — меняем копию внутри списка под замком; поиск тот же, что у правок
        (тождество или равенство). Мусором перевод не пишем: осталась бы реплика с не-текстом.
        """
        if not isinstance(utterance, Utterance) or not isinstance(translation, str):
            return None
        with self._lock:
            for index, item in enumerate(self._items):
                if item is utterance or item == utterance:
                    # LT-2: язык перевода от движка; мусор — пусто (подпись тогда EN, как в LT-1)
                    updated = replace(item, translation=translation, translation_lang=lang if lang in ("en", "ru") else "")
                    self._items[index] = updated
                    return updated
        return None

    def edit_note(self, old: Utterance, text: str | None) -> bool:
        """Меняет текст отметки или убирает её (text=None). Работает только с отметками и заметками, не с репликами людей."""
        if text is not None and not isinstance(text, str):
            return False  # число/объект вместо текста отметки — отказ, а не мусор в ленте
        with self._lock:
            for index, item in enumerate(self._items):
                if item is old or item == old:
                    if item.source not in (SOURCE_MARK, SOURCE_NOTE):
                        return False
                    if text is None:
                        del self._items[index]
                    else:
                        self._items[index] = replace(item, text=text)
                    return True
        return False

    def relabel(self, source: str, labels: dict[float, str]) -> int:
        """Переподписывает прошлые реплики источника после пересчёта голосов (ключ — время начала реплики).

        Имя едет за человеком: если ярлык, которому дали имя, исчез (его реплики переехали к другому номеру),
        имя переходит туда, куда ушло больше всего его реплик, — если там своего имени ещё нет.
        Всё под одной блокировкой: параллельно добавленная реплика другого источника не потеряется."""
        if not isinstance(labels, dict) or not labels:
            return 0  # метки мусором — переподписывать нечем, а не AttributeError на .get
        with self._lock:
            moved: dict[str, dict[str, int]] = {}
            items, changed = [], 0
            for item in self._items:
                new = labels.get(item.start) if item.source == source else None
                if isinstance(new, str) and new != item.voice_id:  # не-строковая метка — не ярлык, пропускаем
                    old = item.voice_id or item.speaker
                    moved.setdefault(old, {}).setdefault(new, 0)
                    moved[old][new] += 1
                    item = replace(item, voice_id=new)  # noqa: PLW2901 — заменённая реплика идёт в новый список
                    changed += 1
                items.append(item)
            present = {u.voice_id for u in items if u.voice_id}
            for old, targets in moved.items():
                if old in present or old not in self.aliases:
                    continue
                target = max(targets, key=targets.__getitem__)
                if target not in self.aliases:
                    self.aliases[target] = self.aliases[old]
                    if old in self.user_named:
                        self.user_named.add(target)
                del self.aliases[old]
                self.user_named.discard(old)
            self._items = [
                replace(u, speaker=self.aliases.get(u.voice_id, u.voice_id)) if u.source == source and u.voice_id else u
                for u in items
            ]
        return changed

    def name_voices(self, names: dict[str, str]) -> list[str]:
        """Подписывает голоса, у которых имени ещё нет (имена из разговора). Пользовательские имена не трогает.
        Такие имена не считаются «данными пользователем»: в память голосов они не попадут. Возвращает новые имена."""
        with self._lock:
            fresh: dict[str, str] = {}
            if isinstance(names, dict):  # словарь мусором — подписей нет, а не AttributeError на .items()
                fresh = {
                    v: n
                    for v, n in names.items()
                    if isinstance(v, str) and isinstance(n, str) and v not in self.aliases and n.strip()
                }
            if not fresh:
                return []
            self.aliases.update(fresh)
            self._items = [replace(u, speaker=fresh[u.voice_id]) if u.voice_id in fresh else u for u in self._items]
        return list(fresh.values())

    def display_name(self, voice_id: str) -> str:
        """Как сейчас показывать говорящего: имя, если его дали, иначе сам ярлык."""
        if not isinstance(voice_id, str):
            return ""  # ярлык мусором (список/число) — подпись пустая, а не TypeError на хэше
        with self._lock:
            return self.aliases.get(voice_id, voice_id)

    def rename_voice(self, voice_id: str, name: str) -> int:
        """Переименовывает говорящего во всех его репликах. Возвращает, сколько реплик поменялось."""
        if not isinstance(voice_id, str) or not isinstance(name, str):
            return 0  # ярлык/имя мусором — переименовывать некого и нечем, а не AttributeError на .strip()
        name = name.strip()
        if not name:
            return 0
        changed = 0
        with self._lock:
            if not any((u.voice_id or u.speaker) == voice_id for u in self._items):
                return 0  # такого голоса уже нет (ярлыки переставило уточнение): чужое имя не заводим
            items = []
            for item in self._items:
                if (item.voice_id or item.speaker) == voice_id and item.speaker != name:
                    item = replace(item, speaker=name, voice_id=item.voice_id or voice_id)  # noqa: PLW2901
                    changed += 1
                items.append(item)
            self._items = items
            self.aliases[voice_id] = name
            self.user_named.add(voice_id)
        return changed

    def replace_all(self, items: list[Utterance]) -> None:
        if not isinstance(items, (list, tuple)):
            return  # список мусором — прежние реплики на месте, а не TypeError на сортировке
        clean = [u for u in items if isinstance(u, Utterance)]
        with self._lock:
            self._items = sorted(clean, key=lambda u: u.start)

    def snapshot(self) -> tuple[list[Utterance], dict[str, str], set[str]]:
        """Реплики, имена и «имена от пользователя» одним согласованным снимком."""
        with self._lock:
            return list(self._items), dict(self.aliases), set(self.user_named)

    def centroids_snapshot(self) -> dict[str, np.ndarray]:
        with self._lock:
            return dict(self.centroids)

    def apply_refined(
        self,
        items: list[Utterance],
        aliases: dict[str, str],
        centroids: dict[str, np.ndarray],
        user_named: set[str],
    ) -> None:
        """Применяет результат уточнения голосов целиком и сразу: реплики, имена и отпечатки меняются под одной блокировкой."""
        with self._lock:
            clean = [u for u in items if isinstance(u, Utterance)] if isinstance(items, (list, tuple)) else []
            self._items = sorted(clean, key=lambda u: u.start)
            self.aliases = dict(aliases) if isinstance(aliases, dict) else {}
            self.centroids = dict(centroids) if isinstance(centroids, dict) else {}
            self.user_named = set(user_named) if isinstance(user_named, (set, frozenset, list, tuple)) else set()

    def restore(self, state: tuple[list[Utterance], dict[str, str], set[str], dict[str, np.ndarray]]) -> None:
        """Возвращает транскрипт к снимку (если уточнение не удалось сохранить)."""
        try:
            items, aliases, user_named, centroids = state
        except (TypeError, ValueError):
            return  # снимок битый: откат не состоялся, но транскрипт не должен падать из-за него
        if items is None or aliases is None or user_named is None or centroids is None:
            return
        self.apply_refined(items, aliases, centroids, user_named)

    def full_state(self) -> tuple[list[Utterance], dict[str, str], set[str], dict[str, np.ndarray]]:
        with self._lock:
            return list(self._items), dict(self.aliases), set(self.user_named), dict(self.centroids)

    def remove(self, doomed: Iterable[Utterance]) -> None:
        try:
            doomed_ids = {id(u) for u in doomed}
        except TypeError:
            return  # список реплик мусором: убирать нечего, а не TypeError посреди транскрипта
        with self._lock:
            self._items = [u for u in self._items if id(u) not in doomed_ids]

    @property
    def utterances(self) -> list[Utterance]:
        with self._lock:
            return list(self._items)

    def default_filename(self) -> str:
        # M1 шаг 3: корень — [Название_]дата_время; папка созвона носит то же имя
        stamp = self.started_at.strftime("%Y-%m-%d_%H-%M")
        suffix = safe_filename(self.title)
        return f"{suffix}_{stamp}.md" if suffix else f"{stamp}.md"

    def to_markdown(self) -> str:
        heading = _one_line(self.title) or "Созвон"  # перевод строки в теме разорвал бы заголовок файла
        lines = [
            f"# {heading}",
            "",
            f"Дата: {self.started_at.strftime('%d.%m.%Y %H:%M')}",
            "",
        ]
        summary_text = self.summary.strip() if isinstance(self.summary, str) else ""
        if summary_text:  # итоги наверху: ради них файл чаще всего и открывают
            lines += ["## Итоги", "", summary_text, "", "## Разговор", ""]
        chapters = _chapter_starts(self.chapters)
        index = 0
        for u in self.utterances:
            while index < len(chapters) and u.start + 1e-6 >= chapters[index][0]:
                start, title = chapters[index]
                lines += [f"## [{format_offset(start)}] {title}", ""]
                index += 1
            lines.append(format_line(u, markdown=True))
            lines.append("")
        return "\n".join(lines)

    def to_plain_text(self) -> str:
        chapters = _chapter_starts(self.chapters)
        index = 0
        lines: list[str] = []
        for u in self.utterances:
            while index < len(chapters) and u.start + 1e-6 >= chapters[index][0]:
                start, title = chapters[index]
                lines.append(f"[{format_offset(start)}] {title}")
                index += 1
            lines.append(format_line(u, markdown=False))
        return "\n".join(lines)


def _chapter_starts(chapters: object) -> list[tuple[float, str]]:
    """Главы пригодными к рендеру парами (секунда, заголовок); мусор отбрасывается молча."""
    if not isinstance(chapters, (list, tuple)):
        return []
    out: list[tuple[float, str]] = []
    for chapter in chapters:
        start = _seconds_or(getattr(chapter, "start", None), -1.0)
        title = _one_line(getattr(chapter, "title", ""))
        if start >= 0 and title:
            out.append((start, title))
    return sorted(out)


def _one_line(text: str) -> str:
    """Текст одной строкой: перевод строки внутри фразы разорвал бы формат файла — вторая половина
    перестала бы считаться репликой (её не находит поиск и не читает правка)."""
    return " ".join(text.split()) if isinstance(text, str) else ""  # None вместо текста/говорящего — пусто, а не AttributeError


def format_line(u: Utterance, markdown: bool) -> str:
    """Одна строка транскрипта. Отметки и паузы пишутся иначе, чем реплики: у них нет говорящего."""
    stamp = f"[{format_offset(u.start)}]"
    text = _one_line(u.text)
    if u.source == SOURCE_MARK:
        return f"**{stamp} ★ {text}**" if markdown else f"{stamp} ★ {text}"
    if u.source == SOURCE_NOTE:
        return f"_{stamp} {text}_" if markdown else f"{stamp} {text}"
    speaker = _one_line(u.speaker) or "—"  # без говорящего строка не читалась поиском; имя с переводом строки разорвало бы строку файла на две
    line = f"**{stamp} {speaker}:** {text}" if markdown else f"{stamp} {speaker}: {text}"
    translated = _one_line(u.translation)  # живой перевод второй строкой; у служебных строк выше его нет
    if translated:
        tag = "RU" if u.translation_lang == "ru" else "EN"  # LT-2: язык перевода реплики (LT-1 — всегда EN)
        line += f"\n> {tag}: {translated}" if markdown else f"\n{tag}: {translated}"
    return line


_WRITE_LOCKS: dict[Path, threading.Lock] = {}
_WRITE_GUARD = threading.Lock()


def write_atomic(path: Path, text: str) -> None:
    """Пишет файл через временный, чтобы читатель (Claude Code) не увидел половину.

    Временный файл у каждой записи свой, и данные сбрасываются на диск до переименования: после внезапного
    выключения компьютера на месте файла не окажется пустышки. Одновременные записи одного файла идут по очереди."""
    path = Path(path)  # путь строкой — нормальный путь; мусором — TypeError ещё здесь
    if not isinstance(text, str):
        raise TypeError("Текст для записи в файл должен быть строкой")  # поверх файла пустоту не пишем
    text = text.encode("utf-8", "replace").decode("utf-8")  # lone surrogate из JSON провайдера («\ud800») ронял запись целиком
    path.parent.mkdir(parents=True, exist_ok=True)
    with _WRITE_GUARD:
        lock = _WRITE_LOCKS.setdefault(path.resolve(), threading.Lock())
    with lock:
        handle, name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:  # одинаковые переводы строк везде
                out.write(text)
                out.flush()
                os.fsync(out.fileno())
            for attempt in range(20):
                try:
                    os.replace(name, path)
                    break
                except PermissionError:  # Windows: файл открыт на чтение у антивируса или редактора
                    if attempt == 19:
                        raise
                    time.sleep(0.1)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise


def unique_path(path: Path) -> Path:
    """Если файл уже есть (вторая запись с той же темой в ту же минуту), добавляем _2, _3…"""
    path = Path(path)  # путь строкой принимаем, а не ищем .exists на строке
    if not path.exists():
        return path
    for number in range(2, 1000):
        candidate = path.with_name(f"{path.stem}_{number}{path.suffix}")
        if not candidate.exists():
            return candidate
    return path


_STEM_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})_(\d{2})-(\d{2})")
SATELLITE_SUFFIXES = (".mp4", ".video.json", ".docx", ".txt", ".srt")  # файлы того же корня, что едут за транскриптом


def _is_our_stem(stem: object) -> bool:
    """Похоже ли имя на корень записи Говорилки — в старой (дата первой) или новой (название первым) раскладке.

    Дата обязана быть правдоподобной, а в новой раскладке — либо в самом конце корня, либо перед
    суффиксом _2/_3 второй записи в ту же минуту. Чужие файлы с похожей датой в середине не трогаем.
    """
    if not isinstance(stem, str):
        return False
    match = _STEM_DATE_RE.search(stem)
    if match is None:
        return False
    _year, month, day, hour, minute = (int(group) for group in match.groups())
    if not (1 <= month <= 12 and 1 <= day <= 31 and hour <= 23 and minute <= 59):
        return False
    tail = stem[match.end():]
    if match.start() == 0:
        return tail == "" or tail.startswith("_")
    return tail == "" or re.fullmatch(r"_\d+", tail) is not None


def _move_into_folder(root: Path, folder: Path, stem: str) -> bool:
    """Перемещает транскрипт и его спутники с тем же корнем в папку; лежащее в папке не перезаписывает."""
    moved = False
    for name in [f"{stem}.md", *(f"{stem}{suffix}" for suffix in SATELLITE_SUFFIXES)]:
        source, target = root / name, folder / name
        if not source.is_file() or target.exists():
            continue
        try:
            source.replace(target)  # переименование в пределах папки: атомарно, прерывание безопасно
            moved = True
        except OSError:
            log.exception("Не переложил %s в папку созвона", name)
    return moved


def organize_transcripts(directory: object) -> int:
    """Автоконвертация старой плоской раскладки в папки созвонов (M1 шаг 3, AC-7.3–7.5).

    Своими считаются только файлы по шаблону наших имён; чужие не трогаются. Повторный запуск —
    no-op, прерванный (md уже в папке, спутник снаружи) — дозагружается. Возвращает, сколько
    созвонов было переложено/дозагружено. Корень мусором — честный 0, а не падение запуска.
    """
    try:
        root = Path(directory)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    if not root.is_dir():
        return 0
    stems: set[str] = set()
    try:
        entries = list(root.iterdir())
    except OSError:
        log.exception("Не прочитал папку записей для раскладки по папкам")
        return 0
    for entry in entries:
        if entry.is_dir():
            if _is_our_stem(entry.name) and (entry / f"{entry.name}.md").is_file():
                stems.add(entry.name)  # папка созвона: вдруг спутник ещё плоский (прерванная конвертация)
        elif entry.is_file() and entry.suffix == ".md" and _is_our_stem(entry.stem):
            stems.add(entry.stem)
    moved = 0
    for stem in sorted(stems):
        folder = root / stem
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.exception("Не создал папку созвона %s", folder)
            continue
        if _move_into_folder(root, folder, stem):
            moved += 1
    return moved


def prune_old_videos(directory: object, keep_days: object, today: date | None = None) -> int:
    """Автоудаление видео старше срока хранения (M1 шаг 7, FR-8): mp4 и его .video.json; транскрипт остаётся.

    Срок — 0 (никогда), 30, 90 или 365 дней; мусором — 365. Трогаем только свои mp4 (плоские у корня
    и в папках созвонов с тем же именем); чужие и битые имена пропускаем, сбой одного файла не роняет
    остальные. Возвращает, сколько видео удалено.
    """
    if isinstance(keep_days, bool):
        days = 365
    else:
        try:
            days = int(keep_days)  # type: ignore[call-overload]
        except (TypeError, ValueError, OverflowError):
            days = 365
    if days == 0:
        return 0
    if days not in (30, 90, 365):
        days = 365
    try:
        root = Path(directory)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0
    if not root.is_dir():
        return 0
    today = today if isinstance(today, date) else date.today()
    removed = 0
    try:
        videos = sorted(root.rglob("*.mp4"))
    except OSError:
        log.exception("Не прочитал папку записей для очистки видео")
        return 0
    for video in videos:
        if video.name.endswith(".part.mp4"):
            continue  # недописанный файл — забота crash-recovery (M1 шаг 9), не очистки
        parent = video.parent
        if parent != root and not (parent.name == video.stem and parent.parent == root):
            continue  # не плоский и не в своей папке созвона — чужое дерево
        if not _is_our_stem(video.stem):
            continue
        match = _STEM_DATE_RE.search(video.stem)
        if match is None:
            continue
        try:
            recorded = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        except ValueError:
            continue  # дата в имени битая (например, 30 февраля) — не наш такой
        if (today - recorded).days <= days:
            continue
        try:
            video.unlink()
        except OSError:
            log.exception("Не удалил устаревшее видео %s", video)
            continue
        removed += 1
        with contextlib.suppress(OSError):  # sidecar — спутник видео: нет и ладно
            video.with_name(video.stem + ".video.json").unlink(missing_ok=True)
    return removed


def _disk_error_text(exc: OSError) -> str:
    """По-русски, почему не записалось: английский strerror ОС виден только в журнале."""
    if exc.errno == errno.ENOSPC:
        return "нет места на диске"
    if exc.errno in (errno.EACCES, errno.EPERM):
        return "нет прав на папку с транскриптами"
    return "не получилось записать файл транскрипта"


class AutoSaver:
    """Переписывает файл транскрипта после каждой новой реплики.

    on_state вызывается только при смене состояния: текст ошибки, когда сохранение
    перестало получаться (диск полон, файл занят), и None, когда снова получилось.
    """

    def __init__(
        self,
        transcript: Transcript,
        directory: Path,
        on_state: Callable[[str | None], None] = lambda _: None,
    ) -> None:
        if not isinstance(transcript, Transcript):
            raise TypeError("Автосохранение требует Transcript, а не другой объект")
        self.transcript = transcript
        # M1 шаг 3: у каждого созвона своя папка с именем файла; вторая запись в ту же минуту — соседняя _2
        base_directory = Path(directory)
        stem = Path(transcript.default_filename()).stem
        candidate = stem
        for number in range(2, 1000):
            if not (base_directory / candidate).exists():
                break
            candidate = f"{stem}_{number}"
        self.path = base_directory / candidate / f"{candidate}.md"
        self._on_state = on_state if callable(on_state) else lambda _: None  # обработчик мусором — тихий, а не TypeError при первой ошибке записи
        self._failed = False
        self._lock = threading.Lock()  # сохраняют и поток распознавания, и окно

    def save(self) -> Path | None:
        try:
            with self._lock:
                write_atomic(self.path, self.transcript.to_markdown())
        except OSError as exc:
            log.error("Автосохранение в %s не удалось: %s", self.path, exc)
            if not self._failed:
                self._failed = True
                self._on_state(_disk_error_text(exc))  # английский strerror человек не поймёт: только в журнал
            return None
        if self._failed:
            self._failed = False
            self._on_state(None)
        return self.path
