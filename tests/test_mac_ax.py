"""Специальные возможности macOS: поиск поля ввода чата, курсор и ⌘V.

Настоящих фреймворков macOS на других системах нет, поэтому подменяем тонкий слой ctypes:
проверяем обход дерева окна, выбор поля, освобождение объектов и нажатие клавиш.
"""

import pytest

from govorilka import mac_ax


class Element:
    def __init__(self, role="AXGroup", title="", description="", placeholder="", width=0.0, children=(), value=""):
        self.attrs = {
            "AXRole": role,
            "AXTitle": title,
            "AXDescription": description,
            "AXPlaceholderValue": placeholder,
            "AXSize": width,
            "AXValue": value,
        }
        self.children = list(children)


class App:
    def __init__(self, pid, window):
        self.pid = pid
        self.window = window
        self.windows: list = []


class Array(list):
    pass


class FakeApi:
    """Тот же набор вызовов, что у mac_ax._Api, но без библиотек macOS."""

    def __init__(self, window=None, trusted=True, windows=()):
        self.string_type, self.array_type = "string", "array"
        self.true = "CFBooleanTrue"
        self.trusted_flag = trusted
        self.window = window
        self.windows = list(windows)
        self.released = []
        self.sets = []
        self.timeouts = []
        self.events = []
        self.posts = []
        self.event_factory_returns_none = False

    def trusted(self):
        return self.trusted_flag

    def create_app(self, pid):
        app = App(pid, self.window)
        app.windows = self.windows
        return app

    def release(self, value):
        self.released.append(value)

    def name(self, text):
        return f"attr:{text}"

    def attr(self, element, name):
        if isinstance(element, App):
            if name == "AXFocusedWindow":
                return element.window
            if name == "AXWindows":
                return Array(element.windows) if element.windows else None
            return None
        if name == "AXChildren":
            raw = element.attrs.get("AXChildren")
            if raw is not None:
                return raw  # сломанный ответ системы: не список
            return Array(element.children) if element.children else None
        return element.attrs.get(name) or None

    def string_attr(self, element, name):
        value = self.attr(element, name)
        return value if isinstance(value, str) else ""

    def text(self, value):
        return value if isinstance(value, str) else ""

    def width(self, element):
        return element.attrs.get("AXSize", 0.0)

    def type_id(self, value):
        return self.array_type if isinstance(value, Array) else self.string_type

    def count(self, array):
        return len(array)

    def at(self, array, index):
        return array[index]

    def set_attr(self, element, name, value):
        self.sets.append((element, name, value))
        return 0

    def set_timeout(self, element, seconds):
        self.timeouts.append((element, seconds))

    def key_event(self, source, key, down):
        return None if self.event_factory_returns_none else f"event:{key}:{down}"

    def set_flags(self, event, flags):
        self.events.append(("flags", event, flags))

    def post(self, tap, event):
        self.posts.append((tap, event))


@pytest.fixture()
def mac(monkeypatch):
    """Подставляет фейковое API и «приложение впереди» с заданным окном."""

    def install(window=None, trusted=True, pid=4242, windows=()):
        api = FakeApi(window, trusted, windows)
        monkeypatch.setattr(mac_ax, "_get_api", lambda: api)
        monkeypatch.setattr(mac_ax, "_frontmost_pid", lambda: pid)
        return api

    return install


def chat_window(with_input=True, narrow_only=False):
    """Окно браузера: адресная строка, кнопки и поле ввода чата в глубине дерева."""
    address = Element("AXTextField", description="Address and search bar", width=1200.0)
    if not with_input:
        return Element("AXWindow", children=[address, Element("AXButton", title="Отправить")])
    width = 120.0 if narrow_only else 800.0
    box = Element("AXTextArea", description="Message DeepSeek", width=width)
    middle = Element("AXGroup", children=[Element("AXGroup", children=[box])])
    return Element("AXWindow", children=[address, middle])


# ---------- заголовок окна впереди ----------


def test_title_of_the_front_window(mac):
    api = mac(Element("AXWindow", title="Чат GPT — Google Chrome"))
    assert mac_ax.front_window_title() == "Чат GPT — Google Chrome"
    assert api.timeouts  # зависшее приложение не держит запрос дольше половины секунды


def test_without_accessibility_permission_the_title_is_refused(mac):
    mac(Element("AXWindow", title="что угодно"), trusted=False)
    with pytest.raises(mac_ax.NotTrustedError):
        mac_ax.front_window_title()


def test_no_front_window_is_not_an_error(mac):
    mac(None)
    assert mac_ax.front_window_title() == ""


def test_no_front_application_is_not_an_error(mac):
    mac(Element("AXWindow", title="окно"), pid=0)
    assert mac_ax.front_window_title() == ""


def test_application_and_window_are_released(mac):
    window = Element("AXWindow", title="окно")
    api = mac(window)
    mac_ax.front_window_title()
    assert window in api.released  # иначе окно достаётся нам навсегда
    assert any(isinstance(value, App) for value in api.released)


# ---------- поиск поля ввода чата ----------


def test_chat_input_is_found_and_focused(mac):
    api = mac(chat_window())
    assert mac_ax.focus_chat_input() is True
    focused = [(element, name, value) for element, name, value in api.sets if name == "attr:AXFocused"]
    assert len(focused) == 1 and focused[0][2] == "CFBooleanTrue"
    assert focused[0][0].attrs["AXRole"] == "AXTextArea"


def test_accessibility_tree_is_built_for_chrome(mac):
    # страница Electron отдаёт содержимое только после просьбы: без неё поля ввода не найти
    api = mac(chat_window())
    mac_ax.focus_chat_input()
    assert any(name == "attr:AXManualAccessibility" for _element, name, _value in api.sets)


def focused(api):
    return [element for element, name, _value in api.sets if name == "attr:AXFocused"]


def test_narrow_input_is_not_the_chat(mac):
    api = mac(chat_window(narrow_only=True))
    assert mac_ax.focus_chat_input() is False
    assert not focused(api)


def test_page_without_input_gives_false(mac):
    api = mac(chat_window(with_input=False))
    assert mac_ax.focus_chat_input() is False
    assert not focused(api)


def test_arrays_are_released_after_the_search(mac):
    api = mac(chat_window())
    mac_ax.focus_chat_input()
    arrays = [value for value in api.released if isinstance(value, Array)]
    assert arrays  # дочерние элементы живут, пока живы их массивы


def test_deep_tree_does_not_hang_the_search(mac, monkeypatch):
    # страница-простыня: поиск обязан остановиться, а не ходить по дереву вечно
    monkeypatch.setattr(mac_ax, "MAX_DEPTH", 2)
    deep = Element("AXGroup", children=[Element("AXGroup", children=[Element("AXGroup", children=[
        Element("AXTextArea", description="Message", width=800.0)])])])
    api = mac(Element("AXWindow", children=[deep]))
    assert mac_ax.focus_chat_input() is False
    assert not focused(api)


def test_too_many_elements_stop_the_search(mac, monkeypatch):
    monkeypatch.setattr(mac_ax, "MAX_NODES", 3)
    chat = Element("AXTextArea", description="Message", width=800.0)
    # поле лежит первым среди детей: при обходе с конца оно окажется за пределм счётчика
    crowd = Element("AXGroup", children=[chat, Element("AXButton"), Element("AXButton"), Element("AXButton")])
    api = mac(Element("AXWindow", children=[crowd]))
    assert mac_ax.focus_chat_input() is False
    assert not focused(api)


def test_search_stops_when_the_budget_runs_out(mac, monkeypatch):
    clock = iter([0.0, 0.0, 0.0, 10.0, 10.0])
    monkeypatch.setattr(mac_ax, "SEARCH_BUDGET_S", 3.0)
    monkeypatch.setattr(mac_ax.time, "monotonic", lambda: next(clock, 10.0))
    api = mac(chat_window())
    assert mac_ax.focus_chat_input() is False
    assert not focused(api)


def test_children_that_are_not_an_array_are_skipped(mac):
    # AXChildren иногда отдаёт один элемент вместо списка: такой не должен ломать поиск
    broken = Element("AXGroup")
    broken.attrs["AXChildren"] = "не список"
    chat = Element("AXTextArea", description="Message", width=800.0)
    api = mac(Element("AXWindow", children=[broken, chat]))
    assert mac_ax.focus_chat_input() is True
    assert "не список" in api.released


# ---------- ⌘V ----------


def test_command_v_is_sent_down_and_up(mac):
    api = mac(Element("AXWindow"))
    mac_ax.press_paste()
    assert [event for kind, event, _flags in api.events if kind == "flags"] == ["event:9:True", "event:9:False"]
    assert all(flags == mac_ax.COMMAND for _kind, _event, flags in api.events)
    assert [event for _tap, event in api.posts] == ["event:9:True", "event:9:False"]


def test_paste_without_permission_is_refused(mac):
    mac(Element("AXWindow"), trusted=False)
    with pytest.raises(mac_ax.NotTrustedError):
        mac_ax.press_paste()


def test_paste_when_macos_gives_no_event(mac):
    api = mac(Element("AXWindow"))
    api.event_factory_returns_none = True
    with pytest.raises(OSError):
        mac_ax.press_paste()


def test_paste_does_not_leak_events(mac):
    api = mac(Element("AXWindow"))
    mac_ax.press_paste()
    assert set(api.released) == {"event:9:True", "event:9:False"}


# ---------- тонкий слой ctypes: имена атрибутов, строки, размер ----------


class FakeFunc:
    """Вызов C-функции: записывает аргументы, отдаёт заранее заданный результат."""

    def __init__(self, result=None):
        self.result = result
        self.calls = []
        self.restype = None
        self.argtypes = None

    def __call__(self, *args):
        self.calls.append(args)
        return self.result


def bare_api():
    """_Api без загрузки библиотек macOS: только то, что нужно для разбора значений."""
    api = mac_ax._Api.__new__(mac_ax._Api)
    api._names = {}
    api.string_type, api.array_type = 11, 22
    api.str_create = FakeFunc(777)
    api.str_get = FakeFunc(True)
    api.copy_attr = FakeFunc(0)
    api.value_get = FakeFunc(True)
    api.type_id = lambda value: 11 if isinstance(value, str) else 22
    api.release = FakeFunc()
    return api


def test_attribute_name_is_created_once(monkeypatch):
    # CFString живут всё время работы: иначе на каждой реплике текла бы память
    api = bare_api()
    assert api.name("AXRole") == 777 and api.name("AXRole") == 777
    assert len(api.str_create.calls) == 1


def test_missing_attribute_is_none():
    api = bare_api()
    api.copy_attr = FakeFunc(1)  # ненулевой код — атрибута нет
    assert api.attr(1, "AXTitle") is None


def test_empty_attribute_value_is_none():
    api = bare_api()
    api.copy_attr = FakeFunc(0)  # код успеха, но значение пустое
    assert api.attr(1, "AXTitle") is None


def test_attribute_value_is_returned():
    api = bare_api()
    seen = []

    def copy(element, name, pointer):
        pointer._obj.value = 1234  # как настоящая функция: кладёт значение по указателю
        seen.append((element, name))
        return 0

    api.copy_attr = copy
    assert api.attr(5, "AXTitle") == 1234 and seen[0][0] == 5


def test_text_of_a_non_string_is_empty():
    api = bare_api()
    assert api.text(None) == "" and api.text("не CFString") == ""


def test_text_of_a_string_is_decoded():
    api = bare_api()

    def get(value, buffer, size, encoding):
        buffer.value = "Привет".encode("utf-8")
        return True

    api.str_get = get
    assert api.text("CFString") == "Привет"


def test_string_attribute_is_released():
    api = bare_api()
    released = []
    api.release = released.append
    api.copy_attr = FakeFunc(0)
    api.attr = lambda element, name: "CFString"
    assert api.string_attr(1, "AXTitle") == ""
    assert released == ["CFString"]  # без release строка копилась бы в памяти навсегда


def test_width_is_read_from_the_size_value():
    api = bare_api()

    def value_get(value, kind, pointer):
        pointer._obj.width = 720.0
        pointer._obj.height = 40.0
        return True

    api.attr = lambda element, name: "AXValue"
    api.value_get = value_get
    released = []
    api.release = released.append
    assert api.width(1) == 720.0 and released == ["AXValue"]


def test_width_of_an_unknown_value_is_zero():
    api = bare_api()
    api.attr = lambda element, name: None
    assert api.width(1) == 0.0


def test_width_is_released_even_when_the_value_is_not_a_size():
    api = bare_api()
    api.attr = lambda element, name: "AXValue"
    api.value_get = lambda *args: False
    released = []
    api.release = released.append
    assert api.width(1) == 0.0 and released == ["AXValue"]


# ---------- процесс впереди ----------


def fake_objc(monkeypatch, send):
    """Подменяет мост к Objective-C: на macOS этот модуль уже загружен, поэтому правим его самого, а не sys.modules."""
    from govorilka import objc_bridge

    class Objc:
        @staticmethod
        def objc_getClass(name):
            return f"class:{name.decode()}"

    monkeypatch.setattr(objc_bridge, "runtime", lambda: Objc)
    monkeypatch.setattr(objc_bridge, "send", send)
    monkeypatch.setattr(mac_ax.ctypes.cdll, "LoadLibrary", lambda path: None)


def test_frontmost_pid_comes_from_the_workspace(monkeypatch):
    def send(_objc, receiver, selector, restype=None, argtypes=(), args=()):
        return {"sharedWorkspace": "рабочий стол", "frontmostApplication": "приложение",
                "processIdentifier": 4242}.get(selector)

    fake_objc(monkeypatch, send)
    assert mac_ax._frontmost_pid() == 4242


def test_no_frontmost_application_means_zero(monkeypatch):
    def send(_objc, receiver, selector, restype=None, argtypes=(), args=()):
        return None if selector == "frontmostApplication" else "что-то"

    fake_objc(monkeypatch, send)
    assert mac_ax._frontmost_pid() == 0


def test_accessibility_libraries_are_loaded_once(monkeypatch):
    # загрузка фреймворков macOS небыстрая: делаем это один раз за запуск
    created = []

    class SlowApi:
        def __init__(self):
            created.append(True)

    monkeypatch.setattr(mac_ax, "_api", None)
    monkeypatch.setattr(mac_ax, "_Api", SlowApi)
    first = mac_ax._get_api()
    assert mac_ax._get_api() is first and created == [True]
    monkeypatch.setattr(mac_ax, "_api", None)  # не оставляем подмену другим тестам


# ---------- участники созвона: надписи в окнах приложения ----------


def participants_window():
    """Окно созвона: заголовок встречи, кнопки и список участников текстом."""
    return Element("AXWindow", title="Еженедельная встреча — Zoom", children=[
        Element("AXGroup", children=[
            Element("AXStaticText", value="Участники"),
            Element("AXStaticText", value="Аня Орлова"),
            Element("AXStaticText", value="Борис Ким"),
            Element("AXButton", title="Пригласить"),
        ]),
    ])


def test_window_lines_reads_only_the_text_of_the_windows(mac):
    window = participants_window()
    api = mac(None, windows=[window])
    # заголовок окна и кнопки не берём: в них название встречи и надписи интерфейса, а не имена
    assert mac_ax.window_lines(4242) == ["Участники", "Аня Орлова", "Борис Ким"]
    assert api.timeouts  # зависшее приложение не держит чтение дольше половины секунды


def test_window_lines_is_empty_without_windows(mac):
    mac(None)
    assert mac_ax.window_lines(4242) == []


def test_window_lines_requires_accessibility_permission(mac):
    mac(None, trusted=False)
    with pytest.raises(mac_ax.NotTrustedError):
        mac_ax.window_lines(4242)


def test_window_lines_releases_what_it_borrowed(mac):
    window = participants_window()
    api = mac(None, windows=[window])
    mac_ax.window_lines(4242)
    # освобождаем массивы (окон и детей) и само приложение; сами элементы внутри массивов чужие — их не трогаем
    assert any(isinstance(value, Array) for value in api.released)
    assert any(isinstance(value, App) for value in api.released)


def test_running_apps_reads_process_ids_and_names(monkeypatch):
    from govorilka import objc_bridge

    apps = Array(["zoom-app", "safari-app"])
    pids = {"zoom-app": 11, "safari-app": 22}
    names = {"zoom-app": "zoom.us", "safari-app": "Safari"}

    def fake_send(_objc, receiver, selector, restype=None, argtypes=(), args=()):
        if selector == "sharedWorkspace":
            return "workspace"
        if selector == "runningApplications":
            return apps
        if selector == "processIdentifier":
            return pids[receiver]
        if selector == "localizedName":
            return names[receiver]
        raise AssertionError(f"неожиданный вызов: {selector}")

    class FakeRuntime:
        def objc_getClass(self, name):
            return name.decode()

    monkeypatch.setattr(mac_ax.ctypes.cdll, "LoadLibrary", lambda _path: None)
    monkeypatch.setattr(mac_ax, "_get_api", lambda: FakeApi())
    monkeypatch.setattr(objc_bridge, "runtime", FakeRuntime)
    monkeypatch.setattr(objc_bridge, "send", fake_send)
    assert mac_ax.running_apps() == [(11, "zoom.us"), (22, "Safari")]


def test_pick_input_survives_garbage_nodes():
    # узлы мусором: битый пропускается, широкого поля без подписи хватает и так
    assert mac_ax.pick_input(None) is None
    assert mac_ax.pick_input([]) is None
    assert mac_ax.pick_input([("el", "AXTextArea")]) is None
    assert mac_ax.pick_input([("el", "AXTextArea", "широкая", "подпись")]) is None
    assert mac_ax.pick_input([("el", "AXTextArea", 1000.0, None)]) == "el"


def test_failure_for_survives_garbage_error_text():
    # строка ошибки помощника мусором: обычная AudioError с именем устройства,
    # а не AttributeError на startswith
    from govorilka.audio_base import AudioError
    from govorilka.audio_mac import failure_for

    for bad in (None, 123, ["x"]):
        err = failure_for("Микрофон", bad)
        assert isinstance(err, AudioError)
        assert "Микрофон" in str(err)


def test_objc_send_survives_garbage_without_runtime():
    from govorilka import objc_bridge

    # селектор мусором и рантайма нет (не Mac): просто None, а не AttributeError на ctypes-обёртке
    assert objc_bridge.send(None, 1, 123) is None
    assert objc_bridge.send(None, None, "sel:") is None
