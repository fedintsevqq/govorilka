"""Волна 2 (Q4): бриф перед созвоном — договорённости и открытые задачи с участниками из архива."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from govorilka import brief


@pytest.fixture
def archive(tmp_path: Path) -> Path:
    call = tmp_path / "2026-03-10_10-00_Бюджет.md"
    call.write_text(
        "# Бюджет\n"
        "Дата: 10.03.2026 10:00\n"
        "**[0:05] Анна:** бюджет согласовали, ремонт отложили\n"
        "**[1:00] Борис:** до пятницы пришлю смету на ремонт\n"
        "**[2:00] Анна:** договорились встретиться с подрядчиком в понедельник\n"
        "**[3:00] Вера:** обсудим погоду и отпуск\n",
        encoding="utf-8",
    )
    return tmp_path


def ok_chat(system, user, max_tokens=800):
    assert "10.03.2026" in user  # выдержки с источниками ушли модели
    return "Договорённости: бюджет согласован [10.03.2026 · 0:05]. Открыто: Борис пришлёт смету [10.03.2026 · 1:00]."


def test_extract_people_from_title_and_notes():
    people = brief.extract_people("Созвон с Анной про бюджет", "Участники: Борис, Анна. Принести смету.")
    lowered = {p.lower() for p in people}
    assert any("анн" in p for p in lowered)
    assert any("борис" in p for p in lowered)


def test_extract_people_prefers_known_spelling():
    people = brief.extract_people("Созвон с Анной", "", known=("Анна", "Борис"))
    assert "Анна" in people
    assert "Борис" not in people


def test_compose_answers_with_sources(archive):
    seen = {}

    def chat(system, user, max_tokens=800):
        seen["user"] = user
        return ok_chat(system, user, max_tokens)

    result = brief.compose(
        "Созвон с Анной про бюджет", "Обсудить смету с Борисом", "2026-12-25T15:00:00+03:00",
        archive, known_people=("Анна", "Борис"), chat=chat,
    )
    assert result.text.startswith("Договорённости")
    assert result.sources
    texts = " ".join(m.text for m in result.sources)
    assert "бюджет согласовали" in texts
    assert "пришлю смету" in texts
    assert "погоду" not in texts  # чужие разговоры в бриф не попали


def test_compose_without_sources_does_not_call_model(archive):
    def chat(system, user, max_tokens=800):  # pragma: no cover - не должна вызываться
        raise AssertionError("модель вызвана без выдержек")

    result = brief.compose("Созвон с незнакомцами", "", "", archive, chat=chat)
    assert "не нашлось" in result.text.lower() or "нет" in result.text.lower()
    assert result.sources == ()


def test_compose_without_chat_keeps_sources(archive):
    result = brief.compose("Созвон с Анной", "", "", archive, known_people=("Анна",), chat=None)
    assert result.sources
    assert result.text


def test_compose_survives_garbage(archive):
    result = brief.compose(None, None, None, None, chat=lambda s, u, max_tokens=800: "ок")
    assert result.text
    assert result.sources == ()
    weird = brief.compose(123, [], object(), archive, chat=lambda s, u, max_tokens=800: None)
    assert weird.text  # не-текст от модели — запасная фраза, а не падение


def test_compose_strips_thinking(archive):
    result = brief.compose(
        "Созвон с Анной", "", "", archive, known_people=("Анна",),
        chat=lambda s, u, max_tokens=800: "<think>долго думаю</think>Кратко: всё согласовано.",
    )
    assert result.text == "Кратко: всё согласовано."
