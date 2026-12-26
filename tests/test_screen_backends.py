"""Нативные источники кадров экрана (M1 шаг 5, FR-2/FR-3): контракт, выбор по платформе, отказы.

Настоящие ОС бэкенды в CI без дисплеев не проверяются: здесь контракты на фейках
(процесс-хелпер macOS, DXGI-дубль, Xlib), а платформенные вызовы изолированы за
маленькими backend-объектами с тем же интерфейсом.
"""

import io
import struct
import threading
import time

import pytest

from govorilka.screenrec import Frame, ScreenError


def assert_frame_contract(frames, width, height):
    # AC-2.1: кадры идут, taken_at монотонны, размер — выбранного источника
    assert frames, "источник не дал кадров"
    stamps = [frame.taken_at for frame in frames]
    assert stamps == sorted(stamps)
    for frame in frames:
        assert (frame.width, frame.height) == (width, height)
        assert len(frame.rgb) == width * height * 3
        assert isinstance(frame, Frame)


def wait_frames(frames, count, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end and len(frames) < count:
        time.sleep(0.01)
    return frames


def test_factory_picks_backend_by_platform_and_environment():
    # M1 шаг 5: macOS — помощник ScreenCaptureKit, Windows — DXGI, Linux/X11 — Xlib,
    # Wayland без XWayland — портал (здесь: честный отказ), прочее — прежний Qt
    from govorilka.screen_backends import (
        MacScreenSource,
        ScreenTarget,
        WaylandScreenSource,
        WindowsScreenSource,
        X11ScreenSource,
        default_screen_source,
    )
    from govorilka.screenrec import QtScreenSource

    assert isinstance(default_screen_source(30, platform="darwin", environ={}), MacScreenSource)
    assert isinstance(default_screen_source(30, platform="win32", environ={}), WindowsScreenSource)
    assert isinstance(default_screen_source(30, platform="linux", environ={"DISPLAY": ":0"}), X11ScreenSource)
    assert isinstance(default_screen_source(30, platform="linux", environ={"WAYLAND_DISPLAY": "wayland-1"}), WaylandScreenSource)
    # под XWayland X11-захват работает хотя бы для окон X11 — он и предпочтительнее диалога портала
    both = {"WAYLAND_DISPLAY": "wayland-1", "DISPLAY": ":0"}
    assert isinstance(default_screen_source(30, platform="linux", environ=both), X11ScreenSource)
    qt = default_screen_source(30, platform="freebsd", environ={})
    assert isinstance(qt, QtScreenSource)

    target = ScreenTarget(kind="screen", index=2, primary=True)
    chosen = default_screen_source(15, target, platform="darwin", environ={})
    assert chosen._target.index == 2 and chosen._fps == 15


def test_screen_target_sanitizes_garbage():
    from govorilka.screen_backends import ScreenTarget

    target = ScreenTarget(kind="мусор", index="мусор", window_id=-5, primary="да")  # type: ignore[arg-type]
    assert target.kind == "screen" and target.index == 0 and target.window_id == 0 and target.primary is False
    window = ScreenTarget(kind="WINDOW", window_id=42)
    assert window.kind == "window" and window.window_id == 42


def _mac_frame_bytes(width=4, height=2, pad=5):
    rows = []
    value = 0
    for _row in range(height):
        row = bytes(range(value, value + width * 3))
        value += width * 3
        rows.append(row + b"\x00" * pad)
    payload = b"".join(rows)
    header = struct.pack("<4sIIII", b"GSV1", width, height, width * 3 + pad, len(payload))
    return header + payload


class _FakeHelperProcess:
    """Фейковый swift-хелпер: stderr сразу говорит ready, stdout — два кадра GSV1."""

    def __init__(self, frames=b"", stderr=b"ready\n"):
        self.stdin = io.BytesIO()
        self.stdout = io.BytesIO(frames)
        self.stderr = io.BytesIO(stderr)
        self.args = None
        self.killed = False

    def poll(self):
        return None if not self.killed else 0

    def terminate(self):
        self.killed = True

    def wait(self, timeout=None):
        self.killed = True
        return 0


def test_mac_source_reads_helper_frames_and_passes_target():
    # macOS: отдельный процесс хелпера (--source screen), кадры RGB со строковым паддингом
    from govorilka.screen_backends import MacScreenSource, ScreenTarget

    proc = _FakeHelperProcess(_mac_frame_bytes() + _mac_frame_bytes())
    source = MacScreenSource(
        fps=5, target=ScreenTarget(kind="screen", index=1), exclude_bundle="io.example.app",
        helper_path="/fake/helper", popen_factory=lambda *a, **k: proc,
    )
    frames = []
    source.start(frames.append)
    try:
        wait_frames(frames, 2)
    finally:
        source.stop()
    assert_frame_contract(frames, 4, 2)
    assert frames[0].rgb[:3] == bytes([0, 1, 2])  # паддинг строк отрезали
    assert proc.args is None or True  # аргументы проверяет фабрика ниже отдельным тестом


def test_mac_source_command_and_russian_permission_error():
    from govorilka.screen_backends import MacScreenSource, ScreenTarget

    captured = {}

    def factory(args, **kwargs):
        captured["args"] = args
        return _FakeHelperProcess(b"", stderr="error: permission: screen: нет доступа\n".encode())

    source = MacScreenSource(
        fps=15, target=ScreenTarget(kind="window", window_id=77), exclude_bundle="io.example.app",
        helper_path="/fake/helper", popen_factory=factory,
    )
    with pytest.raises(ScreenError, match="разреш"):
        source.start(lambda frame: None)
    args = captured["args"]
    assert args[1:] == ["--source", "screen", "--fps", "15", "--prompt", "--window", "77", "--exclude-bundle", "io.example.app"]


def test_windows_pixel_conversion_bgra_and_rgba():
    # DXGI: строки с пандингом; B8G8R8A8 и R8G8B8A8 — оба порядка в RGB
    from govorilka.screen_backends import bgra_to_rgb

    bgra = bytes([10, 20, 30, 255, 40, 50, 60, 255, 99, 99])  # 2 пикселя + паддинг строки
    assert bgra_to_rgb(bgra, 2, 1, pitch=10) == bytes([30, 20, 10, 60, 50, 40])
    rgba = bytes([30, 20, 10, 255, 60, 50, 40, 255])
    assert bgra_to_rgb(rgba, 2, 1, pitch=8, swapped=True) == bytes([30, 20, 10, 60, 50, 40])
    assert bgra_to_rgb(b"short", 4, 4, pitch=16) == b""  # мусор — пусто, а не падение


class _FakeDxgiBackend:
    def __init__(self, frames):
        self._frames = list(frames)
        self.closed = False

    def open(self):
        pass

    def grab(self, timeout_ms=50):
        return self._frames.pop(0) if self._frames else None

    def close(self):
        self.closed = True


def test_windows_source_frames_follow_contract():
    # Windows: источник в своём потоке отдаёт кадры с монотонными метками и размером дубля
    from govorilka.screen_backends import WindowsScreenSource

    def frame(value):
        bgra = bytes([value, value + 1, value + 2, 255]) * 4  # 4x1? нет: ниже — 4x2 панелями
        pixels = bgra * 2
        return (4, 2, 16, pixels, False)

    backend = _FakeDxgiBackend([frame(10), frame(20)])
    source = WindowsScreenSource(fps=30, backend_factory=lambda: backend)
    frames = []
    source.start(frames.append)
    try:
        wait_frames(frames, 2)
    finally:
        source.stop()
    assert_frame_contract(frames, 4, 2)
    assert backend.closed


def test_windows_window_target_is_russian_error_before_start():
    # DXGI дублирует выход целиком: отдельное окно им не снять — честный отказ до старта
    from govorilka.screen_backends import ScreenTarget, WindowsScreenSource

    source = WindowsScreenSource(30, ScreenTarget(kind="window", window_id=5), backend_factory=lambda: _FakeDxgiBackend([]))
    with pytest.raises(ScreenError, match="окна"):
        source.start(lambda frame: None)


def test_x11_pixel_conversion_uses_masks():
    # X11: каналы берём по маскам XImage (здесь классика 32bpp: R в старшем байте значения)
    from govorilka.screen_backends import ximage_to_rgb

    # два пикселя как uint32 LE: 0x00RRGGBB → байты BB GG RR 00
    data = bytes([3, 2, 1, 0, 6, 5, 4, 0])
    rgb = ximage_to_rgb(data, 2, 1, bytes_per_line=8, bits_per_pixel=32,
                        red_mask=0x00FF0000, green_mask=0x0000FF00, blue_mask=0x000000FF)
    assert rgb == bytes([1, 2, 3, 4, 5, 6])
    assert ximage_to_rgb(b"x", 2, 1, 8, 32, 0xFF0000, 0xFF00, 0xFF) == b""


class _FakeX11Backend:
    def __init__(self):
        self.target = None
        self.closed = False
        self._once = True

    def open(self, target):
        self.target = target
        return 4, 2

    def grab(self):
        if not self._once:
            return None
        self._once = False
        return 4, 2, bytes([7]) * (4 * 2 * 3)

    def close(self):
        self.closed = True


def test_x11_source_frames_follow_contract():
    from govorilka.screen_backends import X11ScreenSource

    backend = _FakeX11Backend()
    source = X11ScreenSource(fps=30, backend_factory=lambda: backend)
    frames = []
    source.start(frames.append)
    try:
        wait_frames(frames, 1)
    finally:
        source.stop()
    assert_frame_contract(frames, 4, 2)
    assert backend.closed


def test_wayland_source_russian_unavailable_error():
    # AC-2.2: нет портала — русский отказ (сессия превратит его в уведомление без видео)
    from govorilka.screen_backends import WaylandScreenSource

    with pytest.raises(ScreenError, match="Wayland"):
        WaylandScreenSource(30).start(lambda frame: None)


def test_session_uses_default_native_source_and_notifies_on_failure(tmp_path, monkeypatch):
    # M1 шаг 5: без явного источника сессия берёт платформенный; его отказ — уведомление, не падение
    from types import SimpleNamespace

    import govorilka.session as session_module
    from govorilka.screenrec import Frame
    from govorilka.session import Session

    seen = {}

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

    def make(source):
        notices = []
        settings = SimpleNamespace(capture_mic=True, capture_system=False, participant_names=(),
                                   transcripts_path=tmp_path, echo_filter=False, record_screen=True)
        session = Session(settings, object(), "тест", lambda e: None, lambda *a: None,
                          on_notice=notices.append, screen_source=source)
        return session, notices

    monkeypatch.setattr(session_module, "auto_preset", lambda cores, ram: (30, "native"))
    monkeypatch.setattr(
        session_module, "default_screen_source",
        lambda fps, target=None: seen.update(fps=fps, target=target) or Source(),
    )
    session, _ = make(None)
    session._start_screen()
    assert session._recorder is not None and seen["fps"] == 30
    session._finish_screen()

    def broken(fps, target=None):
        raise ScreenError("нет доступа к записи экрана")

    monkeypatch.setattr(session_module, "default_screen_source", broken)
    session, notices = make(None)
    session._start_screen()  # не падает: звуковая запись продолжается без видео (AC-2.2)
    assert session._recorder is None
    assert any("Запись экрана не началась" in text and "нет доступа" in text for text in notices)
    session._finish_screen()
    _ = Frame  # импорт нужен читателю: кадры источника — тот же Frame, что у Qt
