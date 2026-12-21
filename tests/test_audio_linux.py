"""Запись на Linux: поиск устройств через pactl и чтение звука через libpulse-simple (всё с заглушками)."""

from __future__ import annotations

import ctypes
import queue
import time

import numpy as np
import pytest

from govorilka import audio_linux
from govorilka.audio_base import AudioChunk, AudioError, CHUNK_SECONDS
from govorilka.config import SAMPLE_RATE

PACTL_DEFAULTS = {"get-default-source": "alsa_input.usb-mic\n", "get-default-sink": "alsa_output.pci\n"}


def fake_pactl(defaults: dict[str, str] | None = None, listing: str = "", info: str = ""):
    data = PACTL_DEFAULTS if defaults is None else defaults

    def run(*args: str) -> str:
        if args and args[0] in data:
            return data[args[0]]
        if args == ("list", "short", "sources"):
            return listing
        if args == ("info",):
            return info
        raise audio_linux.AudioError(f"pactl {args[0]} не ответил")

    return run


class FakePulse:
    """libpulse-simple: отдаёт тишину и помнит, что открывали и закрывали."""

    def __init__(self) -> None:
        self.opened: list[tuple] = []
        self.freed: list[int] = []
        self.reads = 0

    def pa_simple_new(self, *args):
        self.opened.append(args)
        return 123  # ненулевой handle

    def pa_simple_read(self, handle, buf, size, error):
        self.reads += 1
        buf[:size] = b"\x00" * size
        time.sleep(0.01)  # настоящий read блокируется — иначе заглушка забьёт очередь
        return 0

    def pa_simple_free(self, handle):
        self.freed.append(handle)


def test_default_names_prefer_get_default_commands(monkeypatch):
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl())
    assert audio_linux._default_names() == ("alsa_input.usb-mic", "alsa_output.pci")


def test_default_names_fall_back_to_info(monkeypatch):
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl(
        defaults={"get-default-source": "", "get-default-sink": ""},
        info="Default Sink: alsa_output.old\nDefault Source: alsa_input.old\n",
    ))
    assert audio_linux._default_names() == ("alsa_input.old", "alsa_output.old")


def test_default_mic_and_loopback_names(monkeypatch):
    listing = "42\talsa_input.usb-mic\tmodule-alsa-card\ts16le 1ch 44100Hz\tRUNNING\n" \
              "43\talsa_output.pci.monitor\tmodule-alsa-card\ts16le 2ch 44100Hz\tIDLE\n"
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl(listing=listing))
    audio = audio_linux.AudioSystem()
    mic = audio.default_mic()
    loop = audio.default_loopback()
    assert (mic.name, mic.index, mic.rate, mic.channels) == ("alsa_input.usb-mic", 42, 44100, 1)
    assert loop.name == "alsa_output.pci.monitor" and loop.index == 43  # монитор динамиков


def test_open_capture_delivers_16k_mono_chunks(monkeypatch):
    monkeypatch.setattr(audio_linux, "_load_pulse", lambda: FakePulse())
    audio = audio_linux.AudioSystem()
    out: "queue.Queue[AudioChunk]" = queue.Queue()
    capture = audio.open_capture(audio_linux.DeviceInfo(42, "alsa_input.usb-mic", 44100, 1), out)
    try:
        chunk = out.get(timeout=2)
        assert isinstance(chunk, AudioChunk)
        assert chunk.samples.shape == (int(SAMPLE_RATE * CHUNK_SECONDS),)
        assert chunk.samples.dtype == np.float32
    finally:
        capture.stop()
    assert capture.is_alive()  # поток читал без ошибок до самой остановки
    assert not capture._thread.is_alive()


def test_open_capture_failure_names_the_device(monkeypatch):
    class BrokenPulse(FakePulse):
        def pa_simple_new(self, *args):
            return 0

    monkeypatch.setattr(audio_linux, "_load_pulse", lambda: BrokenPulse())
    audio = audio_linux.AudioSystem()
    with pytest.raises(AudioError, match="Не открыл устройство"):
        audio.open_capture(audio_linux.DeviceInfo(0, "нет такого", 48000, 2), queue.Queue())


def test_missing_pactl_is_a_clear_audio_error(monkeypatch):
    # в минимальном окружении pactl может отсутствовать — это AudioError, а не падение приложения
    def missing(*_args, **_kwargs):
        raise FileNotFoundError(2, "No such file or directory", "pactl")

    monkeypatch.setattr(audio_linux.subprocess, "run", missing)
    with pytest.raises(AudioError, match="pactl"):
        audio_linux._pactl("info")
    with pytest.raises(AudioError, match="PulseAudio"):
        audio_linux._default_names()
    assert audio_linux.AudioSystem.default_signature() is None  # проверка подписи не роняет запись


def test_missing_pulse_says_what_is_needed(monkeypatch):
    monkeypatch.setattr(audio_linux.ctypes.util, "find_library", lambda name: None)

    def boom(name):
        raise OSError("no such file")

    monkeypatch.setattr(audio_linux.ctypes, "CDLL", boom)
    with pytest.raises(AudioError, match="PulseAudio") as caught:
        audio_linux._load_pulse()
    assert "no such file" not in str(caught.value)  # английский текст загрузчика — только в журнал


def test_default_signature_tracks_device_changes(monkeypatch):
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl())
    assert audio_linux.AudioSystem.default_signature() == ("alsa_input.usb-mic", "alsa_output.pci")
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl(defaults={}))
    monkeypatch.setattr(audio_linux, "_pactl", fake_pactl(defaults={"get-default-source": "", "get-default-sink": ""}, info=""))
    assert audio_linux.AudioSystem.default_signature() is None


def test_pactl_keeps_the_session_environment(monkeypatch):
    # pactl находит сокет PulseAudio/PipeWire по XDG_RUNTIME_DIR и PULSE_SERVER: окружение сессии
    # нельзя затирать, иначе программа не видит ни микрофон, ни колонки; нужен только LC_ALL=C для разбора
    import os
    import subprocess

    seen = {}

    def fake_run(cmd, **kwargs):
        seen.update(kwargs)
        class Result:
            returncode = 0
            stdout = ""
            stderr = ""
        return Result()

    monkeypatch.setenv("XDG_RUNTIME_DIR", "/run/user/4242")
    monkeypatch.setenv("PULSE_SERVER", "unix:/custom/pulse")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(os.environ, "get", os.environ.get)
    audio_linux._pactl("info")
    env = seen["env"]
    assert env["XDG_RUNTIME_DIR"] == "/run/user/4242"
    assert env["PULSE_SERVER"] == "unix:/custom/pulse"
    assert env["LC_ALL"] == "C"
    assert env.get("PATH")  # PATH тоже сохраняется: pactl может стоять вне /usr/bin


def test_stop_does_not_hang_on_a_stalled_sound_server(monkeypatch):
    """Сервер звука завис посреди чтения — остановка записи не должна вешать приложение.

    pa_simple_read блокируется до появления данных. Если PulseAudio/PipeWire перезапустили или он завис,
    поток чтения может не вернуться, а прежний stop() ждал его без ограничения: кнопка «стоп» замирала навсегда.
    Освобождать handle под живым чтением при этом нельзя — поток обратился бы к освобождённой памяти.
    """
    class StalledPulse(FakePulse):
        def pa_simple_read(self, handle, buf, size, error):
            time.sleep(0.5)  # сервер звука не отвечает
            return -1

    monkeypatch.setattr(audio_linux, "STOP_WAIT_S", 0.05)
    monkeypatch.setattr(audio_linux, "_load_pulse", lambda: StalledPulse())
    audio = audio_linux.AudioSystem()
    capture = audio.open_capture(audio_linux.DeviceInfo(1, "mic", 44100, 1), queue.Queue())

    started = time.monotonic()
    capture.stop()
    assert time.monotonic() - started < 0.4  # не повисли на живом потоке
    assert capture._pulse.freed == []  # устройство оставлено открытым, пока поток жив

    capture._thread.join(timeout=3)  # поток всё-таки завершился сам
    capture.stop()  # повторная остановка освобождает устройство
    assert capture._pulse.freed == [123]
