"""Захват звука: выбирает реализацию под текущую ОС."""

import sys

from govorilka.audio_base import CHUNK_SECONDS, AudioChunk, AudioError, Capture, DeviceInfo, to_mono_16k

if sys.platform == "darwin":
    from govorilka.audio_mac import AudioSystem
elif sys.platform == "win32":
    from govorilka.audio_windows import AudioSystem
else:
    from govorilka.audio_linux import AudioSystem   # Linux: запись недоступна, но всё остальное работает

__all__ = ["CHUNK_SECONDS", "AudioChunk", "AudioError", "AudioSystem", "Capture", "DeviceInfo", "to_mono_16k"]
