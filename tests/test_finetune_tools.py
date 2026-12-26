"""Дообучение на своём железе: своя GGUF-модель итогов + инструменты подготовки данных (tools/)."""
from __future__ import annotations

import importlib.util
from pathlib import Path

from govorilka import summary
from govorilka.config import Settings

REPO = Path(__file__).resolve().parent.parent


def load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- своя модель итогов (GGUF файлом) ----------

def test_custom_model_from_file(tmp_path):
    target = tmp_path / "qwen3-4b-ft-Q4_K_M.gguf"
    target.write_bytes(b"GGUF" + b"x" * 1000)
    model = summary.custom_model(target)
    assert model is not None
    assert model.path == target
    assert model.size == target.stat().st_size
    assert model.key == "custom"


def test_custom_model_rejects_garbage(tmp_path):
    assert summary.custom_model(tmp_path / "нет-такого.gguf") is None
    txt = tmp_path / "модель.txt"
    txt.write_bytes(b"x" * 10)
    assert summary.custom_model(txt) is None  # не .gguf — не модель
    assert summary.custom_model(None) is None
    assert summary.custom_model(42) is None
    assert summary.custom_model("") is None


def test_controller_prefers_custom_summary_model(tmp_path, monkeypatch):
    from govorilka import controller as controller_module
    from govorilka.controller import Controller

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

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    target = tmp_path / "своя.gguf"
    target.write_bytes(b"GGUF" + b"y" * 500)
    ctl = Controller(Listener(), Settings(summary_model_path=str(target)), hotkeys=FakeHotkeys())
    assert ctl.summary_model().path == target
    # путь мусором — каталог по умолчанию, как раньше
    ctl2 = Controller(Listener(), Settings(summary_model_path=str(tmp_path / "нет.gguf")), hotkeys=FakeHotkeys())
    assert ctl2.summary_model().key != "custom"


# ---------- экспорт SFT-датасета из архива ----------

def test_export_summary_dataset_pairs(tmp_path):
    tool = load_tool("export_summary_dataset")
    (tmp_path / "call1.md").write_text(
        "# Планёрка\n\nДата: 12.01.2026 10:00\n\n"
        "## Итоги\n\n### Кратко\nОбсудили бюджет.\n\n### Задачи\n- Анна — отчёт — до пятницы\n\n"
        "## Разговор\n\n**[0:05] Анна:** Бюджет обсудили, отчёт до пятницы.\n\n**[0:20] Я:** Договорились.\n",
        encoding="utf-8",
    )
    (tmp_path / "empty.md").write_text("# Без итогов\n\n**[0:01] Я:** Привет\n", encoding="utf-8")
    records = tool.records_from_file(tmp_path / "call1.md")
    assert records and records[0]["template"] == ""
    messages = records[0]["messages"]
    assert messages[0]["role"] == "system" and "бюджет" in messages[1]["content"].lower()
    assert messages[2]["content"].startswith("### Кратко")
    assert tool.records_from_file(tmp_path / "empty.md") == []


def test_export_summary_dataset_detects_standup(tmp_path):
    tool = load_tool("export_summary_dataset")
    (tmp_path / "stand.md").write_text(
        "# Дейлик\n\nДата: 12.01.2026 09:00\n\n"
        "## Итоги\n\n### Сделано\n- Отчёт готов\n\n### Блокеры\n- Нет доступа\n\n"
        "## Разговор\n\n**[0:05] Я:** Отчёт готов, блокер — доступ.\n",
        encoding="utf-8",
    )
    records = tool.records_from_file(tmp_path / "stand.md")
    assert records and records[0]["template"] == "standup"


# ---------- нарезка Whisper-датасета (планирование без ffmpeg) ----------

def test_parse_talk_real_format():
    tool = load_tool("prepare_whisper_dataset")
    text = (
        "# Созвон\n\n## Итоги\n\n### Кратко\nx\n\n"
        "## Разговор\n\n"
        "**[0:05] Анна:** Обсудим бюджет подробно\n"
        "> EN: Let's discuss the budget in detail\n"
        "**[0:12] Я:** Решили сократить расход\n"
        "**[0:20] ★ Отметка — пауза**\n"
        "_[0:22] Заметка про бюджет_\n"
        "**[1:05] Борис:** Понял, делаю\n"
    )
    rows = tool.parse_talk(text)
    assert rows[0] == (5.0, "Анна", "Обсудим бюджет подробно", False)
    assert rows[1] == (12.0, "Я", "Решили сократить расход", False)
    assert rows[2][3] is True and rows[3][3] is True  # отметка и заметка — служебные
    assert rows[4] == (65.0, "Борис", "Понял, делаю", False)
    segments = tool.plan_segments(rows)
    assert [s["speaker"] for s in segments] == ["Анна", "Я", "Борис"]
    assert segments[0]["end"] == 12.0 and segments[1]["end"] == 20.0  # отметка — граница
    assert segments[2]["end"] > 65.0  # последняя оценивается по длине текста


def test_plan_whisper_segments():
    tool = load_tool("prepare_whisper_dataset")
    lines = [
        (5.0, "Анна", "Обсудим бюджет на следующий квартал подробно", False),
        (12.0, "Я", "Решили сократить расход", False),
        (20.0, "", "★ Отметка — не реплика", True),
        (25.0, "Борис", "Понял, делаю", False),
    ]
    segments = tool.plan_segments(lines)
    assert [s["speaker"] for s in segments] == ["Анна", "Я", "Борис"]  # отметка пропущена
    assert segments[0]["start"] == 5.0 and segments[0]["end"] == 12.0  # конец — начало следующей строки
    assert segments[1]["end"] == 20.0  # отметка сегментом не становится, но границу даёт
    assert segments[-1]["end"] > segments[-1]["start"]  # последняя оценивается, но положительна
