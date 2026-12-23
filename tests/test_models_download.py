"""Скачивание моделей: что качать, в каком порядке, сколько осталось и как это называется человеку."""

from pathlib import Path

import pytest

from govorilka import models


def test_local_dir_keeps_repo_name_readable(tmp_path, monkeypatch):
    monkeypatch.setattr(models, "MODELS_DIR", tmp_path)
    assert models.local_dir("Wespeaker/wespeaker-voxceleb-resnet34-LM") == tmp_path / "Wespeaker--wespeaker-voxceleb-resnet34-LM"


def test_folder_bytes_counts_files_only(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "a.onnx").write_bytes(b"x" * 10)
    (tmp_path / "b.bin").write_bytes(b"y" * 5)
    assert models.folder_bytes(tmp_path) == 15


def test_progress_text_uses_percent_and_megabytes():
    total = 200 * models.MB
    assert models.format_progress("модель распознавания", 100 * models.MB, total) == \
        "Скачиваю модель распознавания: 100 из 200 МБ (50%)"
    # без известного размера показываем только мегабайты
    assert models.format_progress("детектор речи", 3 * models.MB, None) == "Скачиваю детектор речи: 3 МБ…"
    # процент не выходит за 100, даже если файлов больше, чем ждали
    assert models.format_progress("модель", 300 * models.MB, total).endswith("(100%)")


def test_missing_lists_small_models_first(monkeypatch):
    monkeypatch.setattr(models, "is_downloaded", lambda kind, name: kind == "se")
    missing = models.missing("gigaam-v3-e2e-rnnt")  # модель из каталога
    assert [item[0] for item in missing] == ["vad", "asr"]  # маленькие первыми, готовые не в списке
    assert missing[0][2] == "детектор речи"


def test_missing_skips_local_folder_models(monkeypatch):
    class Ref:
        local_only = True
        local_dir = Path("/tmp/своя-модель")

    monkeypatch.setattr(models.asr_models, "parse", lambda name: Ref())
    monkeypatch.setattr(models, "is_downloaded", lambda kind, name: kind != "vad")
    assert [(kind, label) for kind, _name, label in models.missing("/tmp/своя-модель")] == [("vad", "детектор речи")]


def test_ensure_downloaded_does_nothing_when_present(monkeypatch):
    monkeypatch.setattr(models, "is_downloaded", lambda kind, name: True)
    called = []
    monkeypatch.setattr(models, "_download", lambda *args: called.append(args))
    models.ensure_downloaded("vad", models.VAD_NAME, "детектор речи", lambda _s: None)
    assert called == []


def test_download_downloads_once_under_lock(monkeypatch):
    downloaded = {"done": False}

    def is_downloaded(kind, name):
        return downloaded["done"]

    def download(kind, name, label, on_status):
        downloaded["done"] = True

    monkeypatch.setattr(models, "is_downloaded", is_downloaded)
    monkeypatch.setattr(models, "_download", download)
    models.ensure_downloaded("vad", models.VAD_NAME, "детектор речи", lambda _s: None)
    assert downloaded["done"]


def test_local_folder_model_reports_what_is_missing(monkeypatch):
    class Ref:
        local_only = True
        local_dir = Path("/tmp/своя-модель")
        quantization = None

    class Resolver:
        def resolve_model(self, quantization=None):
            raise FileNotFoundError("encoder.int8.onnx")

    monkeypatch.setattr(models.asr_models, "parse", lambda name: Ref())
    monkeypatch.setattr(models, "is_downloaded", lambda kind, name: False)
    monkeypatch.setattr(models, "_resolver", lambda kind, name, offline: Resolver())
    with pytest.raises(models.asr_models.ModelError) as caught:
        models.ensure_downloaded("asr", "/tmp/своя-модель", "модель распознавания", lambda _s: None)
    assert "encoder.int8.onnx" in str(caught.value)  # человеку видно, какого файла не хватает


def test_download_reports_start_and_leaves_no_thread(tmp_path, monkeypatch):
    folder = tmp_path / "model"
    messages = []

    class Resolver:
        def resolve_model(self, quantization=None):
            (folder / "weights.onnx").write_bytes(b"x" * 1024)

    monkeypatch.setattr(models, "POLL_S", 0.01)
    monkeypatch.setattr(models, "_resolver", lambda kind, name, offline: Resolver())
    monkeypatch.setattr(models, "_expected_bytes", lambda resolver, quantization=None: 2048)
    monkeypatch.setattr(models.asr_models, "parse", lambda name: type("Ref", (), {"local_dir": folder, "quantization": "int8"})())
    models._download("asr", "gigaam-v3-e2e-rnnt", "модель распознавания", messages.append)
    assert messages[0].startswith("Скачиваю модель распознавания: 0 из")
    assert models.folder_bytes(folder) == 1024


def test_download_failure_still_stops_the_progress_thread(tmp_path, monkeypatch):
    folder = tmp_path / "model"

    class Resolver:
        def resolve_model(self, quantization=None):
            raise OSError("нет сети")

    monkeypatch.setattr(models, "POLL_S", 0.01)
    monkeypatch.setattr(models, "_resolver", lambda kind, name, offline: Resolver())
    monkeypatch.setattr(models, "_expected_bytes", lambda resolver, quantization=None: None)
    monkeypatch.setattr(models.asr_models, "parse", lambda name: type("Ref", (), {"local_dir": folder, "quantization": None})())
    with pytest.raises(OSError):
        models._download("asr", "gigaam-v3-e2e-rnnt", "модель", lambda _s: None)
    assert folder.is_dir()


def test_prefetch_returns_whether_it_downloaded(monkeypatch):
    calls = []
    monkeypatch.setattr(models, "missing", lambda name: [("vad", models.VAD_NAME, "детектор речи")])
    monkeypatch.setattr(models, "ensure_downloaded", lambda *args: calls.append(args))
    statuses = []
    assert models.prefetch("gigaam-v3-e2e-rnnt", statuses.append) is True
    assert calls and statuses == [models.DOWNLOADED]

    monkeypatch.setattr(models, "missing", lambda name: [])
    assert models.prefetch("gigaam-v3-e2e-rnnt", statuses.append) is False


def test_models_helpers_survive_garbage():
    # None вместо счётчиков/путей раньше ронял TypeError/AttributeError в прогрессе загрузки
    assert "Скачиваю" in models.format_progress("l", None, None)
    assert models.folder_bytes(None) == 0
    assert models.local_dir(None) == models.local_dir("")
    assert all(kind != "asr" for kind, _, _ in models.missing(None))  # без имени не предлагаем качать asr


def test_format_progress_survives_garbage_inputs():
    # общий объём мусором — «просто мегабайты», а не TypeError на делении в статусе загрузки
    from govorilka.models import format_progress

    assert format_progress("модель", "x", "y").startswith("Скачиваю модель: 0 МБ")
    assert format_progress(None, None, None).startswith("Скачиваю None: 0 МБ")
    assert "из" not in format_progress("модель", 5, "мусор")


def test_quantization_survives_garbage_name():
    # имя мусором: квантизация неизвестна (None), а не ModelError из parse
    assert models._quantization("asr", None) is None
    assert models._quantization("asr", 123) is None
    assert models._quantization("vad", None) is None
    assert models._quantization("asr", "gigaam-v3-e2e-ctc") is None


def test_ensure_downloaded_rejects_garbage_kind():
    # вид модели мусором: русская ValueError, а не сырой KeyError из словаря резолверов
    with pytest.raises(ValueError, match="Неизвестный вид модели"):
        models.ensure_downloaded("мусор", 123, 123, 123)
    with pytest.raises(ValueError, match="Неизвестный вид модели"):
        models.ensure_downloaded(123, None, None, 123)
