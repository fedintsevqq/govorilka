"""Этап 2: шаблоны итогов под типы встреч и системные промпты шаблонов."""
from __future__ import annotations

from govorilka import actions, summary


class FakeServer:
    def __init__(self, answer="### Кратко\nТекст"):
        self.answer = answer
        self.systems: list[str] = []

    def chat(self, system, user, max_tokens=None):
        self.systems.append(system)
        return self.answer


def test_standup_template_sections():
    fmt = summary.template_format("standup")
    for heading in ("### Сделано", "### Планы", "### Блокеры"):
        assert heading in fmt
    assert "по участникам" in fmt  # блокеры и планы — по людям поименно


def test_one_on_one_template_sections():
    fmt = summary.template_format("one_on_one")
    for heading in ("### Ключевые темы", "### Договорённости", "### Сильные стороны",
                    "### Зоны роста", "### Следующие шаги"):
        assert heading in fmt


def test_default_format_sections_match_product_template():
    for heading in ("### Кратко", "### Решения", "### Задачи", "### Открытые вопросы"):
        assert heading in summary.FORMAT


def test_template_system_extends_base():
    base = summary.template_system("")
    assert base.startswith(summary.SYSTEM[:40])  # общий запрет выдумывать — у всех шаблонов
    standup = summary.template_system("standup")
    one = summary.template_system("one_on_one")
    assert standup != base and one != base and standup != one
    assert "стендап" in standup.lower()
    assert summary.template_system("нет-такого") == base  # мусор — общий системный промпт


def test_summarize_uses_template_system():
    server = FakeServer()
    summary.summarize(server, "Я: Привет\nАнна: Привет", template="standup")
    assert server.systems and "стендап" in server.systems[0].lower()
    server2 = FakeServer()
    summary.summarize(server2, "Я: Привет\nАнна: Привет")
    assert "стендап" not in server2.systems[0].lower()


def test_actions_parse_from_every_template():
    samples = {
        "default": ("### Кратко\nОк.\n\n### Задачи\n- Анна — отправить отчёт — до пятницы\n", "отправить отчёт"),
        "standup": ("### Сделано\n- Отчёт готов\n\n### Планы\n- Анна — отправить отчёт — до пятницы\n\n### Блокеры\n- Нет доступа к серверу\n", "отправить отчёт"),
        "one_on_one": ("### Ключевые темы\nРост\n\n### Договорённости\n- Я — подготовить план роста — к понедельнику\n\n### Следующие шаги\n- Встреча через месяц\n", "подготовить план роста"),
    }
    for name, (text, expected) in samples.items():
        found = actions.extract(text)
        assert found and expected in found[0].text, (name, found)
