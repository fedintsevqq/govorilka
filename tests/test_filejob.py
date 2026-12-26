"""Расшифровка готовых файлов: разбор ошибок чтения, прогресс, отмена и сохранение части."""

import sys
import types
from pathlib import Path

import numpy as np
import pytest

from govorilka import filejob


class _FakeFrame:
    def __init__(self, samples):
        self._samples = np.asarray(samples, dtype=np.float32)

    def to_ndarray(self):
        return self._samples.reshape(-1, 1)


class _FakeResampler:
    def __init__(self, **_kwargs):
        self.calls = 0

    def resample(self, frame):
        if frame is None:
            return []
        self.calls += 1
        return [_FakeFrame(frame)]


class _FakeStream:
    type = "audio"


class _FakeContainer:
    def __init__(self, frames=(), audio=True, duration=2_000_000, error=None):
        self.streams = types.SimpleNamespace(audio=[_FakeStream()] if audio else [])
        self.duration = duration
        self._frames = frames
        self._error = error
        self.closed = False

    def decode(self, stream):
        yield from self._frames
        if self._error:
            raise self._error

    def close(self):
        self.closed = True


class FakeFFmpegError(Exception):
    """Та же ошибка, что бросает PyAV: класс один на весь файл тестов."""


def fake_av(monkeypatch, container=None, open_error=None):
    module = types.SimpleNamespace(
        FFmpegError=FakeFFmpegError,
        time_base=1_000_000,
        open=lambda path: (_ for _ in ()).throw(open_error) if open_error else container,
        AudioResampler=_FakeResampler,
    )
    monkeypatch.setitem(sys.modules, "av", module)
    return module


def test_audio_is_decoded_in_chunks_with_times(monkeypatch):
    frames = [np.zeros(1600, np.float32), np.ones(1600, np.float32)]
    container = _FakeContainer(frames)
    fake_av(monkeypatch, container)
    audio = filejob.decode_audio(Path("запись.mp3"))
    chunks = list(audio.chunks)
    assert audio.duration == 2.0
    assert [round(chunk.t, 2) for chunk in chunks] == [0.0, 0.1]  # время — начало куска
    assert chunks[1].samples.shape == (1600,)
    audio.close()
    assert container.closed  # файл закрыт: иначе он занят до сборки мусора


def test_broken_file_is_explained(monkeypatch, tmp_path):
    module = fake_av(monkeypatch)
    fake_av(monkeypatch, open_error=FakeFFmpegError("не медиа"))
    broken = tmp_path / "заметка.txt"
    broken.write_text("это не медиа", encoding="utf-8")
    with pytest.raises(filejob.FileJobError) as caught:
        filejob.decode_audio(broken)
    assert "Не открыл файл" in str(caught.value) and "не медиа" not in str(caught.value)  # английский ffmpeg — в журнал


def test_missing_and_folder_paths_are_explained_in_russian(tmp_path, monkeypatch):
    fake_av(monkeypatch, open_error=FakeFFmpegError("No such file"))
    with pytest.raises(filejob.FileJobError) as caught:
        filejob.decode_audio(tmp_path / "пропал.mp3")
    assert "Не нашёл файл" in str(caught.value) and "No such file" not in str(caught.value)
    with pytest.raises(filejob.FileJobError) as caught:
        filejob.decode_audio(tmp_path)
    assert "папка" in str(caught.value)


def test_file_without_audio_track_is_explained(monkeypatch):
    container = _FakeContainer(audio=False)
    fake_av(monkeypatch, container)
    with pytest.raises(filejob.FileJobError) as caught:
        filejob.decode_audio(Path("видео.mp4"))
    assert "нет звуковой дорожки" in str(caught.value)
    assert container.closed


def test_damaged_stream_is_explained(monkeypatch):
    container = _FakeContainer([np.zeros(160, np.float32)], error=FakeFFmpegError("обрезано"))
    fake_av(monkeypatch, container)
    audio = filejob.decode_audio(Path("битый.mp3"))
    with pytest.raises(filejob.FileJobError) as caught:
        list(audio.chunks)
    assert "повреждён или не читается" in str(caught.value)
    assert container.closed


def _job(tmp_path, monkeypatch, *, error=None, utterances=0):
    monkeypatch.setattr(filejob, "SAVE_EVERY_S", 0.0)
    settings = types.SimpleNamespace(transcripts_path=tmp_path, participant_names=[], split_speakers=False)
    monkeypatch.setattr(filejob, "decode_audio",
                        lambda path: types.SimpleNamespace(duration=1.0, chunks=iter([]), close=lambda: None))
    job = filejob.FileJob(Path("запись.wav"), settings, types.SimpleNamespace(), lambda event: None,
                          lambda progress: None, lambda saved, error: done.append((saved, error)))
    if error:
        def transcribe_and_fail():
            from govorilka.transcript import Utterance

            job.transcript.add(Utterance("Я", 0, "фраза 0", 1, "mic", "Я"))  # одну фразу успели распознать
            raise error

        monkeypatch.setattr(job, "_transcribe", transcribe_and_fail)
    else:
        def transcribe():
            from govorilka.transcript import Utterance

            for number in range(utterances):
                job.transcript.add(Utterance("Я", number, f"фраза {number}", number + 1, "mic", "Я"))
        monkeypatch.setattr(job, "_transcribe", transcribe)
    return job


done = []


def test_job_saves_transcript_and_reports_success(tmp_path, monkeypatch):
    done.clear()
    job = _job(tmp_path, monkeypatch, utterances=2)
    job._run()
    saved, error = done[-1]
    assert error is None
    assert saved == job.path and Path(saved).exists()
    text = Path(saved).read_text(encoding="utf-8")
    assert "Фраза 1" in text  # чистка ставит заглавную букву


def test_job_keeps_what_was_recognised_on_error(tmp_path, monkeypatch):
    done.clear()
    job = _job(tmp_path, monkeypatch, error=filejob.FileJobError("нет звука"), utterances=2)
    job._run()
    saved, error = done[-1]
    assert error == "нет звука"
    assert saved is not None and "Фраза 0" in Path(saved).read_text(encoding="utf-8")  # часть не потеряна


def test_unexpected_error_is_explained(tmp_path, monkeypatch):
    done.clear()
    job = _job(tmp_path, monkeypatch, error=RuntimeError("backend exploded"), utterances=0)
    job._run()
    saved, error = done[-1]
    assert saved is not None and "Ошибка расшифровки" in error  # сохранили успевшее
    assert "backend exploded" not in error and "журнале" in error  # английский текст библиотеки — только в журнал


def test_cancel_is_reported(tmp_path, monkeypatch):
    done.clear()
    job = _job(tmp_path, monkeypatch, utterances=1)
    job.cancel()
    job._run()
    saved, error = done[-1]
    assert error == filejob.CANCELLED
    assert saved is not None  # начатое всё равно сохраняем


def test_job_without_speech_does_not_create_a_file(tmp_path, monkeypatch):
    done.clear()
    job = _job(tmp_path, monkeypatch, utterances=0)
    job._run()
    saved, error = done[-1]
    assert saved is None and error is None
    assert not list(tmp_path.glob("*.md"))


def test_supported_formats_cover_dialog_and_audio():
    assert ".mp3" in filejob.SUPPORTED_FORMATS and ".mkv" in filejob.SUPPORTED_FORMATS
    types_text = " ".join(" ".join(group) for group in filejob.FILE_DIALOG_TYPES)
    assert "*.mp4" in types_text and "*.*" in types_text  # диалог открытия принимает любое расширение


def test_decode_audio_survives_garbage_path():
    # None вместо пути — русская ошибка про файл, а не AttributeError на exists
    with pytest.raises(filejob.FileJobError):
        filejob.decode_audio(None)
    with pytest.raises(filejob.FileJobError):
        filejob.decode_audio("/nonexistent/govorilka-test/file.mp3")


def test_filejob_constructor_survives_string_path(tmp_path):
    # путь строкой от вызывающего — нормализуем в Path, а не падаем на stem;
    # совсем мусор — русская FileJobError, а не AttributeError
    from govorilka.config import Settings

    media = tmp_path / "a.mp3"
    media.write_bytes(b"")
    job = filejob.FileJob(str(media), Settings(transcripts_dir=str(tmp_path)), object(),
                          lambda e: None, lambda f: None, lambda *a: None)
    assert job.transcript.title == "a"
    with pytest.raises(filejob.FileJobError):
        filejob.FileJob(None, Settings(transcripts_dir=str(tmp_path)), object(),
                        lambda e: None, lambda f: None, lambda *a: None)


def test_filejob_ctor_survives_garbage_settings(tmp_path):
    # настройки мусором: умолчания полей, а не AttributeError в конструкторе
    job = filejob.FileJob(tmp_path / "a.wav", object(), object(), lambda e: None, lambda f: None, lambda *a: None)
    assert job._diarize is False  # noqa: SLF001 — разбор на голоса без настроек выключен
    job2 = filejob.FileJob(tmp_path / "a.wav", None, object(), lambda e: None, lambda f: None, lambda *a: None)
    assert job2._diarize is False  # noqa: SLF001


def test_long_file_transcript_is_saved_with_chapters(tmp_path, monkeypatch):
    # волна 3 (Q5): длинная расшифровка файла сохраняется с заголовками глав по темам
    done.clear()
    job = _job(tmp_path, monkeypatch)

    def transcribe():
        from govorilka.transcript import Utterance

        topics = [
            (0, "квантовые компьютеры и кубиты: базовая идея и первый пример про охлаждение"),
            (300, "фотосинтез растения и хлорофилл: свет улавливают листья и стебли"),
            (600, "приготовление супа и бульона: овощи кладут в кипящую воду по очереди"),
            (900, "история мореплавания: парусные корабли пересекали океан месяцами"),
            (1200, "воспитание щенка: первые команды дают спокойно и с похвалой"),
        ]
        for start, text in topics:
            for step in range(10):
                job.transcript.add(Utterance("Лектор", start + step * 30, text, start + step * 30 + 20, "file", "Лектор"))

    monkeypatch.setattr(job, "_transcribe", transcribe)
    job._run()
    saved, error = done[-1]
    assert error is None and saved is not None
    text = Path(saved).read_text(encoding="utf-8")
    assert "## [05:00]" in text and "фотосинтез" in text.lower()
    assert "## [20:00]" in text
