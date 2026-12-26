"""Прятанье окна от захвата экрана: на отказе Win32 оно логирует код ошибки, а не падает."""

import ctypes
import types

from govorilka.qt import capture_guard


class _FakeFn:
    """Замена ctypes-функции user32: принимает аргументы, запоминает флаг, возвращает заданный ответ."""

    argtypes = None
    restype = None

    def __init__(self, result: bool):
        self.result = result
        self.calls = []

    def __call__(self, *args):
        self.calls.append(getattr(args[1], "value", args[1]) if len(args) > 1 else None)
        return self.result


def test_failed_set_window_display_affinity_logs_code(monkeypatch, caplog):
    # ctypes.GetLastError не существует: старая строка роняла AttributeError вместо предупреждения
    fake = _FakeFn(False)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=types.SimpleNamespace(
        SetWindowDisplayAffinity=fake)), raising=False)
    monkeypatch.setattr(capture_guard, "_last_error", lambda: 87)
    with caplog.at_level("WARNING"):
        assert capture_guard._protect_windows(1, True) == ""
    assert "87" in caplog.text
    # сначала пробуем исключить из захвата, потом — чёрный прямоугольник
    assert fake.calls == [capture_guard.WDA_EXCLUDEFROMCAPTURE, capture_guard.WDA_MONITOR]


def test_excluded_from_capture_wins(monkeypatch):
    fake = _FakeFn(True)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(user32=types.SimpleNamespace(
        SetWindowDisplayAffinity=fake)), raising=False)
    assert capture_guard._protect_windows(1, True) == "hidden"
    assert fake.calls == [capture_guard.WDA_EXCLUDEFROMCAPTURE]


def test_last_error_is_int_without_windows():
    assert isinstance(capture_guard._last_error(), int)


def test_affinity_without_windows_window_is_zero():
    # вне Windows windll нет: значение «не исключено» (0), а не AttributeError из ctypes
    assert capture_guard.affinity(None) == 0
    assert capture_guard.affinity(123) == 0
