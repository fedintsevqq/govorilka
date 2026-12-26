"""Ревью PR #36 (Principal review): регрессионные тесты на реальные дефекты этапов 1–5.

Каждый тест падает на коде до фикса и проходит после:
- .ics: одинаковые задачи дают одинаковый UID — календарь при импорте теряет дубль;
- субтитры: блоки соседних реплик перекрываются по времени;
- глоссарий: термины с «/» и «+» не матчатся, а «c++» превращается в «C++++»;
- голосовая команда: перехваченный финал не сбрасывает partial-превью в UI;
- Whisper-нарезка: вторая партия сегментов перезаписывает файлы первой;
- экспорт датасета: почты, телефоны и API-ключи уходят в обучающий jsonl как есть.
"""
from __future__ import annotations

import importlib.util
from datetime import date
from pathlib import Path
from types import SimpleNamespace

from govorilka import actions, exporters, project_glossary

REPO = Path(__file__).resolve().parent.parent


def load_tool(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------- 1. .ics: уникальный UID каждой задачи ----------

def test_ics_uids_unique_for_identical_tasks():
    items = [
        actions.ActionItem("Отчёт", "Анна", "до пятницы", False, 1),
        actions.ActionItem("Отчёт", "Анна", "до пятницы", False, 2),
        actions.ActionItem("Созвон с клиентом", "Я", "", False, 3),
    ]
    ics = exporters.tasks_to_ics(items, uid_seed="call-1", today=date(2026, 1, 12))
    uids = [line.split(":", 1)[1] for line in ics.split("\r\n") if line.startswith("UID:")]
    assert len(uids) == 3
    assert len(set(uids)) == 3  # дубли в чек-листе — разные VTODO, а не один UID на всех


def test_ics_uids_stable_across_reexport():
    items = [actions.ActionItem("Отчёт", "Анна", "до пятницы", False, 1)] * 2
    first = exporters.tasks_to_ics(items, uid_seed="call-1", today=date(2026, 1, 12))
    second = exporters.tasks_to_ics(items, uid_seed="call-1", today=date(2026, 1, 12))
    assert first == second  # повторный экспорт того же списка — те же UID, без дублей в календаре


# ---------- 2. Субтитры: без перекрытий ----------

class _Utt:
    def __init__(self, start, end, text, speaker="Анна"):
        self.start, self.end, self.text, self.speaker, self.source = start, end, text, speaker, ""


def test_subtitle_blocks_do_not_overlap():
    blocks = exporters.subtitle_blocks([
        _Utt(0.0, 3.0, "Короткая фраза"),
        _Utt(2.0, 4.0, "Следующая реплика"),
        _Utt(10.0, 11.0, "Далёкая"),
    ])
    for left, right in zip(blocks, blocks[1:], strict=False):
        assert left[1] <= right[0]  # конец блока не позже начала следующего (VLC/Premiere)


def test_subtitles_text_is_preserved_when_clamped():
    srt = exporters.to_srt([_Utt(0.0, 3.0, "Короткая"), _Utt(2.0, 4.0, "Следующая")])
    assert "Короткая" in srt and "Следующая" in srt


# ---------- 3. Глоссарий: спецсимволы в терминах ----------

def test_glossary_slash_term_matches():
    assert project_glossary.correct("у нас ci/cd пайплайн работает", ["CI/CD"]) == "у нас CI/CD пайплайн работает"


def test_glossary_plus_term_not_corrupted():
    assert project_glossary.correct("пишем на c++ и c++17", ["C++"]) == "пишем на C++ и C++17"


def test_glossary_dot_term_matches_written_form():
    assert project_glossary.correct("подняли node.js версию", ["Node.js"]) == "подняли Node.js версию"


def test_glossary_domains_and_emails_still_untouched():
    text = "домен govorilka.ru и почта ютрек@mail.com цела"
    assert project_glossary.correct(text, ["Говорилка", "YouTrack"]) == text


def test_glossary_long_term_beats_short_prefix():
    terms = ["Р7", "Р7-Офис"]
    assert project_glossary.correct("сервер р7-офис отвечает", terms) == "сервер Р7-Офис отвечает"
    assert project_glossary.correct("сервер р7 отвечает", terms) == "сервер Р7 отвечает"


# ---------- 4. Голосовая команда сбрасывает partial-превью ----------

def test_voice_command_final_clears_partial_preview(tmp_path):
    from govorilka.pipeline import TextEvent
    from govorilka.session import Session

    seen = []
    commands = []
    settings = SimpleNamespace(
        capture_mic=True, capture_system=False, participant_names=(),
        transcripts_path=tmp_path, echo_filter=False, voice_commands_enabled=True,
    )
    session = Session(
        settings, object(), "тест", seen.append, lambda *a: None,
        on_voice_command=lambda cmd, event: commands.append(cmd),
    )
    session._handle_text(TextEvent("mic", "Я", "partial", "Вокс, отме", 0.0, 1.0))
    session._handle_text(TextEvent("mic", "Я", "final", "Вокс, отметка", 0.0, 1.5))
    assert commands and commands[0].action == "mark"  # команда исполнена
    assert session.transcript.utterances == []  # в протокол не попала
    finals = [event for event in seen if event.kind != "partial"]
    assert finals and finals[-1].kind == "discard"  # превью сброшено, иначе «Вокс, отме» висит в live-тексте


# ---------- 5. Whisper-нарезка: файлы не перезаписываются ----------

def test_whisper_cut_segments_never_overwrite(tmp_path, monkeypatch):
    tool = load_tool("prepare_whisper_dataset")
    monkeypatch.setattr(tool.shutil, "which", lambda _: "ffmpeg")
    monkeypatch.setattr(tool.subprocess, "run", lambda cmd, check=True: Path(cmd[-1]).write_bytes(b"wav"))
    first = tool.cut_segments(Path("a.mp4"), [{"start": 0.0, "end": 2.0, "speaker": "Я", "text": "раз"}], tmp_path)
    second = tool.cut_segments(Path("b.mp4"), [{"start": 0.0, "end": 2.0, "speaker": "Я", "text": "два"}], tmp_path)
    paths = [row["audio_filepath"] for row in first + second]
    assert len(paths) == len(set(paths))  # manifest не ссылается дважды на один файл


# ---------- 6. Датасет: персональные данные и секреты не уходят в обучение ----------

def test_summary_dataset_redacts_secrets(tmp_path):
    tool = load_tool("export_summary_dataset")
    source = tmp_path / "call.md"
    source.write_text(
        "# Созвон\n\n## Итоги\n\n### Кратко\nПисал anna@corp.ru, ключ sk-proj-AbCdEfGhIjKlMnOpQrStUvWx\n\n"
        "## Разговор\n\n**[0:05] Анна:** Телефон +7 916 123-45-67, токен "
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789, бюджет 1 000 000 рублей.\n",
        encoding="utf-8",
    )
    records = tool.records_from_file(source)
    blob = records[0]["messages"][1]["content"] + records[0]["messages"][2]["content"]
    assert "anna@corp.ru" not in blob
    assert "916" not in blob
    assert "ghp_" not in blob and "sk-proj-" not in blob
    assert "бюджет 1 000 000" in blob  # обычные числа не режутся


def test_whisper_segments_redact_secrets():
    tool = load_tool("prepare_whisper_dataset")
    rows = [(0.0, "Анна", "пиши на anna@corp.ru или звони +7 916 123-45-67", False),
            (5.0, "Я", "понял", False)]
    segments = tool.plan_segments(rows)
    assert "anna@corp.ru" not in segments[0]["text"]
    assert "916" not in segments[0]["text"]


# ---------- второй проход: многословные термины глоссария ----------

def test_glossary_multiword_term_matches_spoken_tokens():
    assert project_glossary.correct("сервер р7 офис отвечает", ["Р7 Офис"]) == "сервер Р7 Офис отвечает"
    assert project_glossary.correct("компания сбер банк репорт", ["Сбер Банк"]) == "компания Сбер Банк репорт"


def test_glossary_multiword_term_wins_over_single_and_needs_space_gap():
    terms = ["Р7", "Р7 Офис"]
    assert project_glossary.correct("р7 офис отвечает", terms) == "Р7 Офис отвечает"
    # запятая между словами — не фраза: остаются одиночные токены как были
    assert project_glossary.correct("р7, офис отвечает", ["Р7-Офис"]) == "р7, офис отвечает"


# ---------- второй проход: пустой датасет в обучении — понятный стоп до импорта torch ----------

def test_train_summary_empty_dataset_stops_early(tmp_path):
    import pytest

    tool = load_tool("train_summary_lora")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="пуст"):
        tool.main(["--data", str(empty)])


def test_train_whisper_empty_manifest_stops_early(tmp_path):
    import pytest

    tool = load_tool("train_whisper_lora")
    empty = tmp_path / "empty.jsonl"
    empty.write_text("\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="пуст"):
        tool.main(["--data", str(empty)])


# ---------- третий проход: подсказка «Вокс» ----------

def test_vox_hint_question_reaches_assistant(tmp_path, monkeypatch):
    from govorilka import controller as controller_module
    from govorilka.controller import Controller
    from govorilka.transcript import Transcript, Utterance
    from govorilka.voice_commands import VoiceCommand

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

    class FakeAssistant:
        def __init__(self):
            self.calls = []

        def ask_context(self, question, context):
            self.calls.append((question, list(context)))

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    from govorilka.config import SOURCE_SYSTEM, Settings

    ctl = Controller(Listener(), Settings(transcripts_dir=str(tmp_path)), hotkeys=FakeHotkeys())
    ctl.transcript = Transcript(__import__("datetime").datetime(2026, 1, 12, 10, 0))
    ctl.transcript.add(Utterance("Анна", 100.0, "Обсудили бюджет и ценник", 130.0, SOURCE_SYSTEM))
    fake = FakeAssistant()
    ctl._assistant = fake
    ctl.handle_voice_command(VoiceCommand("hint", "про бюджет"))
    assert fake.calls and "бюджет" in fake.calls[0][0]  # тема из команды не выбрасывается


def test_assistant_pending_context_stays_with_its_question(monkeypatch):
    import threading

    from govorilka import assistant as assistant_module
    from govorilka.assistant import CallAssistant, ChatEndpoint

    seen = []
    called = threading.Event()

    def fake_stream(endpoint, messages, on_delta, cancelled=lambda: False, max_tokens=0):
        seen.extend(messages)
        called.set()
        return "ответ"

    monkeypatch.setattr(assistant_module, "stream_chat", fake_stream)
    helper = CallAssistant(
        lambda cancelled: ChatEndpoint("http://127.0.0.1:9/v1", "m"), "", lambda *_a: None, auto=False)
    try:
        helper.feed("Анна", "общий контекст всего звонка", True)
        helper.ask_context("что решили?", ["МАРКЕР_ДВУХ_МИНУТ про бюджет"])
        assert helper.answer_last()  # обычный вопрос — самый свежий, воркер возьмёт его
        helper.start()
        assert called.wait(timeout=5.0)
    finally:
        helper.stop()
    blob = "\n".join(message.get("content", "") for message in seen)
    assert "МАРКЕР_ДВУХ_МИНУТ" not in blob  # контекст «Вокс» не прилип к чужому вопросу
    assert "общий контекст всего звонка" in blob  # обычный вопрос идёт по полному контексту


# ---------- четвёртый проход: пустой разговор в summarize ----------

def test_summarize_empty_talk_is_refused_without_model_call():
    import pytest

    from govorilka import summary

    class FakeServer:
        def __init__(self):
            self.calls = 0

        def chat(self, system, prompt, max_tokens=1000):
            self.calls += 1
            return "### Кратко\nВыдуманный итог"

    fake = FakeServer()
    with pytest.raises(summary.SummaryError, match="Пуст"):
        summary.summarize(fake, "   \n  ", lambda _s: None, lambda: False)
    assert fake.calls == 0  # модель не выдумывает итоги из пустоты


# ---------- пятый проход: загрузка переводчика не держит замок сессии ----------

def test_translator_load_does_not_hold_session_lock(tmp_path):
    import threading
    import time
    from types import SimpleNamespace

    from govorilka.pipeline import TextEvent
    from govorilka.session import Session

    class SlowTranslator:
        lang = "en"

        def translate(self, text):
            return "EN: " + text

    def slow_factory():
        time.sleep(0.6)  # первая загрузка локальной модели перевода
        return SlowTranslator()

    settings = SimpleNamespace(
        capture_mic=True, capture_system=False, participant_names=(),
        transcripts_path=tmp_path, echo_filter=False, translate_enabled=True,
    )
    session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                      translator_factory=slow_factory)
    worker = threading.Thread(
        target=session._handle_text,
        args=(TextEvent("mic", "Я", "final", "hello world", 0.0, 1.0),), daemon=True)
    try:
        worker.start()
        time.sleep(0.25)  # фабрика уже спит внутри загрузки
        acquired = session._lock.acquire(timeout=0.3)
        try:
            assert acquired, "замок сессии захвачен на время загрузки переводчика: UI ждёт"
        finally:
            if acquired:
                session._lock.release()
        worker.join(timeout=5.0)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            utterances = session.transcript.utterances
            if utterances and utterances[0].translation:
                break
            time.sleep(0.05)
        assert utterances and utterances[0].translation  # перевод в итоге применён
    finally:
        session.stop()
