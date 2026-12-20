"""Linux-звук без PulseAudio: разбор ответов pactl и понятные ошибки вместо падений."""

import subprocess

import pytest

from govorilka import audio_linux


def fake_pactl(monkeypatch, answers: dict[tuple[str, ...], str]):
    """Подмена pactl: на каждую команду свой ответ; неизвестная команда — ошибка, как у настоящей утилиты."""
    calls = []

    def run(*args):
        calls.append(args)
        if args in answers:
            return answers[args]
        raise audio_linux.AudioError(f"pactl {args[0]} не ответил: 1")

    monkeypatch.setattr(audio_linux, "_pactl", run)
    return calls


def test_default_names_take_new_pactl(monkeypatch):
    fake_pactl(monkeypatch, {("get-default-source",): "alsa_input.mic\n", ("get-default-sink",): "alsa_output.spk\n"})
    assert audio_linux._default_names() == ("alsa_input.mic", "alsa_output.spk")


def test_default_names_fall_back_to_info(monkeypatch):
    # старый pactl не знает get-default-*: имена берём из pactl info
    info = "Server Name: pulseaudio\nDefault Source: alsa_input.mic\nDefault Sink: alsa_output.spk\n"
    fake_pactl(monkeypatch, {("info",): info})
    assert audio_linux._default_names() == ("alsa_input.mic", "alsa_output.spk")


def test_without_sound_system_there_is_a_clear_error(monkeypatch):
    fake_pactl(monkeypatch, {("info",): "Server Name: pulseaudio\n"})
    with pytest.raises(audio_linux.AudioError) as caught:
        audio_linux._default_names()
    assert audio_linux.NO_PULSE in str(caught.value)


def test_source_info_reads_index_rate_and_channels(monkeypatch):
    listing = (
        "0\talsa_output.spk.monitor\tPipeWire\ts16le 2ch 48000Hz\tSUSPENDED\n"
        "1\talsa_input.mic\tPipeWire\ts16le 1ch 16000Hz\tRUNNING\n"
    )
    fake_pactl(monkeypatch, {("list", "short", "sources"): listing})
    assert audio_linux._source_info("alsa_input.mic") == (1, 16000, 1)
    assert audio_linux._source_info("alsa_output.spk.monitor") == (0, 48000, 2)


def test_source_info_defaults_when_device_is_unknown(monkeypatch):
    fake_pactl(monkeypatch, {("list", "short", "sources"): ""})
    assert audio_linux._source_info("нет.такого") == (0, audio_linux.SAMPLE_RATE, 1)


def test_loopback_is_the_monitor_of_the_default_sink(monkeypatch):
    fake_pactl(monkeypatch, {
        ("get-default-source",): "alsa_input.mic\n",
        ("get-default-sink",): "alsa_output.spk\n",
        ("list", "short", "sources"): "3\talsa_output.spk.monitor\tPipeWire\ts16le 2ch 48000Hz\tRUNNING\n",
    })
    device = audio_linux.AudioSystem().default_loopback()
    assert device.name == "alsa_output.spk.monitor"  # звук компьютера — монитор динамиков
    assert (device.index, device.rate, device.channels) == (3, 48000, 2)


def test_missing_pactl_is_reported_not_raised_raw(monkeypatch):
    def no_tool(*_args, **_kwargs):
        raise FileNotFoundError("pactl")

    monkeypatch.setattr(subprocess, "run", no_tool)
    with pytest.raises(audio_linux.AudioError) as caught:
        audio_linux._pactl("info")
    assert "pactl" in str(caught.value)


def test_pactl_timeout_is_reported(monkeypatch):
    def slow(*_args, **_kwargs):
        raise subprocess.TimeoutExpired("pactl", 5)

    monkeypatch.setattr(subprocess, "run", slow)
    with pytest.raises(audio_linux.AudioError) as caught:
        audio_linux._pactl("info")
    assert "5 секунд" in str(caught.value)


def test_pactl_keeps_environment_and_sets_c_locale(monkeypatch):
    # затирание окружения оставляло программу без сокета звуковой системы, а без LC_ALL разбор зависел от языка
    seen = {}

    def run(command, **kwargs):
        seen["command"] = command
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setenv("PULSE_SERVER", "unix:/run/user/1000/pulse/native")
    audio_linux._pactl("info")
    assert seen["env"]["LC_ALL"] == "C"
    assert seen["env"]["PULSE_SERVER"].startswith("unix:")
