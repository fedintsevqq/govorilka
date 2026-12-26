"""Windows-звук: микрофон и loopback, приведение устройства, колбэк PortAudio и пропажа устройства.

pyaudiowpatch на других системах не грузится, поэтому модуль подменяется целиком.
"""

import queue
import sys
import types

import numpy as np
import pytest

# pyaudiowpatch ставится только на Windows: на других системах подставляем заглушку до импорта модуля
if "pyaudiowpatch" not in sys.modules:
    sys.modules["pyaudiowpatch"] = types.SimpleNamespace(paInt16=8, paContinue=0, PyAudio=object)

from govorilka import audio_windows  # noqa: E402 — импорт после заглушки
from govorilka.audio_base import AudioChunk, AudioError  # noqa: E402


@pytest.fixture()
def fake_pyaudio(monkeypatch):
    module = types.SimpleNamespace(paInt16=8, paContinue=0)
    monkeypatch.setitem(sys.modules, "pyaudiowpatch", module)
    monkeypatch.setattr(audio_windows, "pyaudio", module)
    return module


class _PA:
    """PyAudio: что отдаёт про устройства и как открывает поток."""

    def __init__(self, wasapi=None, input_info=None, loopback=None, stream=None, open_error=None):
        self._wasapi = wasapi
        self._input = input_info
        self._loopback = loopback
        self._stream = stream
        self._open_error = open_error
        self.terminated = False

    def get_default_wasapi_device(self, d_out=False):  # noqa: FBT002, ARG002
        if isinstance(self._wasapi, Exception):
            raise self._wasapi
        return self._wasapi

    def get_default_input_device_info(self):
        if isinstance(self._input, Exception):
            raise self._input
        return self._input

    def get_default_wasapi_loopback(self):
        if isinstance(self._loopback, Exception):
            raise self._loopback
        return self._loopback

    def open(self, **_kwargs):
        if self._open_error:
            raise self._open_error
        return self._stream

    def terminate(self):
        self.terminated = True


MIC = {"index": 3, "name": "Микрофон (USB)", "defaultSampleRate": 48000.0, "maxInputChannels": 2}
SPEAKERS = {"index": 7, "name": "Динамики (Realtek)", "defaultSampleRate": 44100.0, "maxInputChannels": 2}


def system(pa):
    instance = audio_windows.AudioSystem.__new__(audio_windows.AudioSystem)
    instance._pa = pa
    return instance


def test_device_values_are_normalised(fake_pyaudio):
    device = audio_windows._to_device({"index": "5", "name": 42, "defaultSampleRate": 16000, "maxInputChannels": 0})
    assert (device.index, device.name, device.rate, device.channels) == (5, "42", 16000, 1)  # каналов не меньше одного


def test_microphone_prefers_wasapi(fake_pyaudio):
    assert system(_PA(wasapi=MIC)).default_mic().index == 3


def test_microphone_falls_back_to_portaudio(fake_pyaudio):
    # без WASAPI (старая Windows) берём устройство PortAudio
    assert system(_PA(wasapi=OSError("нет wasapi"), input_info=MIC)).default_mic().index == 3


def test_missing_microphone_is_explained(fake_pyaudio):
    with pytest.raises(AudioError) as caught:
        system(_PA(wasapi=OSError("нет"), input_info=LookupError("secret-boom-123"))).default_mic()
    assert "Не нашёл микрофон" in str(caught.value) and "secret" not in str(caught.value)


def test_loopback_is_the_speakers(fake_pyaudio):
    device = system(_PA(loopback=SPEAKERS)).default_loopback()
    assert device.name.startswith("Динамики") and device.rate == 44100


def test_missing_loopback_is_explained(fake_pyaudio):
    with pytest.raises(AudioError) as caught:
        system(_PA(loopback=OSError("нет вывода"))).default_loopback()
    assert "loopback" in str(caught.value)


def test_close_terminates_portaudio(fake_pyaudio):
    pa = _PA()
    system(pa).close()
    assert pa.terminated


def test_default_signature_survives_com_errors(fake_pyaudio, monkeypatch):
    # comtypes есть только на Windows: подменяем модуль целиком
    def broken():
        raise RuntimeError("COM не отвечает")

    monkeypatch.setitem(sys.modules, "govorilka.win_devices", types.SimpleNamespace(default_device_ids=broken))
    assert audio_windows.AudioSystem.default_signature() is None  # проверка не роняет запись


def test_open_error_names_the_device(fake_pyaudio):
    from govorilka.audio_base import DeviceInfo

    device = DeviceInfo(index=3, name="Микрофон", rate=48000, channels=2)
    with pytest.raises(AudioError) as caught:
        audio_windows.Capture(_PA(open_error=OSError("занято")), device, queue.Queue())
    assert "Микрофон" in str(caught.value)


def test_callback_puts_audio_into_queue(fake_pyaudio):
    from govorilka.audio_base import DeviceInfo

    class Stream:
        def is_active(self):
            return True

    device = DeviceInfo(index=3, name="Микрофон", rate=16000, channels=2)
    out: queue.Queue[AudioChunk] = queue.Queue()
    capture = audio_windows.Capture(_PA(stream=Stream()), device, out)
    raw = np.zeros(3200, np.int16).tobytes()  # 1600 кадров по 2 канала
    result = capture._callback(raw, 1600, None, None)
    assert result == (None, fake_pyaudio.paContinue)  # поток продолжается
    chunk = out.get_nowait()
    assert chunk.samples.dtype == np.float32 and chunk.samples.size == 1600


def test_callback_never_raises_when_queue_is_full(fake_pyaudio):
    from govorilka.audio_base import DeviceInfo

    class Stream:
        def is_active(self):
            return True

    device = DeviceInfo(index=3, name="Микрофон", rate=16000, channels=1)
    out: queue.Queue[AudioChunk] = queue.Queue(maxsize=1)
    out.put_nowait(AudioChunk(np.zeros(10, np.float32), 0.0))
    capture = audio_windows.Capture(_PA(stream=Stream()), device, out)
    assert capture._callback(b"\x00\x00" * 1600, 1600, None, None) == (None, fake_pyaudio.paContinue)


def test_vanished_device_is_not_alive(fake_pyaudio):
    from govorilka.audio_base import DeviceInfo

    class Stream:
        def is_active(self):
            raise OSError("устройство выдернули")

    device = DeviceInfo(index=3, name="Микрофон", rate=16000, channels=1)
    assert audio_windows.Capture(_PA(stream=Stream()), device, queue.Queue()).is_alive() is False


def test_stop_closes_the_stream_even_after_an_error(fake_pyaudio):
    from govorilka.audio_base import DeviceInfo

    class Stream:
        closed = False

        def stop_stream(self):
            raise OSError("уже остановлен")

        def close(self):
            self.closed = True

    stream = Stream()
    device = DeviceInfo(index=3, name="Микрофон", rate=16000, channels=1)
    audio_windows.Capture(_PA(stream=stream), device, queue.Queue()).stop()
    assert stream.closed
