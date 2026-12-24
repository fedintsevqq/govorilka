"""Память созвонов (волна 4, Q4): вопрос по архиву — ответ модели со ссылками на реплики."""

from pathlib import Path

from govorilka import memory


def _archive(tmp_path: Path) -> None:
    (tmp_path / "2026-03-10_10-00.md").write_text(
        "# Созвон\nДата: 10.03.2026 10:00\n"
        "**[0:05] Аня:** обсудили отпуск\n"
        "**[1:00] Борис:** бюджет на март утвердили в объёме сто тысяч\n",
        encoding="utf-8",
    )


def test_ask_answers_from_excerpts_and_keeps_sources(tmp_path: Path):
    _archive(tmp_path)
    seen: dict[str, str] = {}

    def chat(system: str, user: str, max_tokens: int = 0) -> str:
        seen["system"], seen["user"] = system, user
        return "<think>рассуждаю</think>Бюджет на март утвердили в объёме сто тысяч [10.03.2026 10:00 · 1:00]."

    result = memory.ask("что мы решили про бюджет в марте?", tmp_path, chat)
    assert result.answer.startswith("Бюджет на март утвердили")  # рассуждения модели убраны
    assert [m.speaker for m in result.sources] == ["Борис"]
    assert "бюджет на март утвердили" in seen["user"]  # выдержки ушли модели
    assert "что мы решили про бюджет в марте?" in seen["user"]
    assert "[дата" in seen["user"] or "источник" in seen["user"].lower()


def test_ask_without_sources_does_not_call_the_model(tmp_path: Path):
    _archive(tmp_path)
    calls: list[str] = []
    result = memory.ask("про квантовый телепорт и марсиан", tmp_path, lambda s, u, max_tokens=0: calls.append(u) or "ответ")
    assert calls == []
    assert result.sources == ()
    assert "не нашлось" in result.answer.lower()


def test_ask_survives_garbage(tmp_path: Path):
    _archive(tmp_path)
    assert memory.ask(None, tmp_path, lambda s, u: "x").sources == ()
    assert "вопрос" in memory.ask("  ", tmp_path, lambda s, u: "x").answer.lower()
    result = memory.ask("бюджет", tmp_path, lambda s, u: 123)  # модель вернула не текст
    assert result.sources and "выдерж" in result.answer.lower()  # честный запасной ответ + сами места
    no_chat = memory.ask("бюджет", tmp_path, None)
    assert no_chat.sources and no_chat.answer
