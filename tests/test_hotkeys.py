import socket
import sys
import time

import pytest

from govorilka import autostart, hotkeys, single_instance
from govorilka.hotkeys import (
    Chord,
    ChordRecorder,
    HotkeyDetector,
    HotkeyWatcher,
    KeySnapshot,
    chord_to_string,
    format_chord,
    parse_chord,
)


def test_snapshot_with_garbage_fields_is_empty():
    # поля снимка мусором: приведены к пустому набору при создании, а не TypeError в подсказке/детекторе
    from govorilka.hotkeys import chord_held, format_snapshot

    snap_garbage = KeySnapshot(mods=123, keys="x")
    assert snap_garbage.mods == frozenset() and snap_garbage.keys == frozenset()
    assert format_snapshot(snap_garbage) == "ничего"
    assert not chord_held(Chord(frozenset({"ctrl"})), snap_garbage)
    mixed = KeySnapshot(mods={"ctrl", 5}, keys={7})
    assert mixed.mods == frozenset({"ctrl"}) and mixed.keys == frozenset()


def test_detector_survives_garbage_snapshot_chord_and_time():
    # снимок/комбинация/момент мусором: просто «не сработала», а не AttributeError из finally и _update
    from govorilka.hotkeys import HotkeyDetector

    detector = HotkeyDetector(Chord(frozenset({"ctrl"})))
    assert detector.update(123, 0.0) is False
    assert detector.update(snap("ctrl"), "x") is False
    assert detector.update(snap("ctrl"), float("nan")) is False
    assert HotkeyDetector(123).update(snap("ctrl"), 0.0) is False


def test_watcher_survives_garbage_callbacks_clock_and_keyboard():
    # обработчики/часы мусором и клавиатура без snapshot(): опрос уходит в retry, а не TypeError из tick()
    watcher = HotkeyWatcher(123, on_error=123, keyboard=object(), clock=123, external_ticks=True)
    watcher.set_chord(parse_chord("ctrl"))
    watcher.tick()
    watcher2 = HotkeyWatcher(lambda: None, on_error=123, keyboard=object(), clock=lambda: 0.0, external_ticks=True)
    watcher2.set_chord(parse_chord("ctrl"))
    watcher2.tick()  # ошибка чтения доходит до on_error — а он заменён тихим, поток опроса жив


def snap(mods="", keys=""):
    return KeySnapshot(frozenset(m for m in mods.split("+") if m), frozenset(k for k in keys.split("+") if k))


# ---------- разбор комбинации ----------


def test_parse_accepts_mac_and_windows_names():
    assert parse_chord("Option + Command") == parse_chord("alt+cmd") == parse_chord("opt+win")
    assert parse_chord("ctrl+shift+R") == Chord(frozenset({"ctrl", "shift"}), "r")
    assert chord_to_string(parse_chord("cmd+shift+alt+ctrl+f5")) == "ctrl+alt+shift+cmd+f5"


@pytest.mark.parametrize(
    "bad", ["", "r", "f5", "ctrl+banana", "ctrl+a+b", "+", "ctrl+shift+", "ctrl+ ", "+ctrl", "ctrl++r"]
)
def test_parse_rejects_nonsense(bad):
    with pytest.raises(ValueError):
        parse_chord(bad)


def test_parse_rejects_non_text_without_attribute_error():
    # битая строка настроек (None числом) должна ловиться там же, где ValueError, а не ронять проверку
    with pytest.raises(ValueError, match="текстом"):
        parse_chord(None)  # type: ignore[arg-type]


def test_chord_is_shown_in_platform_words():
    chord = parse_chord("alt+cmd")
    assert format_chord(chord, mac=True) == "Option + Command"
    assert format_chord(chord, mac=False) == "Alt + Win"
    assert format_chord(parse_chord("ctrl+shift+r"), mac=False) == "Ctrl + Shift + R"


# ---------- срабатывание ----------


def run(detector, timeline):
    """timeline: [(время, снимок)] -> моменты срабатывания."""
    return [t for t, s in timeline if detector.update(s, t)]


def test_modifier_only_chord_needs_to_be_held():
    d = HotkeyDetector(parse_chord("ctrl+shift"), hold_s=0.5)
    quick_tap = [(0.0, snap("ctrl+shift")), (0.2, snap("ctrl+shift")), (0.25, snap())]
    assert run(d, quick_tap) == []
    held = [(1.0, snap("ctrl")), (1.05, snap("ctrl+shift")), (1.3, snap("ctrl+shift")), (1.6, snap("ctrl+shift")), (1.7, snap())]
    assert run(d, held) == [1.6]  # ровно один раз, пока держат


def test_fires_once_until_everything_is_released():
    d = HotkeyDetector(parse_chord("ctrl+shift"), hold_s=0.2)
    timeline = [(0.0, snap("ctrl+shift")), (0.3, snap("ctrl+shift")), (0.6, snap("ctrl+shift")), (0.7, snap("ctrl"))]
    timeline += [(0.8, snap("ctrl+shift")), (1.2, snap("ctrl+shift")), (1.3, snap()), (1.4, snap("ctrl+shift")), (1.7, snap("ctrl+shift"))]
    assert run(d, timeline) == [0.3, 1.7]


def test_other_shortcuts_with_the_same_modifiers_do_not_fire():
    d = HotkeyDetector(parse_chord("ctrl+shift"), hold_s=0.2)
    ctrl_shift_esc = [(0.0, snap("ctrl+shift")), (0.1, snap("ctrl+shift", "vk27")), (0.5, snap("ctrl+shift", "vk27")), (0.9, snap("ctrl+shift"))]
    assert run(d, ctrl_shift_esc) == []  # после Esc ждём полного отпускания
    ctrl_shift_alt = [(2.0, snap("ctrl+shift+alt")), (2.6, snap("ctrl+shift+alt")), (3.0, snap())]
    assert run(d, ctrl_shift_alt) == []


def test_chord_with_key_fires_on_press_and_only_with_exact_modifiers():
    d = HotkeyDetector(parse_chord("ctrl+shift+r"))
    assert run(d, [(0.0, snap("ctrl+shift")), (0.1, snap("ctrl+shift", "r")), (0.2, snap("ctrl+shift", "r"))]) == [0.1]
    assert run(d, [(1.0, snap()), (1.1, snap("ctrl", "r"))]) == []
    assert run(d, [(2.0, snap()), (2.1, snap("ctrl+shift+alt", "r"))]) == []
    assert run(d, [(3.0, snap()), (3.1, snap("ctrl+shift", "r"))]) == [3.1]  # снова после отпускания


# ---------- запись комбинации в настройках ----------


def test_recorder_returns_chord_after_release():
    r = ChordRecorder()
    assert r.feed(snap()) is None
    assert r.feed(snap("alt")) is None
    assert r.feed(snap("alt+cmd")) is None
    assert r.feed(snap("cmd")) is None  # одну клавишу отпустили, остальные ещё держат
    assert r.feed(snap()) == parse_chord("alt+cmd")


def test_recorder_keeps_the_letter_and_ignores_lone_letters():
    r = ChordRecorder()
    r.feed(snap("ctrl+shift"))
    r.feed(snap("ctrl+shift", "r"))
    assert r.feed(snap()) == parse_chord("ctrl+shift+r")
    r.feed(snap("", "r"))
    assert r.feed(snap()) is None  # без модификатора не годится


# ---------- фоновый опрос ----------


class ScriptedKeyboard:
    def __init__(self, snapshots):
        self._snapshots = list(snapshots)
        self.calls = 0

    def snapshot(self):
        self.calls += 1
        return self._snapshots.pop(0) if len(self._snapshots) > 1 else self._snapshots[0]


def wait_for(condition, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if condition():
            return True
        time.sleep(0.01)
    return False


def test_watcher_triggers_callback_and_can_be_disabled():
    fired = []
    clock = iter(x * 0.2 for x in range(1000))
    watcher = HotkeyWatcher(lambda: fired.append(1), keyboard=ScriptedKeyboard([snap("ctrl+shift")]), clock=lambda: next(clock))
    watcher.set_chord(parse_chord("ctrl+shift"))
    watcher.start()
    assert wait_for(lambda: fired)
    watcher.set_chord(None)
    seen = len(fired)
    time.sleep(0.2)
    watcher.stop()
    assert len(fired) == seen == 1


def test_watcher_reports_broken_keyboard_once():
    class Broken:
        def snapshot(self):
            raise OSError("secret-boom-123")

    errors = []
    watcher = HotkeyWatcher(lambda: None, errors.append, keyboard=Broken())
    watcher.set_chord(parse_chord("ctrl+shift"))
    watcher.start()
    assert wait_for(lambda: errors)
    time.sleep(0.3)
    watcher.stop()
    # сырой текст ошибки опросов в сообщение человеку не попадает: он только в журнале
    assert len(errors) == 1 and "secret" not in errors[0] and "Горячая клавиша не работает" in errors[0]


@pytest.mark.skipif(sys.platform != "win32", reason="читает настоящее состояние клавиш Windows")
def test_windows_sees_injected_keys_and_hotkey_fires():
    """Нажимаем Ctrl+Shift+F24 (на F24 нет ничьих действий) и смотрим, что опрос это видит."""
    import ctypes

    from govorilka.hotkeys import WindowsKeyboard

    user32 = ctypes.windll.user32
    keyboard = WindowsKeyboard()
    if keyboard.snapshot() != KeySnapshot():
        pytest.skip("на клавиатуре прямо сейчас кто-то печатает — тест читает настоящие клавиши")
    pressed = []
    try:
        for vk in (0x11, 0x10, 0x87):  # Ctrl, Shift, F24
            user32.keybd_event(vk, 0, 0, 0)
            pressed.append(vk)
        time.sleep(0.15)
        seen = keyboard.snapshot()
        detector = HotkeyDetector(parse_chord("ctrl+shift+f24"))
        fired = detector.update(seen, 0.0)
    finally:
        for vk in reversed(pressed):
            user32.keybd_event(vk, 0, 2, 0)  # KEYEVENTF_KEYUP
    time.sleep(0.15)
    if seen == KeySnapshot():
        pytest.skip("в этой сессии Windows программные нажатия клавиш не видны (например, служба без рабочего стола)")
    assert {"ctrl", "shift"} <= seen.mods and "f24" in seen.keys
    assert fired or seen.mods != {"ctrl", "shift"}  # если человек нажал что-то своё, комбинация законно не сработала
    assert "f24" not in keyboard.snapshot().keys


# ---------- автозапуск ----------


def test_launch_agent_plist_runs_at_login_in_background(tmp_path):
    import plistlib

    data = plistlib.loads(autostart.launch_agent_plist(["/Applications/Govorilka.app/Contents/MacOS/Govorilka", "--background"]))
    assert data["RunAtLoad"] is True
    assert data["ProgramArguments"][-1] == "--background"
    assert data["Label"] == autostart.LAUNCH_AGENT_ID


def test_mac_autostart_writes_and_removes_agent(tmp_path):
    path = tmp_path / "Library" / "LaunchAgents" / "x.plist"
    autostart._set_mac(True, ["/app", "--background"], path)
    assert path.exists()
    autostart._set_mac(False, ["/app", "--background"], path)
    autostart._set_mac(False, ["/app", "--background"], path)  # повторно — не ошибка
    assert not path.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="реестр Windows")
def test_windows_autostart_roundtrip_in_private_key():
    import winreg

    key = r"Software\GovorilkaTest\Run"
    try:
        assert autostart.is_enabled(run_key=key) is False
        autostart.set_enabled(True, [r"C:\Program Files\Govorilka\Govorilka.exe", "--background"], run_key=key)
        assert autostart.is_enabled(run_key=key) is True
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            value, _ = winreg.QueryValueEx(handle, autostart.APP_NAME)
        assert value == '"C:\\Program Files\\Govorilka\\Govorilka.exe" --background'
        autostart.set_enabled(False, run_key=key)
        assert autostart.is_enabled(run_key=key) is False
    finally:
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\GovorilkaTest")
        except OSError:
            pass


def test_launch_command_for_source_runs_the_module():
    command = autostart.launch_command()
    assert command[-1] == "--background" and "govorilka" in command


# ---------- один экземпляр ----------


def test_second_instance_is_refused_and_asks_first_to_show(tmp_path):
    shown = []
    first = single_instance.acquire(lambda: shown.append(1), folder=tmp_path)
    assert first is not None
    assert single_instance.acquire(lambda: shown.append(2), folder=tmp_path) is None
    assert wait_for(lambda: shown == [1])
    first.close()
    third = single_instance.acquire(lambda: None, folder=tmp_path)  # после выхода первой копии место свободно
    assert third is not None
    third.close()


def test_background_second_instance_does_not_raise_the_window(tmp_path):
    shown = []
    first = single_instance.acquire(lambda: shown.append(1), folder=tmp_path)
    assert single_instance.acquire(lambda: None, folder=tmp_path, notify_existing=False) is None
    time.sleep(0.2)
    assert shown == []
    first.close()


def test_second_instance_blocked_even_when_data_folder_is_a_file(tmp_path, monkeypatch):
    # папка данных оказалась файлом: замок переезжает во временную папку — но в одну и ту же
    # для обоих запусков, иначе две копии стартуют разом и дерутся за горячую клавишу и микрофон
    bad = tmp_path / "это не папка"
    bad.write_text("файл вместо папки", encoding="utf-8")
    temp_root = tmp_path / "temp"
    temp_root.mkdir()
    monkeypatch.setattr(single_instance.tempfile, "gettempdir", lambda: str(temp_root))
    first = single_instance.acquire(lambda: None, folder=bad)
    assert first is not None
    second = single_instance.acquire(lambda: None, folder=bad)
    try:
        assert second is None
    finally:
        if second is not None:
            second.close()
        first.close()


def test_foreign_program_on_the_old_port_does_not_block_startup(tmp_path):
    with socket.socket() as squatter:  # кто-то занял порт, который раньше был фиксированным
        squatter.bind(("127.0.0.1", 47653)) if _port_free(47653) else None
        lock = single_instance.acquire(lambda: None, folder=tmp_path)
        assert lock is not None
        lock.close()


def _port_free(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def test_copy_in_another_process_holds_the_lock(tmp_path):
    import subprocess
    import textwrap

    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            textwrap.dedent(
                f"""
                import sys, time
                from pathlib import Path
                from govorilka import single_instance
                lock = single_instance.acquire(lambda: None, folder=Path(r"{tmp_path}"))
                print("locked" if lock else "busy", flush=True)
                time.sleep(30)
                """
            ),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert single_instance.acquire(lambda: None, folder=tmp_path, notify_existing=False) is None
    finally:
        holder.kill()
        holder.wait()
    # программа «упала» — замок снят системой, можно запускаться
    lock = single_instance.acquire(lambda: None, folder=tmp_path)
    assert lock is not None
    lock.close()


def test_mac_light_poll_skips_the_key_scan_until_a_modifier_is_held(monkeypatch):
    from govorilka import hotkeys

    # Разрешение «Мониторинг ввода» живёт в TCC и на машине разработчика его может не быть:
    # без него snapshot() вообще не опрашивает клавиши, и проверка ниже ничего не проверит.
    monkeypatch.setattr(hotkeys, "input_monitoring_status", lambda: True)

    scanned = []
    keyboard = hotkeys.MacKeyboard.__new__(hotkeys.MacKeyboard)
    keyboard._flags = lambda source: 0
    keyboard._key = lambda source, code: scanned.append(code) or False
    keyboard.light = True
    assert keyboard.snapshot() == hotkeys.KeySnapshot(frozenset(), frozenset()) and scanned == []
    keyboard._flags = lambda source: hotkeys._MAC_FLAGS["alt"]  # зажат Option
    keyboard.snapshot()
    assert len(scanned) > 100  # с модификатором клавиши опрашиваются как раньше
    scanned.clear()
    keyboard.light = False  # настройки показывают все клавиши всегда
    keyboard._flags = lambda source: 0
    keyboard.snapshot()
    assert len(scanned) > 100


def test_mac_mode_polls_only_when_the_window_ticks():
    """На Mac клавиатуру опрашивает главный поток (таймер окна): своего потока у наблюдателя нет."""
    fired = []
    clock = iter(x * 0.2 for x in range(1000))
    keyboard = ScriptedKeyboard([snap("ctrl+shift")])
    watcher = HotkeyWatcher(lambda: fired.append(1), keyboard=keyboard, clock=lambda: next(clock), external_ticks=True)
    watcher.set_chord(parse_chord("ctrl+shift"))
    watcher.start()
    time.sleep(0.3)
    assert keyboard.calls == 0 and not watcher._thread.is_alive()  # сам не опрашивает
    for _ in range(5):
        watcher.tick()
    assert fired == [1] and keyboard.calls == 5
    watcher.stop()


# ---------- «не засыпать» на Mac ----------


def test_watcher_asks_mac_not_to_nap_when_it_starts(monkeypatch):
    # без этого опрос клавиш засыпался вместе с программой, когда окно не на виду (полноэкранный Chrome)
    called = []
    monkeypatch.setattr(hotkeys, "keep_awake", lambda: called.append("awake"))
    watcher = HotkeyWatcher(lambda: None, external_ticks=True)
    watcher.start()
    assert called == ["awake"]
    watcher.stop()


def test_keep_awake_is_silent_off_mac(monkeypatch):
    from govorilka import objc_bridge

    monkeypatch.setattr(hotkeys, "IS_MAC", False)
    monkeypatch.setattr(objc_bridge, "runtime", lambda: pytest.fail("вне macOS трогать NSProcessInfo нельзя"))
    hotkeys.keep_awake()  # просто выходит


def test_keep_awake_failure_is_not_fatal(monkeypatch):
    from govorilka import objc_bridge

    def no_macos():
        raise OSError("нет macOS-библиотек")

    monkeypatch.setattr(hotkeys, "IS_MAC", True)
    monkeypatch.setattr(hotkeys, "_activity", None)
    monkeypatch.setattr(objc_bridge, "runtime", no_macos)
    hotkeys.keep_awake()  # не получилось — молча сдаёмся, наблюдатель работает как раньше
    assert hotkeys._activity is None


def test_chord_helpers_survive_none():
    # None вместо комбинации/снимка — пустая строка или «не зажата», а не AttributeError на mods
    assert hotkeys.chord_to_string(None) == ""
    assert hotkeys.format_chord(None) == ""
    assert hotkeys.format_snapshot(None) == "ничего"
    snap = hotkeys.KeySnapshot(mods=frozenset({"ctrl"}), keys=frozenset({"a"}))
    assert hotkeys.chord_held(None, snap) is False
    assert hotkeys.chord_held(hotkeys.parse_chord("ctrl+a"), None) is False


def test_acquire_accepts_string_folder(tmp_path):
    # папка строкой от вызывающего — замок всё равно встаёт, а не AttributeError на mkdir
    lock = single_instance.acquire(lambda: None, folder=str(tmp_path / "sub"))
    assert lock is not None
    lock.close()
    # обработчик «покажись» мусором: замок всё равно наш, поток не умрёт от вызова числа
    lock = single_instance.acquire(123, folder=tmp_path / "sub2")
    assert lock is not None
    lock.close()


def test_chord_and_recorder_survive_garbage():
    # модификаторы мусором: понятный ValueError, а не TypeError на сравнении с множеством
    with pytest.raises(ValueError, match="Модификаторы"):
        Chord(123)
    with pytest.raises(ValueError, match="Модификаторы"):
        Chord("ctrl")
    # проверка конфликта и запись комбинации мусором: просто «нет», а не AttributeError
    assert hotkeys.conflicts_with_language_switch(None, None) is False
    assert hotkeys.conflicts_with_language_switch(object(), frozenset({"ctrl"})) is False
    recorder = ChordRecorder()
    assert recorder.feed(None) is None
    assert recorder.feed("строка") is None


def test_ask_to_show_survives_garbage_folder():
    # папка мусором: тихо ничего, а не TypeError на делении пути во втором запуске
    single_instance._ask_to_show(123)
    single_instance._ask_to_show(None)
    single_instance._ask_to_show("нет-такой-папки")
