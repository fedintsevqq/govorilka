"""Самопроверка сборки: битый текст расшифровки не роняет проверку ожидаемого слова."""

from govorilka import selftest


def test_problems_survive_non_string_text(monkeypatch):
    # текст не строкой: ожидаемое слово просто не прозвучало, а не AttributeError на lower()
    monkeypatch.setenv("GOVORILKA_SELFTEST_EXPECT", "слово")
    monkeypatch.setattr(selftest, "_echo_cancellation_problem", lambda: None)
    problems = selftest._problems(None)
    assert any("слово" in problem for problem in problems)
    assert selftest._problems(123) == problems
