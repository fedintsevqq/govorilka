"""Нативные источники кадров экрана за интерфейсом фазы 1 (M1 шаг 5, FR-2).

Главный модуль `screenrec` определяет контракт (`ScreenSource`/`Frame`) и рекордер —
здесь только то, что снимает экран настоящими средствами ОС:

- macOS — Swift-хелпер `mac/audiotap.swift` в режиме `--source screen`: ScreenCaptureKit
  гонит кадры в stdout простым бинарным протоколом (заголовок GSV1 + RGB), stderr строчками
  говорит ready/error. Отдельный процесс — как системный звук: помощник уже в сборке.
- Windows — DXGI Desktop Duplication через маленькую обёртку над mss (готовый путь
  поверх DXGI: свои COM-таблицы без возможности проверить на живой Windows ломались бы
  только на машине человека). Окно приложения прячет `capture_guard` (WDA_EXCLUDEFROMCAPTURE).
- Linux/X11 — XGetImage через ctypes/libX11 (новой зависимости не надо: libX11 уже
  используется горячими клавишами). Окно приложения на X11 спрятать нечем — ограничение.
- Linux/Wayland — PipeWire-портал: системный диалог на каждый старт по спеке норма,
  но сам портал — последний кусок шага; пока среда честно отвечает русской недоступностью
  (AC-2.2), а под XWayland фабрика выбирает X11.

Недоступность любого бэкенда — `ScreenError` по-русски: сессия превращает её в уведомление
и продолжает звуковую запись без видео, разговор не страдает.
"""

from __future__ import annotations

import contextlib
import logging
import os
import struct
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from govorilka.screenrec import DEFAULT_FPS, Frame, QtScreenSource, ScreenError, sanitize_fps

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping

log = logging.getLogger(__name__)


def _int_or(value: object, default: int = 0) -> int:
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (OverflowError, TypeError, ValueError):
        return default


@dataclass(frozen=True)
class ScreenTarget:
    """Что именно писать: экран по индексу платформы или окно по платформенному id.

    Пикер шага 4 отдаёт экран (индекс в списке Qt, primary — главный ли он);
    окна приложений перечислят нативные списки следующих шагов — интерфейс уже готов.
    """

    kind: str = "screen"  # screen | window
    index: int = 0
    window_id: int = 0
    primary: bool = False

    def __post_init__(self) -> None:
        kind = str(self.kind).strip().lower() if isinstance(self.kind, str) else ""
        object.__setattr__(self, "kind", kind if kind in ("screen", "window") else "screen")
        object.__setattr__(self, "index", max(0, _int_or(self.index)))
        object.__setattr__(self, "window_id", max(0, _int_or(self.window_id)))
        object.__setattr__(self, "primary", self.primary is True)


def _target_or_default(target: object) -> ScreenTarget:
    return target if isinstance(target, ScreenTarget) else ScreenTarget()


def default_screen_source(
    fps: object = DEFAULT_FPS,
    target: object = None,
    *,
    platform: str | None = None,
    environ: Mapping[str, str] | None = None,
) -> object:
    """Платформенный источник кадров (M1 шаг 5): выбор среды — версия только здесь.

    Linux: Wayland без DISPLAY — портал; с DISPLAY (X11 или XWayland) — Xlib-захват,
    он не требует диалога на каждый старт. Неизвестная платформа — прежний Qt-источник фазы 1.
    """
    plat = platform or sys.platform
    env: Mapping[str, str] = os.environ if environ is None else environ
    chosen = _target_or_default(target)
    rate = sanitize_fps(fps)
    if plat == "darwin":
        return MacScreenSource(fps=rate, target=chosen)
    if plat == "win32":
        return WindowsScreenSource(fps=rate, target=chosen)
    if plat.startswith("linux"):
        if env.get("DISPLAY"):
            return X11ScreenSource(fps=rate, target=chosen)
        if env.get("WAYLAND_DISPLAY"):
            return WaylandScreenSource(fps=rate, target=chosen)
        return QtScreenSource(fps=rate)
    return QtScreenSource(fps=rate)


def _pace(fps: int, tick: float) -> float:
    """Следующий тик темпа источника; отстали сильно (сон/смена монитора) — не навёрстываем залпом."""
    now = time.monotonic()
    nxt = tick + 1.0 / max(1, fps)
    return now if nxt < now - 1.0 else nxt


MAC_FRAME_MAGIC = b"GSV1"
_MAC_HEADER = struct.Struct("<4sIIII")  # magic, width, height, stride, payload length


def read_exact(stream: object, size: int) -> bytes:
    """Ровно size байт из потока хелпера или пусто на EOF посреди кадра (кадр битый — пропускаем)."""
    chunks = []
    left = size
    while left > 0:
        try:
            chunk = stream.read(left)  # type: ignore[attr-defined]
        except (OSError, ValueError):
            return b""
        if not chunk:
            return b""
        chunks.append(bytes(chunk))
        left -= len(chunk)
    return b"".join(chunks)


def strip_stride(payload: bytes, width: int, height: int, stride: int) -> bytes:
    """RGB со строковым паддингом → плотный_RGB24 (контракт Frame)."""
    row = width * 3
    if stride == row:
        return payload[: row * height]
    if stride < row or len(payload) < stride * height:
        return b""
    return b"".join(payload[y * stride : y * stride + row] for y in range(height))


class MacScreenSource:
    """macOS: кадры ScreenCaptureKit из Swift-хелпера (`--source screen`), тот же процесс, что звук.

    Протокол stdout: заголовки GSV1 + RGB24 (stride может быть с паддингом). stderr:
    «ready» — поток пошёл, «error: …» — отказ (permission мапим в русское про настройки).
    """

    READY_TIMEOUT_S = 10.0

    def __init__(
        self,
        fps: object = DEFAULT_FPS,
        target: object = None,
        *,
        helper_path: object = None,
        exclude_bundle: str | None = None,
        popen_factory: Callable[..., object] | None = None,
    ) -> None:
        self._fps = sanitize_fps(fps)
        self._target = _target_or_default(target)
        self._helper_path = helper_path
        self._exclude_bundle = exclude_bundle
        self._popen = popen_factory or subprocess.Popen
        self._proc: object = None
        self._threads: list[threading.Thread] = []
        self._ready = threading.Event()
        self._failed = threading.Event()
        self._error = ""

    def _command(self) -> list[str]:
        helper = self._helper_path
        bundle = self._exclude_bundle
        if helper is None or bundle is None:
            from govorilka.config import AUDIOTAP_PATH, BUNDLE_ID

            helper = AUDIOTAP_PATH if helper is None else helper
            bundle = BUNDLE_ID if bundle is None else bundle
        args = [str(helper), "--source", "screen", "--fps", str(self._fps), "--prompt"]
        if self._target.kind == "window" and self._target.window_id:
            args += ["--window", str(self._target.window_id)]
        elif self._target.index:
            args += ["--display-index", str(self._target.index)]
        if bundle:
            args += ["--exclude-bundle", str(bundle)]
        return args

    def start(self, on_frame: Callable[[Frame], None]) -> None:
        if self._proc is not None and self._proc.poll() is None:  # type: ignore[attr-defined]
            return
        self._ready.clear()
        self._failed.clear()
        self._error = ""
        args = self._command()
        try:
            proc = self._popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as exc:
            log.warning("Не запустил помощник записи экрана %s: %s", args[0], exc)
            raise ScreenError(f"Не нашёл помощник записи экрана: {args[0]}") from exc
        self._proc = proc
        self._threads = [
            threading.Thread(target=self._read_frames, args=(proc, on_frame), name="screen-mac", daemon=True),
            threading.Thread(target=self._read_stderr, args=(proc,), name="screen-mac-log", daemon=True),
        ]
        for thread in self._threads:
            thread.start()
        deadline = time.monotonic() + self.READY_TIMEOUT_S
        while time.monotonic() < deadline and not self._ready.is_set() and not self._failed.is_set():
            if proc.poll() is not None:
                break
            self._ready.wait(0.05)
        if self._failed.is_set() or not self._ready.is_set():
            message = self._error or "Помощник записи экрана не ответил вовремя"
            self.stop()
            raise ScreenError(message)

    def _read_stderr(self, proc: object) -> None:
        try:
            for raw in proc.stderr:  # type: ignore[attr-defined]
                line = raw.decode("utf-8", "replace").strip() if isinstance(raw, (bytes, bytearray)) else str(raw).strip()
                if not line:
                    continue
                if line == "ready":
                    self._ready.set()
                elif line.startswith("error:"):
                    log.warning("Помощник записи экрана: %s", line)
                    detail = line[len("error:") :].strip()
                    self._error = (
                        "Нет доступа к записи экрана — разрешите запись экрана в настройках системы"
                        if "permission" in detail.lower()
                        else f"Помощник записи экрана сообщил об ошибке: {detail}"
                    )
                    self._failed.set()
                    self._ready.set()  # разбудить start(): он увидит _failed и честно откажет
                else:
                    log.warning("Помощник записи экрана: %s", line)
        except (OSError, ValueError):
            pass
        if self._failed.is_set():
            self._ready.set()  # start() уже ждёт: увидит отказ, а не повиснет до таймаута

    def _read_frames(self, proc: object, on_frame: Callable[[Frame], None]) -> None:
        stdout = proc.stdout  # type: ignore[attr-defined]
        while True:
            header = read_exact(stdout, _MAC_HEADER.size)
            if len(header) < _MAC_HEADER.size:
                return
            magic, width, height, stride, length = _MAC_HEADER.unpack(header)
            if magic != MAC_FRAME_MAGIC or width <= 0 or height <= 0 or length <= 0 or length > 64 * 1024 * 1024:
                log.warning("Битый заголовок кадра от помощника записи экрана")
                return
            payload = read_exact(stdout, length)
            if len(payload) < length:
                return
            rgb = strip_stride(payload, width, height, stride)
            if len(rgb) != width * height * 3:
                continue
            try:
                on_frame(Frame(rgb=rgb, width=width, height=height, taken_at=time.monotonic()))
            except Exception:  # noqa: BLE001 — кадры не должны ронять поток чтения
                log.exception("Не принял кадр экрана от помощника")

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        threads, self._threads = self._threads, []
        if proc is not None:
            with contextlib.suppress(Exception):
                if proc.stdin is not None:
                    proc.stdin.close()
            with contextlib.suppress(Exception):
                if proc.poll() is None:
                    proc.terminate()
            with contextlib.suppress(Exception):
                proc.wait(timeout=2)
        for thread in threads:
            if thread is not threading.current_thread():
                thread.join(timeout=2)


def bgra_to_rgb(data: object, width: object, height: object, pitch: object, *, swapped: bool = False) -> bytes:
    """Пиксели DXGI (BGRA по умолчанию, RGBA — swapped) со строковым шагом → плотный RGB24.

    Мусор в размерах/длине — пусто: рекордер такой кадр просто не получит.
    """
    w, h, step = _int_or(width), _int_or(height), _int_or(pitch)
    if w <= 0 or h <= 0 or step < w * 4 or not isinstance(data, (bytes, bytearray, memoryview)):
        return b""
    raw = bytes(data)
    if len(raw) < step * (h - 1) + w * 4:
        return b""
    first, second, third = (0, 1, 2) if swapped else (2, 1, 0)
    out = bytearray(w * h * 3)
    for row in range(h):
        base = row * step
        dst = row * w * 3
        stop = base + w * 4
        out[dst : dst + w * 3 : 3] = raw[base + first : stop : 4]
        out[dst + 1 : dst + w * 3 : 3] = raw[base + second : stop : 4]
        out[dst + 2 : dst + w * 3 : 3] = raw[base + third : stop : 4]
    return bytes(out)


class _DxgiBackend:
    """Настоящий DXGI-путь Windows через mss (Desktop Duplication внутри пакета).

    Обёртка тонкая: open() проверяет, что захват вообще поднимается, grab() отдаёт
    (width, height, pitch, bgra, swapped), close() отпускает контекст в том же потоке.
    """

    def __init__(self, target: ScreenTarget) -> None:
        self._target = target
        self._sct: object = None

    def open(self) -> None:
        try:
            import mss
        except ImportError as exc:
            raise ScreenError("Не нашлась библиотека захвата экрана для Windows") from exc
        try:
            self._sct = mss.mss()
            monitors = self._sct.monitors  # type: ignore[attr-defined]
        except Exception as exc:  # noqa: BLE001 — драйвер/DXGI могут отказать по-своему
            log.warning("Не поднял DXGI-захват: %s", exc)
            raise ScreenError("Не удалось получить доступ к экрану: проверьте разрешение на запись экрана") from exc
        index = self._target.index + 1  # monitors[0] — все мониторы сразу, [1] — первый экран
        if index >= len(monitors):
            self.close()
            raise ScreenError("Не нашёл выбранный экран для записи")

    def grab(self, timeout_ms: int = 50) -> tuple[int, int, int, bytes, bool] | None:
        monitors = self._sct.monitors  # type: ignore[attr-defined]
        monitor = monitors[self._target.index + 1] if self._target.index + 1 < len(monitors) else monitors[1]
        try:
            shot = self._sct.grab(monitor)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 — один кадр не удался: следующий снимем
            log.exception("Не снял кадр через DXGI")
            return None
        return shot.width, shot.height, shot.width * 4, bytes(shot.bgra), False

    def close(self) -> None:
        sct, self._sct = self._sct, None
        if sct is not None:
            with contextlib.suppress(Exception):
                sct.close()  # type: ignore[attr-defined]


class WindowsScreenSource:
    """Windows: DXGI Desktop Duplication в своём потоке (фоновый захват не тормозит GUI)."""

    READY_TIMEOUT_S = 5.0

    def __init__(
        self,
        fps: object = DEFAULT_FPS,
        target: object = None,
        *,
        backend_factory: Callable[[], object] | None = None,
    ) -> None:
        self._fps = sanitize_fps(fps)
        self._target = _target_or_default(target)
        self._backend_factory = backend_factory
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._failed = threading.Event()
        self._error = ""
        self._thread: threading.Thread | None = None

    def start(self, on_frame: Callable[[Frame], None]) -> None:
        if self._target.kind == "window":
            raise ScreenError("Запись отдельного окна на Windows пока не поддерживается: выберите экран целиком")
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._ready.clear()
        self._failed.clear()
        self._error = ""
        self._thread = threading.Thread(target=self._run, args=(on_frame,), name="screen-windows", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + self.READY_TIMEOUT_S
        while time.monotonic() < deadline and not self._ready.is_set() and not self._failed.is_set():
            self._ready.wait(0.05)
        if self._failed.is_set() or not self._ready.is_set():
            message = self._error or "Захват экрана не ответил вовремя"
            self.stop()
            raise ScreenError(message)

    def _run(self, on_frame: Callable[[Frame], None]) -> None:
        backend: object = None
        try:
            backend = self._backend_factory() if self._backend_factory else _DxgiBackend(self._target)
            backend.open()  # type: ignore[attr-defined]
            self._ready.set()
            tick = time.monotonic()
            while not self._stop.is_set():
                item = backend.grab(50)  # type: ignore[attr-defined]
                if item:
                    width, height, pitch, pixels, swapped = item
                    rgb = bgra_to_rgb(pixels, width, height, pitch, swapped=swapped)
                    if len(rgb) == _int_or(width) * _int_or(height) * 3 and rgb:
                        try:
                            on_frame(Frame(rgb=rgb, width=_int_or(width), height=_int_or(height), taken_at=time.monotonic()))
                        except Exception:  # noqa: BLE001 — приёмник кадра не должен ронять захват
                            log.exception("Не принял кадр экрана (Windows)")
                tick = _pace(self._fps, tick)
                self._stop.wait(max(0.0, tick - time.monotonic()))
        except ScreenError as exc:
            self._error = str(exc)
            self._failed.set()
        except Exception:  # noqa: BLE001 — COM/DXGI ошибки сюда, человеку — русский отказ
            log.exception("Захват экрана Windows не поднялся")
            self._error = "Не удалось получить доступ к экрану: подробности в журнале govorilka.log"
            self._failed.set()
        finally:
            if backend is not None:
                with contextlib.suppress(Exception):
                    backend.close()  # type: ignore[attr-defined]
            self._ready.set()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)


def ximage_to_rgb(
    data: object,
    width: object,
    height: object,
    bytes_per_line: object,
    bits_per_pixel: object,
    red_mask: object,
    green_mask: object,
    blue_mask: object,
) -> bytes:
    """XImage (ZPixmap) по маскам каналов → плотный RGB24; мусор — пусто.

    Частый случай 32bpp ускоряет numpy (он уже зависимость приложения), редкие форматы —
    чистый цикл по маскам: медленно, зато без сюрпризов.
    """
    w, h = _int_or(width), _int_or(height)
    bpl, bpp = _int_or(bytes_per_line), _int_or(bits_per_pixel)
    masks = (_int_or(red_mask), _int_or(green_mask), _int_or(blue_mask))
    if w <= 0 or h <= 0 or bpp not in (24, 32) or bpl < w * (bpp // 8) or not all(masks):
        return b""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return b""
    raw = bytes(data)
    if len(raw) < bpl * (h - 1) + w * (bpp // 8):
        return b""
    if bpp == 32:
        try:
            import numpy as np

            pixels = np.frombuffer(raw, dtype="<u4", count=(bpl // 4) * h).reshape(h, bpl // 4)[:, :w]
            channels = []
            for mask in masks:
                shift = (mask & -mask).bit_length() - 1
                channels.append(((pixels >> shift) & 0xFF).astype(np.uint8))
            return np.stack(channels, axis=-1).tobytes()
        except Exception:  # noqa: BLE001 — numpy форму не принял: упадём в цикл ниже
            log.debug("numpy-конверсия XImage не пошла, беру цикл по маскам", exc_info=True)
    out = bytearray(w * h * 3)
    bytes_pp = bpp // 8
    for y in range(h):
        for x in range(w):
            base = y * bpl + x * bytes_pp
            value = int.from_bytes(raw[base : base + bytes_pp], "little")
            dst = (y * w + x) * 3
            for channel, mask in enumerate(masks):
                bits = mask.bit_length()
                shift = (mask & -mask).bit_length() - 1
                component = (value & mask) >> shift
                top = (1 << bits) - 1
                out[dst + channel] = (component * 255) // top if top else 0
    return bytes(out)


class _X11Backend:
    """libX11 через ctypes: XGetImage корня (или окна) в RGB через маски XImage."""

    def __init__(self, target: ScreenTarget, display_name: str | None = None) -> None:
        self._target = target
        self._display_name = display_name
        self._x11: object = None
        self._display: object = None
        self._drawable: int = 0
        self._size = (0, 0)

    def open(self, target: object = None) -> tuple[int, int]:
        if isinstance(target, ScreenTarget):
            self._target = target
        import ctypes
        import ctypes.util

        name = ctypes.util.find_library("X11") or "libX11.so.6"
        try:
            x11 = ctypes.CDLL(name)
        except OSError as exc:
            log.warning("Не загрузил libX11: %s", exc)
            raise ScreenError("Не нашлась системная библиотека X11 для записи экрана") from exc
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XRootWindow.restype = ctypes.c_ulong
        x11.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        display = self._display_name or os.environ.get("DISPLAY") or None
        handle = x11.XOpenDisplay(display.encode("utf-8") if display else None)
        if not handle:
            raise ScreenError("Не нашёл дисплей X11 для записи экрана")
        self._x11, self._display = x11, handle
        screen_no = 0
        if display and "." in display:
            screen_no = max(0, _int_or(display.rsplit(".", 1)[-1]))
        root = x11.XRootWindow(handle, screen_no)
        self._drawable = int(self._target.window_id) if self._target.kind == "window" and self._target.window_id else int(root)
        x11.XGetGeometry.restype = ctypes.c_int
        x11.XGetGeometry.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_uint), ctypes.POINTER(ctypes.c_uint),
        ]
        root_ret, x, y = ctypes.c_ulong(0), ctypes.c_int(0), ctypes.c_int(0)
        width, height, border, depth = ctypes.c_uint(0), ctypes.c_uint(0), ctypes.c_uint(0), ctypes.c_uint(0)
        if not x11.XGetGeometry(handle, self._drawable, ctypes.byref(root_ret), ctypes.byref(x), ctypes.byref(y),
                                ctypes.byref(width), ctypes.byref(height), ctypes.byref(border), ctypes.byref(depth)):
            self.close()
            raise ScreenError("Не смог узнать размер экрана для записи")
        self._size = (int(width.value), int(height.value))
        return self._size

    def grab(self) -> tuple[int, int, bytes] | None:
        import ctypes

        class XImage(ctypes.Structure):
            _fields_ = [
                ("width", ctypes.c_int), ("height", ctypes.c_int), ("xoffset", ctypes.c_int),
                ("format", ctypes.c_int), ("data", ctypes.c_void_p), ("obdata", ctypes.c_ulong),
                ("byte_order", ctypes.c_int), ("bitmap_unit", ctypes.c_int), ("bitmap_bit_order", ctypes.c_int),
                ("bitmap_pad", ctypes.c_int), ("depth", ctypes.c_int), ("bytes_per_line", ctypes.c_int),
                ("bits_per_pixel", ctypes.c_int), ("red_mask", ctypes.c_ulong), ("green_mask", ctypes.c_ulong),
                ("blue_mask", ctypes.c_ulong), ("xblackpixel", ctypes.c_ulong), ("xwhitepixel", ctypes.c_ulong),
            ]

        x11 = self._x11
        x11.XGetImage.restype = ctypes.c_void_p
        x11.XGetImage.argtypes = [
            ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint,
            ctypes.c_ulong, ctypes.c_int,
        ]
        x11.XDestroyImage.argtypes = [ctypes.c_void_p]
        width, height = self._size
        if width <= 0 or height <= 0:
            return None
        image_ptr = x11.XGetImage(self._display, self._drawable, 0, 0, width, height, ctypes.c_ulong(-1).value, 2)  # ZPixmap
        if not image_ptr:
            return None
        try:
            image = ctypes.cast(image_ptr, ctypes.POINTER(XImage)).contents
            raw = ctypes.string_at(image.data, image.bytes_per_line * image.height)
            rgb = ximage_to_rgb(raw, image.width, image.height, image.bytes_per_line, image.bits_per_pixel,
                                image.red_mask, image.green_mask, image.blue_mask)
        finally:
            with contextlib.suppress(Exception):
                x11.XDestroyImage(image_ptr)
        if len(rgb) != image.width * image.height * 3:
            return None
        return image.width, image.height, rgb

    def close(self) -> None:
        x11, display = self._x11, self._display
        self._x11 = self._display = None
        if x11 is not None and display:
            with contextlib.suppress(Exception):
                x11.XCloseDisplay(display)


class X11ScreenSource:
    """Linux/X11: захват в своём потоке тем же темпом, что рекордер ожидает от источников."""

    READY_TIMEOUT_S = 5.0

    def __init__(
        self,
        fps: object = DEFAULT_FPS,
        target: object = None,
        *,
        backend_factory: Callable[[], object] | None = None,
        display_name: str | None = None,
    ) -> None:
        self._fps = sanitize_fps(fps)
        self._target = _target_or_default(target)
        self._backend_factory = backend_factory
        self._display_name = display_name
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._failed = threading.Event()
        self._error = ""
        self._thread: threading.Thread | None = None

    def start(self, on_frame: Callable[[Frame], None]) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._ready.clear()
        self._failed.clear()
        self._error = ""
        self._thread = threading.Thread(target=self._run, args=(on_frame,), name="screen-x11", daemon=True)
        self._thread.start()
        deadline = time.monotonic() + self.READY_TIMEOUT_S
        while time.monotonic() < deadline and not self._ready.is_set() and not self._failed.is_set():
            self._ready.wait(0.05)
        if self._failed.is_set() or not self._ready.is_set():
            message = self._error or "Захват экрана X11 не ответил вовремя"
            self.stop()
            raise ScreenError(message)

    def _run(self, on_frame: Callable[[Frame], None]) -> None:
        backend: object = None
        try:
            backend = self._backend_factory() if self._backend_factory else _X11Backend(self._target, self._display_name)
            backend.open(self._target)  # type: ignore[attr-defined]
            self._ready.set()
            tick = time.monotonic()
            while not self._stop.is_set():
                item = backend.grab()  # type: ignore[attr-defined]
                if item:
                    width, height, rgb = item
                    if len(rgb) == _int_or(width) * _int_or(height) * 3 and rgb:
                        try:
                            on_frame(Frame(rgb=bytes(rgb), width=_int_or(width), height=_int_or(height), taken_at=time.monotonic()))
                        except Exception:  # noqa: BLE001 — приёмник кадра не должен ронять захват
                            log.exception("Не принял кадр экрана (X11)")
                tick = _pace(self._fps, tick)
                self._stop.wait(max(0.0, tick - time.monotonic()))
        except ScreenError as exc:
            self._error = str(exc)
            self._failed.set()
        except Exception:  # noqa: BLE001 — Xlib может отказать неожиданно, человеку — русский отказ
            log.exception("Захват экрана X11 не поднялся")
            self._error = "Не удалось получить доступ к экрану X11: подробности в журнале govorilka.log"
            self._failed.set()
        finally:
            if backend is not None:
                with contextlib.suppress(Exception):
                    backend.close()  # type: ignore[attr-defined]
            self._ready.set()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=3)


class WaylandScreenSource:
    """Linux/Wayland: PipeWire-портал покажет системный диалог на каждый старт (спека FR-2).

    Сам портал — последний кусок шага 5: до него здесь честная недоступность по-русски
    (AC-2.2), а фабрика под XWayland выбирает X11. Запись звука при этом не страдает.
    """

    def __init__(self, fps: object = DEFAULT_FPS, target: object = None) -> None:
        self._fps = sanitize_fps(fps)
        self._target = _target_or_default(target)

    def start(self, on_frame: Callable[[Frame], None]) -> None:
        raise ScreenError(
            "Запись экрана в среде Wayland пока недоступна: нужен диалог системы на захват экрана. "
            "Звуковая запись продолжится без видео"
        )

    def stop(self) -> None:
        pass
