"""Этап 4: локальный RAG — SQLite-индекс созвонов (BM25 + русская нормализация), инкремент, ответ со ссылками."""
from __future__ import annotations

import time

import pytest

from govorilka import rag_index


def write_call(folder, name, title, when, lines):
    path = folder / name
    path.parent.mkdir(parents=True, exist_ok=True)
    body = [f"# {title}", "", f"Дата: {when}", ""]
    body += lines
    path.write_text("\n".join(body) + "\n", encoding="utf-8")
    return path


@pytest.fixture
def archive(tmp_path):
    write_call(tmp_path, "2026-01-12_10-00.md", "Планёрка по бюджету", "12.01.2026 10:00", [
        "**[0:05] Анна:** Обсудим бюджет на следующий квартал",
        "**[1:20] Я:** Решили сократить расход на рекламу",
        "**[2:00] ★ Важный момент**",
    ])
    write_call(tmp_path, "sub/2026-01-13_11-00.md", "Созвон с клиентом", "13.01.2026 11:00", [
        "**[0:10] Борис:** Клиент просит скидку на лицензии",
        "**[3:40] Анна:** Предложили рассрочку платежа на два месяца",
    ])
    return tmp_path


@pytest.fixture
def index(tmp_path):
    return rag_index.RagIndex(tmp_path / "rag.sqlite3")


def test_sync_and_search(archive, index):
    stats = index.sync(archive)
    assert stats["files"] == 2
    assert stats["chunks"] >= 4  # реплики — чанки; отметка ★ тоже строка файла
    hits = index.search("бюджет", limit=5)
    assert hits, "бюджет находится"
    top = hits[0]
    assert "бюджет" in top.text.lower()
    assert top.title == "Планёрка по бюджету"
    assert top.when == "12.01.2026 10:00"
    assert top.stamp == "0:05" and top.speaker == "Анна"
    assert top.path.name == "2026-01-12_10-00.md"


def test_search_other_file_and_stem(archive, index):
    index.sync(archive)
    hits = index.search("скидку клиенту", limit=5)
    assert hits and "скидку" in hits[0].text
    assert hits[0].speaker == "Борис"
    # словоформа: «лицензий» находит «лицензии»
    hits2 = index.search("лицензий", limit=5)
    assert hits2 and "лицензии" in hits2[0].text


def test_incremental_update_and_delete(archive, index):
    index.sync(archive)
    before = index.stats()
    # файл не менялся — повторная синхронизация ничего не перестраивает
    again = index.sync(archive)
    assert again["reindexed"] == 0
    # изменили файл: новый текст находится, старый уходит
    target = archive / "2026-01-12_10-00.md"
    time.sleep(0.02)
    write_call(archive, "2026-01-12_10-00.md", "Планёрка по бюджету", "12.01.2026 10:00", [
        "**[0:05] Анна:** Теперь обсуждаем только логистику складов",
    ])
    stats = index.sync(archive)
    assert stats["reindexed"] == 1
    assert not index.search("бюджет")
    assert index.search("логистику")
    # удалили второй файл — он исчезает из индекса
    (archive / "sub/2026-01-13_11-00.md").unlink()
    index.sync(archive)
    assert not index.search("скидку")
    assert index.stats()["files"] == before["files"] - 1


def test_ask_with_citations(archive, index):
    index.sync(archive)
    seen: dict = {}

    def chat(system, user, max_tokens=None):
        seen["system"], seen["user"] = system, user
        return "Решили сократить расход на рекламу [1]."

    answer = index.ask("что решили про бюджет?", chat)
    assert answer.sources, "источники рядом с ответом"
    assert "[1]" in seen["user"]  # модель видит нумерованные выдержки
    assert "рекламу" in answer.answer
    assert answer.sources[0].path.name == "2026-01-12_10-00.md"


def test_ask_no_results_and_no_chat(archive, index):
    index.sync(archive)
    called = []
    answer = index.ask("про полярных медведей в антарктиде", lambda *a, **k: called.append(a) or "текст")
    assert answer.sources == ()
    assert called == []  # модель не зовём, если искать нечего
    assert "не нашлось" in answer.answer.lower()
    # без модели — сами фрагменты честно показываем
    no_chat = index.ask("бюджет", None)
    assert no_chat.sources and "недоступна" in no_chat.answer.lower()


def test_garbage_inputs(tmp_path, index):
    assert index.search("бюджет") == []  # индекса ещё нет — пусто, не падение
    assert index.sync(tmp_path / "нет-такой-папки")["files"] == 0
    assert index.search(None) == []
    assert index.search("") == []
    empty = index.ask("", lambda *a, **k: "x")
    assert empty.sources == ()


def test_embedder_path_and_failure_tolerance(archive, tmp_path):
    calls: list[list[str]] = []

    def embedder(texts):
        calls.append(list(texts))
        return [[float("бюджет" in t.lower()), float("реклам" in t.lower())] for t in texts]

    idx = rag_index.RagIndex(tmp_path / "emb.sqlite3", embedder=embedder)
    idx.sync(archive)
    assert calls, "эмбеддер зовётся при индексации"
    hits = idx.search("реклама", limit=5)
    assert hits and "реклам" in hits[0].text.lower()

    def broken(texts):
        raise RuntimeError("модели нет")

    idx2 = rag_index.RagIndex(tmp_path / "broken.sqlite3", embedder=broken)
    idx2.sync(archive)  # индексация не падает: BM25 строится без векторов
    assert idx2.search("бюджет")  # поиск работает чистым BM25


def test_controller_memory_ask_uses_rag_with_fallback(archive, tmp_path, monkeypatch):
    from contextlib import contextmanager

    from govorilka.controller import Controller
    from govorilka.config import Settings

    class Listener:
        def __getattr__(self, name):
            return lambda *a, **k: None

    class FakeHotkeys:
        def set_chord(self, chord):
            pass

        def start(self):
            pass

        def stop(self):
            pass

    ctl = Controller(Listener(), Settings(transcripts_dir=str(archive)), hotkeys=FakeHotkeys())
    ctl._rag = rag_index.RagIndex(tmp_path / "ctl.sqlite3")

    @contextmanager
    def fake_chat(on_status, cancelled=lambda: False):  # noqa: ANN202
        yield lambda system, user, max_tokens=None: "Коротко: рекламу сократили [1]."

    monkeypatch.setattr(ctl, "_llm_chat", fake_chat)
    result = ctl.memory_ask("бюджет", lambda _t: None)
    assert result.sources and "рекламу" in result.answer

    # индекс сломался — контроллер честно уходит на прежний ranked-поиск
    def boom(folder):
        raise OSError("диск недоступен")

    ctl._rag.sync = boom  # type: ignore[method-assign]
    fallback = ctl.memory_ask("бюджет", lambda _t: None)
    assert fallback.sources  # ranked нашёл те же реплики своим путём


def test_db_in_data_dir_location():
    path = rag_index.default_db_path()
    assert path.name == "rag_index.sqlite3"
    assert "Govorilka" in str(path) or "govorilka" in str(path).lower()
