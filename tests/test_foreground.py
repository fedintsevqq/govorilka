"""Вывод своего окна на передний план в Windows.

Windows защищает от «кражи фокуса», поэтому важен каждый шаг: восстановить свёрнутое окно,
подключиться к очереди ввода чужого окна и обязательно отключиться обратно.
"""

import types

import pytest

from govorilka.qt import foreground


class FakeUser32:
    def __init__(self, foreground=0, threads=None, attach_ok=1, set_ok=1):
        self.foreground = foreground
        self.threads = threads or {}
        self.attach_ok = attach_ok
        self.set_ok = set_ok
        self.calls = []

    def IsIconic(self, hwnd):  # noqa: N802
        return self.threads.get("iconic", False)

    def ShowWindow(self, hwnd, command):  # noqa: N802
        self.calls.append(("show", hwnd, command))

    def GetForegroundWindow(self):  # noqa: N802
        return self.foreground

    def GetWindowThreadProcessId(self, hwnd, out):  # noqa: N802 — noqa: ARG002
        return self.threads.get(hwnd, 0)

    def AttachThreadInput(self, ours, theirs, attach):  # noqa: N802
        self.calls.append(("attach" if attach else "detach", ours, theirs))
        return self.attach_ok

    def BringWindowToTop(self, hwnd):  # noqa: N802
        self.calls.append(("bring", hwnd))
        return 1

    def SetForegroundWindow(self, hwnd):  # noqa: N802
        self.calls.append(("foreground", hwnd))
        return self.set_ok

    def AllowSetForegroundWindow(self, pid):  # noqa: N802
        self.calls.append(("allow", pid))
        return 1


@pytest.fixture()
def windows(monkeypatch):
    def install(user32=None, kernel=None):
        window = user32 or FakeUser32()
        windll = types.SimpleNamespace(
            user32=window,
            kernel32=kernel or types.SimpleNamespace(GetCurrentThreadId=lambda: 700),
        )
        monkeypatch.setattr(foreground.ctypes, "windll", windll, raising=False)
        monkeypatch.setattr(foreground.sys, "platform", "win32")
        return window

    return install


def test_other_systems_do_nothing(monkeypatch):
    monkeypatch.setattr(foreground.sys, "platform", "linux")
    assert foreground.bring_to_front(123) is False


def test_without_a_window_handle_nothing_happens(windows):
    window = windows()
    assert foreground.bring_to_front(0) is False
    assert window.calls == []


def test_window_already_in_front_is_left_alone(windows):
    window = windows(FakeUser32(foreground=123))
    assert foreground.bring_to_front(123) is True
    assert window.calls == []  # ничего не дёргаем: окно и так впереди


def test_minimised_window_is_restored(windows):
    window = windows(FakeUser32(foreground=123, threads={"iconic": True}))
    assert foreground.bring_to_front(123) is True
    assert ("show", 123, foreground.SW_RESTORE) in window.calls


def test_foreground_is_stolen_through_the_front_window_queue(windows):
    # без подключения к очереди ввода Windows только мигает кнопкой на панели задач
    window = windows(FakeUser32(foreground=555, threads={555: 900}))
    assert foreground.bring_to_front(123) is True
    assert window.calls == [
        ("attach", 700, 900),
        ("bring", 123),
        ("foreground", 123),
        ("detach", 700, 900),
    ]


def test_queue_is_released_even_when_windows_refuses(windows):
    window = windows(FakeUser32(foreground=555, threads={555: 900}, set_ok=0))
    assert foreground.bring_to_front(123) is False
    assert ("detach", 700, 900) in window.calls  # иначе чужая программа осталась бы без ввода


def test_same_thread_and_empty_foreground_need_no_queue(windows):
    window = windows(FakeUser32(foreground=555, threads={555: 700}))
    assert foreground.bring_to_front(123) is True
    assert [call[0] for call in window.calls] == ["bring", "foreground"]

    window = windows(FakeUser32(foreground=0))
    assert foreground.bring_to_front(123) is True
    assert [call[0] for call in window.calls] == ["bring", "foreground"]


def test_failed_attach_still_tries_to_show_the_window(windows):
    window = windows(FakeUser32(foreground=555, threads={555: 900}, attach_ok=0))
    assert foreground.bring_to_front(123) is True
    assert [call[0] for call in window.calls] == ["attach", "bring", "foreground"]  # и отключаться не от чего


def test_browser_is_allowed_to_come_forward(windows):
    window = windows()
    foreground.allow_foreground_handoff()
    assert window.calls == [("allow", foreground.ASFW_ANY)]


def test_handoff_is_windows_only(monkeypatch):
    calls = []
    monkeypatch.setattr(foreground.ctypes, "windll", types.SimpleNamespace(
        user32=types.SimpleNamespace(AllowSetForegroundWindow=lambda pid: calls.append(pid))
    ), raising=False)
    monkeypatch.setattr(foreground.sys, "platform", "darwin")
    foreground.allow_foreground_handoff()
    assert calls == []
