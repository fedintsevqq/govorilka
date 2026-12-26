"""Локальный RAG по всем созвонам (этап 4): индекс архива в SQLite, поиск, ответ со ссылками.

Архив расшифровок (папка «Загрузки/Govorilka» и подпапки) режется на чанки-реплики с метаданными
(дата, тема, спикеры, путь, таймкод) и индексируется в локальной SQLite-базе рядом с настройками:
FTS5 с BM25 по морфологически нормализованным словам (основы русского — govorilka/search.stem),
поэтому «лицензий» находит «лицензии». Если лёгкая модель эмбеддингов доступна (embedder задан),
BM25-кандидаты переранжируются косинусным сходством; без неё работает чистый BM25.

Обновление инкрементальное: сверка по mtime+размеру файла — переиндексируются только изменённые
и новые, удалённые вычищаются. Поиск по сотням созвонов — миллисекунды (FTS5), вопрос — топ-5
фрагментов; ask() собирает из них ответ локальной модели со ссылками [1], [2] на источники.
Всё локально: ни аудио, ни текст наружу не уходят.
"""

from __future__ import annotations

import array
import logging
import math
import re
import sqlite3
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from govorilka import search
from govorilka.config import DATA_DIR
from govorilka.summary import clean_answer

log = logging.getLogger(__name__)

Embedder = Callable[[list[str]], Sequence[Sequence[float]]]  # тексты -> векторы; None — без эмбеддингов

SYSTEM = (
    "Ты — помощник по памяти прошлых созвонов. Отвечай по-русски кратко и только по выдержкам "
    "из прошлых разговоров ниже: ничего не добавляй от себя и не выдумывай. Ссылайся на источники "
    "номерами в квадратных скобках: [1], [2] — номер выдержки, как они пронумерованы ниже. "
    "Если ответа в выдержках нет, честно скажи, что не нашёл."
)
NOT_FOUND = "В сохранённых разговорах ничего не нашлось. Попробуйте спросить короче — только тему, без подробностей."
NO_CHAT = "Модель сейчас недоступна, но ниже — места из прошлых разговоров, где это обсуждалось: их можно открыть и прочитать."
EMPTY_MODEL = "Модель не смогла ответить по этим выдержкам, но сами места разговора — ниже."

# служебные слова вопроса (зеркало govorilka/search.py: тему несут остальные слова)
_STOPWORDS = frozenset({
    "что", "мы", "в", "во", "про", "о", "об", "на", "и", "это", "как", "когда", "где", "кто",
    "чем", "чему", "нас", "нам", "меня", "ты", "он", "она", "они", "был", "была", "было", "были",
    "есть", "быть", "скажи", "напомни", "посмотри", "вспомни", "расскажи", "ответь",
})

_HEADING = search._HEADING  # noqa: SLF001 — те же шапка файла, что и у обычного поиска
_DATE = search._DATE  # noqa: SLF001
_TRANSLATION_PREFIXES = search._TRANSLATION_PREFIXES  # noqa: SLF001
_UTTERANCE_MD = re.compile(r"^\*\*\[([^\]]+)\]\s*([^:*]+):\*\*\s*(.+)$")
_UTTERANCE_PLAIN = re.compile(r"^\[([^\]]+)\]\s*([^:]+):\s+(.+)$")
_STAMP = re.compile(r"^\**\s*\[([^\]]+)\]")


def default_db_path() -> Path:
    """База индекса рядом с настройками (%LOCALAPPDATA%/Govorilka, ~/Library/Application Support/Govorilka)."""
    return DATA_DIR / "rag_index.sqlite3"


@dataclass(frozen=True)
class ChunkHit:
    """Фрагмент архива с метаданными: путь к файлу созвона открывается прямо из UI."""

    path: Path
    title: str
    when: str  # «12.01.2026 10:00» из шапки файла
    stamp: str  # «12:34» — время в записи; пусто у служебных строк
    speaker: str
    text: str
    line: int  # номер строки в файле (с единицы)
    score: float = 0.0  # релевантность запросу (выше — ближе)


@dataclass(frozen=True)
class RagAnswer:
    """Ответ RAG: текст модели (со ссылками [1], [2]) и фрагменты-источники рядом."""

    answer: str
    sources: tuple[ChunkHit, ...] = ()


def _stem_variants(word: str) -> set[str]:
    """Основа слова и её короткие обрезки: search.stem не всегда сводит падежи точно
    («лицензий» → «лиценз», «лицензии» → «лицензи»), а обрезки на 1–2 буквы с обеих
    сторон (индекс и запрос) дают встречу там, где _forms_match в обычном поиске
    сравнивал бы префиксы. Точность поверх этого держит BM25-ранжирование.
    """
    stemmed = search.stem(word)
    if not stemmed:
        return set()
    variants = {stemmed}
    if len(stemmed) >= 5:
        variants.add(stemmed[:-1])
    if len(stemmed) >= 6:
        variants.add(stemmed[:-2])
    return {variant for variant in variants if len(variant) >= 3}


def _term_text(text: str, *extra: str) -> str:
    """Нормализованные основы слов для индекса: текст чанка плюс тема и спикер — одним пулом."""
    pool: set[str] = set()
    for part in (text, *extra):
        for word in search.words(part):
            pool |= _stem_variants(word)
    return " ".join(sorted(pool))


def _parse_file(path: Path) -> list[tuple[int, str, str, str]]:
    """Файл расшифровки — в чанки (строка, таймкод, спикер, текст); (title, when) — в _file_meta."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    chunks: list[tuple[int, str, str, str]] = []
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#") or _DATE.match(line):
            continue
        if line.lstrip().startswith(_TRANSLATION_PREFIXES):
            continue  # перевод уже учтён в реплике строкой выше (или не нужен для поиска)
        match = _UTTERANCE_MD.match(line) or _UTTERANCE_PLAIN.match(line)
        if match:
            stamp, speaker, body = match.group(1).strip(), match.group(2).strip(), match.group(3).strip()
            chunks.append((number, stamp, speaker, body))
            continue
        stamp_match = _STAMP.match(line)
        body = line.strip("*_ ").strip()
        if body:
            chunks.append((number, stamp_match.group(1).strip() if stamp_match else "", "", body))
    return chunks


def _file_meta(path: Path) -> tuple[str, str]:
    """Тема и дата из шапки файла — тем же разбором, что у обычного поиска."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return "Созвон", ""
    heading = _HEADING.search(text)
    date = _DATE.search(text)
    return (heading.group(1).strip() if heading else "") or "Созвон", (date.group(1).strip() if date else "")


def _candidate_files(root: Path) -> list[Path]:
    """Файлы расшифровок в обеих раскладках (плоская и папки созвонов) — как у search._candidate_files."""
    try:
        candidates = [path for path in (*root.glob("*.md"), *root.glob("*/*.md")) if path.is_file()]
    except OSError:
        return []
    return sorted(candidates, key=str)


def _cosine(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    dot = sum(a * b for a, b in zip(left, right, strict=False))
    norm_left = math.sqrt(sum(a * a for a in left))
    norm_right = math.sqrt(sum(b * b for b in right))
    if not norm_left or not norm_right:
        return 0.0
    return dot / (norm_left * norm_right)


class RagIndex:
    """SQLite-индекс архива: FTS5/BM25 (+ опционально эмбеддинги), инкремент по mtime."""

    def __init__(self, db_path: Path | str, embedder: Embedder | None = None) -> None:
        self._db_path = Path(db_path) if isinstance(db_path, (str, Path)) else default_db_path()
        self._embedder = embedder if callable(embedder) else None
        self._lock = threading.Lock()
        self._fts = True  # FTS5 может отсутствовать в редкой сборке sqlite — тогда поиск по таблице
        try:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
            self._connect().close()
        except (OSError, sqlite3.Error) as exc:
            log.warning("Индекс созвонов недоступен (%s): поиск будет пустым", exc)
            self._fts = False

    # ---------- база ----------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, mtime REAL, size INTEGER,"
            " title TEXT, \"when\" TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS chunks (id INTEGER PRIMARY KEY, path TEXT, line INTEGER,"
            " stamp TEXT, speaker TEXT, text TEXT, terms TEXT)"
        )
        conn.execute("CREATE TABLE IF NOT EXISTS vectors (chunk_id INTEGER PRIMARY KEY, vec BLOB)")
        if self._fts:
            try:
                conn.execute("CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(terms)")
            except sqlite3.Error:
                self._fts = False
        conn.commit()
        return conn

    # ---------- индексация ----------

    def sync(self, folder: Path | str) -> dict[str, int]:
        """Синхронизировать индекс с папкой архива: новые и изменённые — переиндексировать, удалённые — убрать."""
        try:
            root = Path(folder) if folder else None
        except (TypeError, ValueError):
            root = None
        stats = {"files": 0, "reindexed": 0, "removed": 0, "chunks": 0}
        if root is None or not root.is_dir():
            return stats
        current: dict[str, tuple[float, int]] = {}
        for path in _candidate_files(root):
            try:
                stat = path.stat()
            except OSError:
                continue
            current[str(path)] = (stat.st_mtime, stat.st_size)
        with self._lock, self._connect() as conn:
            known = {row["path"]: (row["mtime"], row["size"])
                     for row in conn.execute("SELECT path, mtime, size FROM files")}
            for gone in known.keys() - current.keys():
                self._delete_file(conn, gone)
                stats["removed"] += 1
            for path_text, (mtime, size) in sorted(current.items()):
                if known.get(path_text) == (mtime, size):
                    continue
                self._delete_file(conn, path_text)
                self._index_file(conn, Path(path_text), mtime, size)
                stats["reindexed"] += 1
            stats["files"] = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            stats["chunks"] = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return stats

    def _delete_file(self, conn: sqlite3.Connection, path_text: str) -> None:
        ids = [row[0] for row in conn.execute("SELECT id FROM chunks WHERE path = ?", (path_text,))]
        conn.execute("DELETE FROM files WHERE path = ?", (path_text,))
        conn.execute("DELETE FROM chunks WHERE path = ?", (path_text,))
        if ids:
            placeholders = ",".join("?" * len(ids))
            conn.execute(f"DELETE FROM vectors WHERE chunk_id IN ({placeholders})", ids)  # noqa: S608
            if self._fts:
                conn.execute(f"DELETE FROM chunks_fts WHERE rowid IN ({placeholders})", ids)  # noqa: S608
        conn.commit()

    def _index_file(self, conn: sqlite3.Connection, path: Path, mtime: float, size: int) -> None:
        title, when = _file_meta(path)
        conn.execute(
            "INSERT INTO files (path, mtime, size, title, \"when\") VALUES (?, ?, ?, ?, ?)",
            (str(path), mtime, size, title, when),
        )
        chunks = _parse_file(path)
        vectors: list[Sequence[float]] = []
        if self._embedder is not None and chunks:
            try:
                vectors = list(self._embedder([text for _n, _s, _sp, text in chunks]))
            except Exception:  # noqa: BLE001 — эмбеддер недоступен: BM25-индекс всё равно построен
                log.warning("Модель эмбеддингов не сработала при индексации %s", path.name)
                vectors = []
        for position, (line, stamp, speaker, text) in enumerate(chunks, 1):
            # тема файла в термы не кладём: она у всех чанков одна и размывает поиск по тексту;
            # имя спикера — наоборот, полезно («что говорила Анна про бюджет»)
            terms = _term_text(text, speaker)
            cursor = conn.execute(
                "INSERT INTO chunks (path, line, stamp, speaker, text, terms) VALUES (?, ?, ?, ?, ?, ?)",
                (str(path), line, stamp, speaker, text, terms),
            )
            chunk_id = cursor.lastrowid
            if self._fts:
                conn.execute("INSERT INTO chunks_fts (rowid, terms) VALUES (?, ?)", (chunk_id, terms))
            if self._embedder is not None and position - 1 < len(vectors):
                blob = array.array("f", vectors[position - 1]).tobytes()
                conn.execute("INSERT INTO vectors (chunk_id, vec) VALUES (?, ?)", (chunk_id, blob))
        conn.commit()

    def stats(self) -> dict[str, int]:
        """Сколько файлов и чанков сейчас в индексе (для интерфейса и тестов)."""
        with self._lock, self._connect() as conn:
            files = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            chunks = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        return {"files": int(files), "chunks": int(chunks)}

    # ---------- поиск ----------

    def search(self, question: object, limit: int = 5) -> list[ChunkHit]:
        """Топ-фрагменты по вопросу естественным языком: BM25 (+эмбеддинги, если есть), выше — ближе."""
        if not isinstance(question, str) or not question.strip():
            return []
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            limit = 5
        if limit <= 0:
            return []
        wanted_set: set[str] = set()
        for word in search.words(question):
            if word not in _STOPWORDS:
                wanted_set |= _stem_variants(word)
        wanted = sorted(wanted_set)[:48]  # варианты основ — на стороне запроса те же, что в индексе
        if not wanted:
            return []
        # с эмбеддером берём широкий BM25-пул и переранжируем косинусом; без — сразу топ
        pool = limit * 6 if self._embedder is not None else limit
        with self._lock, self._connect() as conn:
            hits = self._search_fts(conn, wanted, pool) if self._fts else self._search_plain(conn, wanted, pool)
            if self._embedder is not None and hits:
                hits = self._rerank_embeddings(conn, question, hits, limit)
        return hits

    def _search_fts(self, conn: sqlite3.Connection, wanted: list[str], limit: int) -> list[ChunkHit]:
        match = " OR ".join(f'"{word}"' for word in wanted)
        try:
            rows = conn.execute(
                "SELECT c.path, c.line, c.stamp, c.speaker, c.text, f.title, f.\"when\","
                " bm25(chunks_fts) AS rank FROM chunks_fts"
                " JOIN chunks c ON c.id = chunks_fts.rowid"
                " JOIN files f ON f.path = c.path"
                " WHERE chunks_fts MATCH ? ORDER BY rank LIMIT ?",
                (match, limit),
            ).fetchall()
        except sqlite3.Error:
            return self._search_plain(conn, wanted, limit)
        # bm25(): меньше (отрицательнее) — лучше; score инвертируем для «выше — ближе»
        return [self._hit(row, -float(row["rank"])) for row in rows]

    def _search_plain(self, conn: sqlite3.Connection, wanted: list[str], limit: int) -> list[ChunkHit]:
        """Запасной путь без FTS5: TF по нормализованным словам (медленнее, но работает везде)."""
        rows = conn.execute(
            "SELECT c.path, c.line, c.stamp, c.speaker, c.text, c.terms, f.title, f.\"when\""
            " FROM chunks c JOIN files f ON f.path = c.path"
        ).fetchall()
        if not rows:
            return []
        wanted_set = set(wanted)
        df: dict[str, int] = {}
        tokenized: list[list[str]] = []
        for row in rows:
            tokens = row["terms"].split()
            tokenized.append(tokens)
            for word in set(tokens):
                df[word] = df.get(word, 0) + 1
        total = len(rows)
        scored: list[tuple[float, int]] = []
        for position, tokens in enumerate(tokenized):
            score = 0.0
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            for word in wanted_set & counts.keys():
                idf = math.log(1 + total / (1 + df.get(word, 0)))
                score += (1 + math.log(counts[word])) * idf
            if score > 0:
                scored.append((score, position))
        scored.sort(reverse=True)
        return [self._hit(rows[position], score) for score, position in scored[:limit]]

    def _hit(self, row: sqlite3.Row, score: float) -> ChunkHit:
        return ChunkHit(
            path=Path(row["path"]), title=row["title"] or "Созвон", when=row["when"] or "",
            stamp=row["stamp"] or "", speaker=row["speaker"] or "", text=row["text"] or "",
            line=int(row["line"] or 0), score=float(score),
        )

    def _rerank_embeddings(self, conn: sqlite3.Connection, question: str,
                           hits: list[ChunkHit], limit: int) -> list[ChunkHit]:
        """Переранжировать BM25-кандидатов косинусом к эмбеддингу вопроса (если векторы есть)."""
        try:
            query_vector = list(self._embedder([question]))[0]  # type: ignore[index]
        except Exception:  # noqa: BLE001 — эмбеддер отказал: остаёмся на BM25-порядке
            return hits
        by_path_line = {(str(hit.path), hit.line): hit for hit in hits}
        rows = []
        for path, line in by_path_line:  # кандидатов мало (пул BM25): по одному параметризованному запросу
            rows += conn.execute(
                "SELECT c.path, c.line, v.vec FROM vectors v JOIN chunks c ON c.id = v.chunk_id"
                " WHERE c.path = ? AND c.line = ?",
                (path, line),
            ).fetchall()
        scored: list[tuple[float, ChunkHit]] = []
        for row in rows:
            hit = by_path_line.get((row["path"], row["line"]))
            if hit is None:
                continue
            vec = array.array("f")
            vec.frombytes(row["vec"])
            scored.append((_cosine(query_vector, vec), hit))
        if not scored:
            return hits
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [hit for _score, hit in scored[:limit]]

    # ---------- ответ ----------

    def ask(self, question: object, chat: Callable[..., str] | None, limit: int = 5) -> RagAnswer:
        """Вопрос по архиву: топ-фрагменты ищет индекс, отвечает модель со ссылками [1], [2]."""
        if not isinstance(question, str) or not question.strip():
            return RagAnswer("Задайте вопрос — например: «что мы решили про бюджет в марте?»")
        sources = tuple(self.search(question, limit))
        if not sources:
            return RagAnswer(NOT_FOUND)
        if not callable(chat):
            return RagAnswer(NO_CHAT, sources)
        context = "\n".join(_excerpt(number, hit) for number, hit in enumerate(sources, 1))
        prompt = (
            f"Вопрос: {question.strip()}\n\n"
            f"Выдержки из прошлых разговоров (пронумерованы от 1):\n\n{context}\n\n"
            "Ответь на вопрос только по этим выдержкам и укажи источники номерами в скобках: [1], [2]."
        )
        answer = clean_answer(chat(SYSTEM, prompt))
        return RagAnswer(answer or EMPTY_MODEL, sources)


def _excerpt(number: int, hit: ChunkHit) -> str:
    """Одна выдержка для промпта: номер-ссылка, дата/тема/минута, говорящий и текст."""
    where = " · ".join(part for part in (hit.when, hit.title, hit.stamp) if part)
    who = f"{hit.speaker}: " if hit.speaker else ""
    return f"[{number}] ({where}) {who}{hit.text}"
