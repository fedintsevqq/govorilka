"""Замер точности: метрики считаются верно, папка без расшифровок не пропускается молча."""

import importlib.util
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_tool():
    spec = importlib.util.spec_from_file_location("benchmark_accuracy", ROOT / "tools" / "benchmark_accuracy.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_metrics_count_errors_the_way_the_table_promises():
    tool = _load_tool()
    assert tool.cer("кот", "кот") == 0
    assert tool.cer("кот", "кота") == 1 / 3  # одно лишнее слово к трем правильным символам
    assert tool.wer("я шёл домой", "я пошёл домой") == 1 / 3
    assert tool.cer("", "") == 0 and tool.cer("", "лишнее") == 1
    assert tool.normalize("Ёжик,   ушёл!") == "ежик ушел"


def _write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16_000)
        wf.writeframes(b"\x00\x00" * 1600)


def test_benchmark_reads_pairs_and_prints_zero_for_a_perfect_model(tmp_path, monkeypatch, capsys):
    tool = _load_tool()
    _write_wav(tmp_path / "пример.wav")
    (tmp_path / "пример.txt").write_text("привет мир", encoding="utf-8")

    class Perfect:
        def __init__(self, name):
            pass

        def transcribe(self, audio):
            return "Привет, мир!"

    monkeypatch.setattr(tool, "Recognizer", Perfect)
    assert tool.main([str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "пример.wav" not in out  # имена файлов в таблицу не лезут, лезут только цифры
    assert "0,0%" in out and "gigaam" in out


def test_benchmark_refuses_a_folder_without_transcripts(tmp_path, monkeypatch, capsys):
    tool = _load_tool()
    _write_wav(tmp_path / "пример.wav")
    assert tool.main([str(tmp_path)]) == 1
    assert ".txt" in capsys.readouterr().err
