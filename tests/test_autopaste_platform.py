"""Системные вызовы автовставки: заголовок окна, поиск поля ввода, нажатие клавиш.

Windows- и macOS-вызовы подменяются: проверяем, что именно Говорилка делает в системе, не трогая её.
"""

import sys
import types
from collections import namedtuple

import pytest

from govorilka import mac_ax
from govorilka.qt import autopaste


class FakeUser32:
    def __init__(self, title="", foreground=111, threads=None, set_foreground=1):
        self.window_title = title
        self.foreground = foreground
        self.threads = threads or {}
        self.set_foreground = set_foreground
        self.keys = []
        self.calls = []

    def GetForegroundWindow(self):  # noqa: N802 — имена как в Windows API
        return self.foreground

    def GetWindowTextLengthW(self, hwnd):  # noqa: N802
        return len(self.window_title)

    def GetWindowTextW(self, hwnd, buffer, size):  # noqa: N802
        buffer[0:len(self.window_title)] = self.window_title
        return len(self.window_title)

    def keybd_event(self, key, scan, flags, extra):  # noqa: N802
        self.keys.append((key, flags))

    # ---------- вывод окна вперёд ----------

    def IsIconic(self, hwnd):  # noqa: N802
        return bool(self.threads.get("iconic", False))

    def ShowWindow(self, hwnd, command):  # noqa: N802
        self.calls.append(("show", hwnd, command))

    def GetWindowThreadProcessId(self, hwnd, out):  # noqa: N802
        return self.threads.get(hwnd, self.threads.get("theirs", 0))

    def AttachThreadInput(self, ours, theirs, attach):  # noqa: N802
        self.calls.append(("attach" if attach else "detach", ours, theirs))
        return 1

    def BringWindowToTop(self, hwnd):  # noqa: N802
        self.calls.append(("bring", hwnd))
        return 1

    def SetForegroundWindow(self, hwnd):  # noqa: N802
        self.calls.append(("foreground", hwnd))
        return self.set_foreground

    def AllowSetForegroundWindow(self, pid):  # noqa: N802
        self.calls.append(("allow", pid))
        return 1


@pytest.fixture()
def user32(monkeypatch):
    def install(**kwargs):
        window = FakeUser32(**kwargs)
        windll = types.SimpleNamespace(user32=window, kernel32=types.SimpleNamespace(GetCurrentThreadId=lambda: 700))
        monkeypatch.setattr(autopaste.ctypes, "windll", windll, raising=False)
        return window

    return install


# ---------- Windows: заголовок и клавиши ----------


def test_windows_title_is_read_from_the_front_window(user32):
    user32(title="Чат GPT — Chrome")
    assert autopaste._windows_title() == "Чат GPT — Chrome"


def test_windows_paste_sends_control_v(user32, monkeypatch):
    window = user32(title="ChatGPT")
    monkeypatch.setattr(autopaste, "_windows_focus_input", lambda: True)
    autopaste._windows_paste()
    assert window.keys == [(autopaste.VK_CONTROL, 0), (autopaste.VK_V, 0),
                           (autopaste.VK_V, autopaste.KEYUP), (autopaste.VK_CONTROL, autopaste.KEYUP)]


def test_windows_paste_never_pastes_blindly(user32, monkeypatch):
    # поле ввода не нашли: разговор остаётся в буфере, клавиши не нажимаем
    window = user32()
    monkeypatch.setattr(autopaste, "_windows_focus_input", lambda: False)
    with pytest.raises(autopaste.NoInputError):
        autopaste._windows_paste()
    assert window.keys == []


def test_windows_paste_gives_up_when_the_window_left(user32, monkeypatch):
    window = user32()
    monkeypatch.setattr(autopaste, "_windows_focus_input", lambda: True)
    with pytest.raises(autopaste.NoInputError):
        autopaste._windows_paste(lambda: False)
    assert window.keys == []  # вставили бы в чужое окно — не вставляем


def test_windows_paste_survives_a_broken_ui_automation(user32, monkeypatch):
    def boom():
        raise OSError("нет UI Automation")

    window = user32()
    monkeypatch.setattr(autopaste, "_windows_focus_input", boom)
    with pytest.raises(autopaste.NoInputError):
        autopaste._windows_paste()
    assert window.keys == []


# ---------- Windows: поиск поля ввода ----------


Rect = namedtuple("Rect", "left top right bottom")


class UiElement:
    def __init__(self, name, width=800, focusable=True):
        self.CurrentName = name
        self.CurrentIsKeyboardFocusable = focusable
        self.CurrentBoundingRectangle = Rect(0, 0, width, 40)
        self.focused = False

    def SetFocus(self):  # noqa: N802
        self.focused = True


class Found:
    def __init__(self, elements):
        self._elements = elements
        self.Length = len(elements)

    def GetElement(self, index):
        return self._elements[index]


@pytest.fixture()
def uia(monkeypatch):
    """Подставляет comtypes и UI Automation: браузер «находит» переданные элементы."""

    def install(elements, fail=False):
        state = {"elements": elements, "root": None, "focus": []}

        class Root:
            def FindAll(self, scope, condition):  # noqa: N802 — noqa: ARG002
                return Found(state["elements"])

        class Automation:
            def ElementFromHandle(self, hwnd):  # noqa: N802
                state["root"] = hwnd
                return Root()

            def CreatePropertyCondition(self, kind, value):  # noqa: N802
                state["condition"] = (kind, value)
                return ("condition", kind, value)

        def create_object(_cls, interface=None):  # noqa: ARG001
            if fail:
                raise OSError("нет UIAutomationCore")
            return Automation()

        comtypes = types.ModuleType("comtypes")
        comtypes.CoInitialize = lambda: state.setdefault("initialized", True)
        comtypes.CoUninitialize = lambda: state.setdefault("uninitialized", True)
        client = types.ModuleType("comtypes.client")
        client.GetModule = lambda name: state.setdefault("module", name)
        client.CreateObject = create_object
        comtypes.client = client
        gen = types.ModuleType("comtypes.gen")
        client_module = types.ModuleType("comtypes.gen.UIAutomationClient")
        client_module.CUIAutomation = "CUIAutomation"
        client_module.IUIAutomation = "IUIAutomation"
        monkeypatch.setitem(sys.modules, "comtypes", comtypes)
        monkeypatch.setitem(sys.modules, "comtypes.client", client)
        monkeypatch.setitem(sys.modules, "comtypes.gen", gen)
        monkeypatch.setitem(sys.modules, "comtypes.gen.UIAutomationClient", client_module)
        monkeypatch.setattr(autopaste, "time", types.SimpleNamespace(sleep=lambda _s: None))
        return state

    return install


def test_windows_input_search_picks_the_hinted_chat_box(user32, uia):
    window = user32(foreground=555)
    address = UiElement("Address and search bar", width=1400)
    email = UiElement("Email", width=300)
    chat = UiElement("Message ChatGPT", width=700)
    state = uia([address, email, chat])
    assert autopaste._windows_focus_input() is True
    assert chat.focused and not address.focused and not email.focused
    assert state["root"] == 555 and state["uninitialized"]  # COM освобождён


def test_windows_input_search_accepts_a_wide_box_without_a_hint(user32, uia):
    user32()
    box = UiElement("что-то", width=900)
    uia([box])
    assert autopaste._windows_focus_input() is True and box.focused


def test_windows_input_search_skips_fields_that_take_no_keyboard(user32, uia):
    user32()
    read_only = UiElement("Message ChatGPT", width=900, focusable=False)
    uia([read_only])
    assert autopaste._windows_focus_input() is False and not read_only.focused


def test_windows_input_search_waits_for_a_slow_page(user32, uia):
    # браузер отдаёт дерево не сразу: несколько попыток, прежде чем сдаться
    user32()
    state = uia([])
    assert autopaste._windows_focus_input(attempts=3) is False
    assert state["uninitialized"]


def test_windows_input_search_reports_a_broken_automation(user32, uia):
    user32()
    uia([], fail=True)
    with pytest.raises(OSError):
        autopaste._windows_focus_input()


# ---------- Linux ----------


def test_linux_title_needs_xdotool(monkeypatch):
    monkeypatch.setitem(sys.modules, "shutil", types.SimpleNamespace(which=lambda _tool: None))
    assert autopaste._linux_title() == ""


def test_linux_title_comes_from_xdotool(monkeypatch):
    monkeypatch.setitem(sys.modules, "shutil", types.SimpleNamespace(which=lambda _tool: "/usr/bin/xdotool"))
    monkeypatch.setitem(sys.modules, "subprocess", types.SimpleNamespace(
        run=lambda *a, **k: types.SimpleNamespace(stdout="Чат — Firefox\n", returncode=0),
        SubprocessError=OSError,
    ))
    assert autopaste._linux_title() == "Чат — Firefox"


def test_linux_title_survives_a_broken_call(monkeypatch):
    def boom(*a, **k):  # noqa: ARG001
        raise OSError("нет дисплея")

    monkeypatch.setitem(sys.modules, "shutil", types.SimpleNamespace(which=lambda _tool: "/usr/bin/xdotool"))
    monkeypatch.setitem(sys.modules, "subprocess", types.SimpleNamespace(run=boom, SubprocessError=OSError))
    assert autopaste._linux_title() == ""


def linux_tools(monkeypatch, available, results):
    monkeypatch.setitem(sys.modules, "shutil", types.SimpleNamespace(which=lambda tool: f"/usr/bin/{tool}" if tool in available else None))
    calls = []

    def run(args, **kwargs):  # noqa: ARG001
        calls.append(args[0])
        return types.SimpleNamespace(returncode=results.get(args[0], 0), stderr="не смог")

    monkeypatch.setitem(sys.modules, "subprocess", types.SimpleNamespace(run=run, SubprocessError=OSError))
    return calls


def test_linux_paste_uses_the_first_working_tool(monkeypatch):
    calls = linux_tools(monkeypatch, {"xdotool", "wtype"}, {"xdotool": 1, "wtype": 0})
    autopaste._linux_paste()
    assert calls == ["xdotool", "wtype"]  # первый не смог — пробуем следующий


def test_linux_paste_without_tools_asks_to_press_yourself(monkeypatch):
    linux_tools(monkeypatch, set(), {})
    with pytest.raises(autopaste.NoInputError):
        autopaste._linux_paste()


def test_linux_paste_stops_when_the_window_left(monkeypatch):
    calls = linux_tools(monkeypatch, {"xdotool"}, {})
    with pytest.raises(autopaste.NoInputError):
        autopaste._linux_paste(lambda: False)
    assert calls == []


# ---------- «где сейчас курсор» и macOS ----------


def test_paste_at_cursor_on_linux_uses_the_tool(monkeypatch):
    calls = linux_tools(monkeypatch, {"xdotool"}, {})
    monkeypatch.setattr(autopaste.sys, "platform", "linux")
    autopaste.paste_at_cursor()
    assert calls == ["xdotool"]


def test_paste_at_cursor_on_mac_without_permission_explains_itself(monkeypatch):
    def refuse():
        raise mac_ax.NotTrustedError("нет «Универсального доступа»")

    monkeypatch.setattr(autopaste.sys, "platform", "darwin")
    monkeypatch.setattr(mac_ax, "press_paste", refuse)
    with pytest.raises(autopaste.NoPermissionError) as caught:
        autopaste.paste_at_cursor()
    assert "Универсального доступа" in str(caught.value)


def test_paste_at_cursor_on_mac_presses_command_v(monkeypatch):
    pressed = []
    monkeypatch.setattr(autopaste.sys, "platform", "darwin")
    monkeypatch.setattr(mac_ax, "press_paste", lambda: pressed.append(True))
    autopaste.paste_at_cursor()
    assert pressed


def test_mac_title_without_permission_is_explained(monkeypatch):
    def refuse():
        raise mac_ax.NotTrustedError("нет доступа")

    monkeypatch.setattr(mac_ax, "front_window_title", refuse)
    with pytest.raises(autopaste.NoPermissionError):
        autopaste._mac_title()


def test_mac_paste_focuses_the_chat_then_presses(monkeypatch):
    order = []
    monkeypatch.setattr(mac_ax, "focus_chat_input", lambda: order.append("focus") or True)
    monkeypatch.setattr(mac_ax, "press_paste", lambda: order.append("paste"))
    autopaste._mac_paste()
    assert order == ["focus", "paste"]


def test_mac_paste_without_input_does_not_press_keys(monkeypatch):
    order = []
    monkeypatch.setattr(mac_ax, "focus_chat_input", lambda: False)
    monkeypatch.setattr(mac_ax, "press_paste", lambda: order.append("paste"))
    with pytest.raises(autopaste.NoInputError):
        autopaste._mac_paste()
    assert order == []


def test_mac_paste_survives_a_broken_accessibility_api(monkeypatch):
    def boom():
        raise OSError("окно закрылось")

    monkeypatch.setattr(mac_ax, "focus_chat_input", boom)
    with pytest.raises(autopaste.NoInputError):
        autopaste._mac_paste()


def test_mac_paste_without_permission_is_not_an_input_problem(monkeypatch):
    def refuse():
        raise mac_ax.NotTrustedError("нет доступа")

    monkeypatch.setattr(mac_ax, "focus_chat_input", refuse)
    with pytest.raises(autopaste.NoPermissionError):
        autopaste._mac_paste()


def test_mac_paste_gives_up_when_the_window_left(monkeypatch):
    order = []
    monkeypatch.setattr(mac_ax, "focus_chat_input", lambda: True)
    monkeypatch.setattr(mac_ax, "press_paste", lambda: order.append("paste"))
    with pytest.raises(autopaste.NoInputError):
        autopaste._mac_paste(lambda: False)
    assert order == []


# ---------- запуск в фоне ----------


def test_background_paste_reports_a_missing_permission(monkeypatch):
    import threading

    started = threading.Event()
    reported = []

    def refuse(_target):
        started.set()
        raise autopaste.NoPermissionError("нет доступа")

    monkeypatch.setattr(autopaste.sys, "platform", "darwin")
    monkeypatch.setattr(autopaste, "paste_when_ready", refuse)
    autopaste.start("chatgpt", lambda: reported.append(True))
    assert started.wait(5)
    for _ in range(100):
        if reported:
            break
        threading.Event().wait(0.01)
    assert reported == [True]


def test_background_paste_swallows_its_own_failures(monkeypatch):
    import threading

    started = threading.Event()

    def boom(_target):
        started.set()
        raise OSError("нет дисплея")

    monkeypatch.setattr(autopaste.sys, "platform", "linux")
    monkeypatch.setattr(autopaste, "paste_when_ready", boom)
    autopaste.start("claude")
    assert started.wait(5)


def test_unknown_chat_is_not_waited_for(monkeypatch):
    called = []
    monkeypatch.setattr(autopaste.sys, "platform", "linux")
    monkeypatch.setattr(autopaste, "paste_when_ready", lambda target: called.append(target))
    autopaste.start("неведомый чат")
    assert called == []


def test_matches_and_is_login_survive_garbage_titles():
    # None/число вместо заголовка окна — «не совпало», а не AttributeError на lower
    assert autopaste.matches(None, "чат") is False
    assert autopaste.matches(123, "чат") is False
    assert autopaste.is_login(None) is False
    assert autopaste.is_login(123) is False


def test_wayland_without_display_fails_fast_with_reason(monkeypatch):
    # аудит C-04: Wayland без DISPLAY — заголовки окон не прочитать; ждать окно чата бессмысленно, нужна честная ошибка сразу
    if not sys.platform.startswith("linux"):
        pytest.skip("только Linux")
    monkeypatch.setattr(autopaste, "WAIT_S", 0.2)
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-1")
    monkeypatch.delenv("DISPLAY", raising=False)
    with pytest.raises(autopaste.NoInputError):
        autopaste.paste_when_ready("chatgpt")


def test_linux_without_paste_tool_fails_fast(monkeypatch):
    # аудит C-04: нет ни xdotool, ни wtype, ни ydotool — пять минут ждать бессмысленно
    if not sys.platform.startswith("linux"):
        pytest.skip("только Linux")
    monkeypatch.setattr(autopaste, "WAIT_S", 0.2)
    monkeypatch.setenv("DISPLAY", ":0")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setattr("shutil.which", lambda _name: None)
    with pytest.raises(autopaste.NoInputError):
        autopaste.paste_when_ready("chatgpt")


def test_start_reports_missing_paste_to_user(monkeypatch):
    # аудит C-04: недоступная вставка доходит до человека через on_no_permission, а не только в журнал
    import time

    fired = []

    def boom(*_args, **_kwargs):
        raise autopaste.NoInputError("нет утилиты вставки")

    monkeypatch.setattr(autopaste, "paste_when_ready", boom)
    autopaste.start("chatgpt", on_no_permission=lambda: fired.append(1))
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not fired:
        time.sleep(0.02)
    assert fired == [1]
