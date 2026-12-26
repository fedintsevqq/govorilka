"""Озвучка локальной нейросетью Piper: текст для чтения, докачка голоса и понятные ошибки."""

import sys
import types
from pathlib import Path

import pytest

from govorilka import tts


@pytest.fixture()
def voices_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(tts, "DATA_DIR", tmp_path)
    return tmp_path


class _Response:
    """Ответ requests: с контекстным менеджером, как настоящий."""

    def __init__(self, body=b"model", status=200, fail=None):
        self.body = body
        self.status_code = status
        self.fail = fail
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def raise_for_status(self):
        if self.fail:
            raise self.fail

    def iter_content(self, size):
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]


def fake_requests(monkeypatch, response, seen=None):
    """Подмена requests: все запросы записываются, чтобы видеть адрес и заголовки каждого."""
    def get(url, **kwargs):
        if seen is not None:
            seen.append({**kwargs, "url": url})
        return response

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(get=get, HTTPError=RuntimeError))


def test_plain_removes_markdown_and_code():
    text = "# Итоги\n\n```python\nprint(1)\n```\n**Решили** `так` > цитата"
    assert "print" not in tts.plain(text)
    assert "**" not in tts.plain(text) and "`" not in tts.plain(text)
    assert tts.plain("") == ""


def test_plain_stops_at_a_word_boundary():
    text = "слово " * 400  # заведомо длиннее предела
    spoken = tts.plain(text)
    assert len(spoken) <= 1500
    assert spoken.endswith("слово")  # не обрываем посреди слова


def test_unknown_voice_is_refused(voices_dir):
    with pytest.raises(tts.TtsError) as caught:
        tts.ensure_voice("нет-такого")
    assert "Неизвестный голос" in str(caught.value)
    with pytest.raises(tts.TtsError):  # папку из строки настроек не строим: «../» не должна уводить из tts/
        tts.voice_dir("../../etc")


def test_existing_voice_is_not_downloaded_again(voices_dir, monkeypatch):
    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    onnx = folder / "ru_RU-dmitri-medium.onnx"
    onnx.write_bytes(b"ready")
    (folder / "ru_RU-dmitri-medium.onnx.json").write_bytes(b"{}")
    import hashlib
    monkeypatch.setitem(tts.VOICES["dmitri"], "sha256", hashlib.sha256(b"ready").hexdigest())
    fake_requests(monkeypatch, _Response(fail=AssertionError("качать не должны")))
    assert tts.ensure_voice("dmitri") == onnx


def test_voice_download_writes_both_files(voices_dir, monkeypatch):
    statuses = []
    seen = []
    fake_requests(monkeypatch, _Response(b"weights"), seen)
    import hashlib
    monkeypatch.setitem(tts.VOICES["irina"], "sha256", hashlib.sha256(b"weights").hexdigest())
    onnx = tts.ensure_voice("irina", statuses.append)
    assert onnx.name == "ru_RU-irina-medium.onnx"
    assert onnx.read_bytes() == b"weights"
    assert onnx.with_suffix(".onnx.json").exists()
    assert statuses and "Ирина" in statuses[0]
    urls = [call["url"] for call in seen]
    assert urls[0].endswith("ru_RU-irina-medium.onnx")  # сначала сама модель голоса из репозитория Piper
    assert urls[1].endswith("ru_RU-irina-medium.onnx.json")  # потом её описание


def test_download_resumes_from_part_file(voices_dir, monkeypatch):
    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    part = folder / "ru_RU-dmitri-medium.onnx.part"
    part.write_bytes(b"half")
    seen = []
    fake_requests(monkeypatch, _Response(b"-done", status=206), seen)
    import hashlib
    monkeypatch.setitem(tts.VOICES["dmitri"], "sha256", hashlib.sha256(b"half-done").hexdigest())
    onnx = tts.ensure_voice("dmitri")
    assert seen[0]["headers"]["Range"] == "bytes=4-"  # докачиваем с места обрыва
    assert onnx.read_bytes() == b"half-done"


def test_server_without_ranges_restarts_the_file(voices_dir, monkeypatch):
    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    (folder / "ru_RU-dmitri-medium.onnx.part").write_bytes(b"half")
    fake_requests(monkeypatch, _Response(b"full", status=200))
    import hashlib
    monkeypatch.setitem(tts.VOICES["dmitri"], "sha256", hashlib.sha256(b"full").hexdigest())
    assert tts.ensure_voice("dmitri").read_bytes() == b"full"  # сервер не умеет докачку — начинаем заново


def test_finished_part_is_renamed_without_download(voices_dir, monkeypatch):
    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    (folder / "ru_RU-dmitri-medium.onnx.part").write_bytes(b"complete")
    fake_requests(monkeypatch, _Response(status=416))

    target = folder / "ru_RU-dmitri-medium.onnx"
    tts._fetch("https://example.invalid/voice", target, lambda: False)
    assert target.read_bytes() == b"complete"


def test_cancel_keeps_part_file_for_resume(voices_dir, monkeypatch):
    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    fake_requests(monkeypatch, _Response(b"x" * 200_000))
    with pytest.raises(tts.TtsError) as caught:
        tts._fetch("https://example.invalid/voice", folder / "voice.onnx", lambda: True)
    assert "Отменено" in str(caught.value)
    assert (folder / "voice.onnx.part").exists()  # начатое не выбрасываем: докачаем в следующий раз


def test_missing_piper_gives_a_readable_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "piper", None)  # import piper.voice упадёт ImportError
    with pytest.raises(tts.TtsError) as caught:
        tts._engine()
    assert "pip install piper-tts" in str(caught.value)


def test_no_text_to_speak(voices_dir):
    with pytest.raises(tts.TtsError) as caught:
        tts.synthesize("   ")
    assert "Нечего озвучивать" in str(caught.value)


def test_synthesis_failure_is_explained(voices_dir, monkeypatch):
    class Voice:
        def synthesize_wav(self, text, out):
            raise RuntimeError("onnxruntime exploded")

    monkeypatch.setattr(tts, "_load", lambda key, on_status, cancelled: Voice())
    with pytest.raises(tts.TtsError) as caught:
        tts.synthesize("привет")
    assert "Голос не смог прочитать текст" in str(caught.value)
    assert "onnxruntime exploded" not in str(caught.value)  # деталь библиотеки — только в журнал


def test_voice_load_failure_hides_library_detail(voices_dir, monkeypatch):
    def broken_load(key, on_status, cancelled):
        raise OSError("No such file or directory: voice.onnx")

    monkeypatch.setattr(tts, "_load", broken_load)
    with pytest.raises(tts.TtsError) as caught:
        tts.synthesize("привет")
    assert "Не получилось загрузить голос" in str(caught.value)
    assert "No such file" not in str(caught.value)


def test_missing_player_is_reported(voices_dir, monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(tts.shutil, "which", lambda name: None)
    with pytest.raises(tts.TtsError) as caught:
        tts._play(Path("/tmp/voice.wav"))
    assert "проигрыватель" in str(caught.value)


def test_player_failure_is_reported(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(tts.shutil, "which", lambda name: f"/usr/bin/{name}")
    import subprocess

    def broken(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, "afplay")

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(tts.TtsError) as caught:
        tts._play(Path("/tmp/voice.wav"))
    assert "Не получилось проиграть звук" in str(caught.value)
    assert "returned non-zero" not in str(caught.value)  # строка команды проигрывателя человеку не нужна


def test_speak_async_reports_errors_without_raising(monkeypatch):
    monkeypatch.setattr(tts, "speak", lambda *a, **k: (_ for _ in ()).throw(tts.TtsError("нет голоса")))
    errors = []
    thread = tts.speak_async("привет", on_error=errors.append)
    thread.join(timeout=5)
    assert errors == ["нет голоса"]  # интерфейс узнаёт причину, программа не падает


def test_voice_checksum_mismatch_is_rejected(voices_dir, monkeypatch):
    # аудит A-08: скачанный голос с чужой контрольной суммой на диске не остаётся
    import hashlib

    monkeypatch.setitem(tts.VOICES["dmitri"], "sha256", hashlib.sha256(b"good").hexdigest())
    fake_requests(monkeypatch, _Response(b"evil"))
    with pytest.raises(tts.TtsError) as caught:
        tts.ensure_voice("dmitri")
    assert "Контрольная сумма" in str(caught.value)
    assert not (tts.voice_dir("dmitri") / "ru_RU-dmitri-medium.onnx").exists()


def test_corrupt_existing_voice_is_downloaded_again(voices_dir, monkeypatch):
    # аудит A-08: существующий .onnx с чужой суммой удаляется и качается заново
    import hashlib

    folder = tts.voice_dir("dmitri")
    folder.mkdir(parents=True)
    (folder / "ru_RU-dmitri-medium.onnx").write_bytes(b"stale")
    (folder / "ru_RU-dmitri-medium.onnx.json").write_bytes(b"{}")
    monkeypatch.setitem(tts.VOICES["dmitri"], "sha256", hashlib.sha256(b"fresh").hexdigest())
    fake_requests(monkeypatch, _Response(b"fresh"))
    onnx = tts.ensure_voice("dmitri")
    assert onnx.read_bytes() == b"fresh"
