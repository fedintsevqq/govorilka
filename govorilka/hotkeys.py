"""Глобальная комбинация клавиш: запуск и остановка записи, когда окно свёрнуто.

Клавиши не перехватываются, а опрашиваются 20 раз в секунду (Windows: GetAsyncKeyState,
macOS: CGEventSource). Так не нужны хуки и права на перехват ввода, а комбинация из одних
модификаторов (Ctrl+Shift, Option+Command) работает так же, как с буквой.

Комбинация только из модификаторов срабатывает, когда её удержали HOLD_S секунд и
больше ничего не нажимали: обычные сочетания вроде Ctrl+Shift+Esc её не задевают.
Комбинация с клавишей (например, Ctrl+Shift+R) срабатывает сразу при нажатии клавиши.
"""

from __future__ import annotations

import ctypes
import logging
import math
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

log = logging.getLogger(__name__)

IS_MAC = sys.platform == "darwin"
IS_WINDOWS = sys.platform == "win32"

MODIFIERS = ("ctrl", "alt", "shift", "cmd")  # порядок, в котором показываем и храним
ALIASES = {
    "control": "ctrl",
    "ctl": "ctrl",
    "option": "alt",
    "opt": "alt",
    "command": "cmd",
    "win": "cmd",
    "windows": "cmd",
    "super": "cmd",
    "meta": "cmd",
}
DEFAULT_HOTKEY = "alt+cmd" if IS_MAC else "ctrl+shift"
DEFAULT_DICTATION_HOTKEY = "ctrl+alt"  # Mac: Control + Option. Не совпадает с основной ни на одной системе
HOLD_S = 0.5  # сколько держать комбинацию из одних модификаторов
DICTATION_HOLD_S = 0.25  # диктовка начинается быстрее: человек уже готов говорить
POLL_S = 0.05

_LETTERS = "abcdefghijklmnopqrstuvwxyz"
_DIGITS = "0123456789"
KEYS = (*_LETTERS, *_DIGITS, *(f"f{n}" for n in range(1, 25)), "space")


@dataclass(frozen=True)
class Chord:
    """Комбинация: набор модификаторов и, возможно, одна обычная клавиша."""

    mods: frozenset[str]
    key: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.mods, (set, frozenset)):
            raise ValueError("Модификаторы комбинации должны быть набором клавиш-модификаторов")
        if not self.mods:
            # без модификатора буква сработала бы при обычном наборе текста
            raise ValueError("В комбинации нужна хотя бы одна клавиша-модификатор")
        if not self.mods <= set(MODIFIERS):
            raise ValueError(f"Неизвестный модификатор: {sorted(self.mods - set(MODIFIERS))}")
        if self.key is not None and self.key not in KEYS:
            raise ValueError(f"Клавиша не поддерживается: {self.key}")


def parse_chord(text: str) -> Chord:
    """'ctrl+shift', 'Option + Command', 'ctrl+alt+r' -> Chord. ValueError, если не получилось."""
    if not isinstance(text, str):
        raise ValueError("Комбинация клавиш должна быть текстом")
    mods: set[str] = set()
    key: str | None = None
    for raw in text.lower().replace(" ", "").split("+"):
        if not raw:  # «ctrl+», «ctrl++r», «+ctrl»: пустая часть — битая комбинация, а не пропуск
            raise ValueError(f"Не понял «{text}» как комбинацию клавиш")
        name = ALIASES.get(raw, raw)
        if name in MODIFIERS:
            mods.add(name)
        elif name in KEYS and key is None:
            key = name
        else:
            raise ValueError(f"Не понял «{raw}» в комбинации «{text}»")
    return Chord(frozenset(mods), key)


def chord_to_string(chord: Chord) -> str:
    if not isinstance(chord, Chord):
        return ""
    return "+".join([*(m for m in MODIFIERS if m in chord.mods), *([chord.key] if chord.key else [])])


def format_chord(chord: Chord, mac: bool = IS_MAC) -> str:
    if not isinstance(chord, Chord):
        return ""
    names = (
        {"ctrl": "Control", "alt": "Option", "shift": "Shift", "cmd": "Command"}
        if mac
        else {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win"}
    )
    parts = [names[m] for m in MODIFIERS if m in chord.mods]
    if chord.key:
        parts.append(chord.key.upper())
    return " + ".join(parts)


def _key_names(value: object) -> frozenset[str]:
    """Поле снимка мусором: только строки из набора, прочее — пусто, а не TypeError на проверке в наборах."""
    if not isinstance(value, (set, frozenset)):
        return frozenset()
    return frozenset(name for name in value if isinstance(name, str))


@dataclass(frozen=True)
class KeySnapshot:
    """Что зажато прямо сейчас: модификаторы и все остальные клавиши (неизвестные как 'vk123')."""

    mods: frozenset[str] = frozenset()
    keys: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        object.__setattr__(self, "mods", _key_names(self.mods))
        object.__setattr__(self, "keys", _key_names(self.keys))


class Keyboard(Protocol):
    def snapshot(self) -> KeySnapshot: ...


# ---------- распознавание нажатий (без привязки к ОС, поэтому легко тестируется) ----------


class HotkeyDetector:
    def __init__(self, chord: Chord, hold_s: float = HOLD_S) -> None:
        self.chord = chord
        self.hold_s = hold_s
        self._started: float | None = None  # когда комбинация собралась целиком
        self._fired = False  # уже сработала, пока клавиши не отпущены
        self._dirty = False  # нажали что-то лишнее, ждём полного отпускания
        self._prev_keys: frozenset[str] = frozenset()

    def update(self, snap: KeySnapshot, now: float) -> bool:
        """True ровно в тот момент, когда комбинация сработала."""
        if not isinstance(snap, KeySnapshot) or not isinstance(self.chord, Chord):
            return False  # снимок/комбинация мусором: просто не сработала, а не AttributeError в finally
        try:
            moment = float(now)
        except (TypeError, ValueError, OverflowError):
            return False  # момент мусором: не стреляем вслепую
        if not math.isfinite(moment):
            return False
        try:
            return self._update(snap, moment)
        finally:
            self._prev_keys = snap.keys

    def _update(self, snap: KeySnapshot, now: float) -> bool:
        chord = self.chord
        if chord.key is not None:
            newly_pressed = chord.key in snap.keys and chord.key not in self._prev_keys
            return newly_pressed and snap.mods == chord.mods
        if not snap.mods and not snap.keys:  # всё отпущено: можно начинать заново
            self._started, self._fired, self._dirty = None, False, False
            return False
        if self._dirty:
            return False
        if snap.keys or not snap.mods <= chord.mods:  # нажали посторонние клавиши: это другая комбинация
            self._dirty, self._started = True, None
            return False
        if snap.mods != chord.mods:  # комбинацию ещё собирают или отпустили одну клавишу
            self._started = None
            return False
        if self._fired:
            return False
        if self._started is None:
            self._started = now
            return False
        if now - self._started >= self.hold_s:
            self._fired = True
            return True
        return False


def chord_held(chord: Chord, snap: KeySnapshot) -> bool:
    """Комбинация всё ещё зажата целиком (лишние модификаторы не мешают)."""
    if not isinstance(chord, Chord) or not isinstance(snap, KeySnapshot):
        return False
    return chord.mods <= snap.mods and (chord.key is None or chord.key in snap.keys)


class ChordRecorder:
    """Запоминает комбинацию, которую зажал пользователь, и отдаёт её, когда все клавиши отпущены."""

    def __init__(self) -> None:
        self._mods: set[str] = set()
        self._key: str | None = None
        self._active = False

    def feed(self, snap: KeySnapshot) -> Chord | None:
        if not isinstance(snap, KeySnapshot):
            return None  # снимка нет: комбинация не собрана, а не AttributeError на mods
        if snap.mods or snap.keys:
            self._active = True
            self._mods |= snap.mods
            known = sorted(k for k in snap.keys if k in KEYS)
            if known and self._key is None:
                self._key = known[0]
            return None
        if not self._active:
            return None
        mods, key = frozenset(self._mods), self._key
        self._mods, self._key, self._active = set(), None, False
        return Chord(mods, key) if mods else None  # одна буква без модификатора не годится


# ---------- опрос клавиатуры ----------

_WIN_MODS = {"ctrl": (0x11,), "shift": (0x10,), "alt": (0x12,), "cmd": (0x5B, 0x5C)}
_WIN_IGNORED = {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3, 0xA4, 0xA5, 0x14, 0x90, 0x91}
_WIN_NAMES = {
    **{ord(c.upper()): c for c in _LETTERS},
    **{ord(c): c for c in _DIGITS},
    **{0x6F + n: f"f{n}" for n in range(1, 25)},  # F1 = 0x70
    0x20: "space",
}


class WindowsKeyboard:
    def __init__(self) -> None:
        self._get = ctypes.windll.user32.GetAsyncKeyState  # type: ignore[attr-defined]
        self._get.restype = ctypes.c_short
        self._get.argtypes = [ctypes.c_int]

    def _down(self, vk: int) -> bool:
        return bool(self._get(vk) & 0x8000)

    def snapshot(self) -> KeySnapshot:
        mods = frozenset(name for name, vks in _WIN_MODS.items() if any(self._down(v) for v in vks))
        keys = frozenset(
            _WIN_NAMES.get(vk, f"vk{vk}") for vk in range(0x08, 0xFF) if vk not in _WIN_IGNORED and self._down(vk)
        )
        return KeySnapshot(mods, keys)


_MAC_FLAGS = {"shift": 0x20000, "ctrl": 0x40000, "alt": 0x80000, "cmd": 0x100000}
_MAC_MOD_CODES = {54, 55, 56, 57, 58, 59, 60, 61, 62, 63}  # модификаторы, caps lock, fn
_MAC_CODES = {
    **dict(zip("asdfhgzxcvbqweryt", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 11, 12, 13, 14, 15, 16, 17), strict=True)),
    **dict(zip("123465", (18, 19, 20, 21, 22, 23), strict=True)),
    **dict(zip("9780", (25, 26, 28, 29), strict=True)),
    **dict(zip("ouiplkjnm", (31, 32, 34, 35, 37, 40, 38, 45, 46), strict=True)),
    "space": 49,
    **{"f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100, "f9": 101},
    **{"f10": 109, "f11": 103, "f12": 111, "f13": 105, "f14": 107, "f15": 113, "f16": 106, "f17": 64},
    **{"f18": 79, "f19": 80, "f20": 90},
}
_MAC_NAMES = {code: name for name, code in _MAC_CODES.items()}


_CORE_GRAPHICS = "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
INPUT_MONITORING_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_ListenEvent"


_activity: int | None = None  # токен «не засыпать» на Mac: живёт всю жизнь программы, без него система снова усыпит таймеры


def keep_awake() -> None:
    """macOS: пока окно не на виду (другое приложение на весь экран), система замедляет таймеры программы (App Nap) —
    опрос клавиш пропускает короткое зажатие, и диктовка не стартует. Просим систему считать эту работу
    пользовательской: таймеры идут как обычно, а спать компьютеру по-прежнему можно.

    Вызов идёт в отдельном потоке с запасом по времени: обращение к системе — только удобство, запуск
    программы не должен ждать его дольше нескольких секунд."""
    if not IS_MAC or _activity is not None:
        return
    worker = threading.Thread(target=_begin_activity, name="app-nap", daemon=True)
    worker.start()
    worker.join(5.0)  # система не отвечает — работаем без «activity», как до этого исправления


def _begin_activity() -> None:
    global _activity
    if _activity is not None:
        return
    try:
        from govorilka import objc_bridge

        objc = objc_bridge.runtime()
        process_info = objc_bridge.send(objc, objc.objc_getClass(b"NSProcessInfo"), "processInfo")
        reason = objc_bridge.send(
            objc, objc.objc_getClass(b"NSString"), "stringWithUTF8String:",
            ctypes.c_void_p, (ctypes.c_char_p,), (b"Govorilka hotkeys",),
        )
        # NSActivityUserInitiatedAllowingIdleSystemSleep: не спать и не засыпать по App Nap, но компьютеру спать можно
        token = objc_bridge.send(
            objc, process_info, "beginActivityWithOptions:reason:",
            ctypes.c_void_p, (ctypes.c_uint64, ctypes.c_void_p), (0x00EFFFFF, reason),
        )
        if not token:
            return
        retain = objc.objc_retain  # токен обязан жить у нас: без ссылки система сама снимет activity
        retain.restype = ctypes.c_void_p
        retain.argtypes = (ctypes.c_void_p,)
        _activity = int(retain(token))
    except Exception:  # noqa: BLE001 — это только удобство: сбой не должен помешать запуску горячей клавиши
        log.warning("Не получилось отключить усыпление таймеров — диктовка может не срабатывать в фоне", exc_info=True)


def input_monitoring_status() -> bool | None:
    """macOS: разрешила ли система читать клавиатуру («Мониторинг ввода»). None — не Mac или проверить нельзя.

    Без этого разрешения macOS может отдавать «ничего не нажато», и горячая клавиша молча не работает.
    """
    if not IS_MAC:
        return None
    try:
        preflight = ctypes.CDLL(_CORE_GRAPHICS).CGPreflightListenEventAccess
    except (OSError, AttributeError):
        return None
    preflight.restype = ctypes.c_bool
    return bool(preflight())


def request_input_monitoring() -> None:
    """Показывает системный запрос и добавляет Говорилку в список «Мониторинг ввода»."""
    if not IS_MAC:
        return
    try:
        request = ctypes.CDLL(_CORE_GRAPHICS).CGRequestListenEventAccess
        request.restype = ctypes.c_bool
        with _CG_LOCK:  # не одновременно с опросом клавиш из потока горячей клавиши
            request()
    except (OSError, AttributeError):
        log.warning("Не получилось запросить «Мониторинг ввода»")


def format_snapshot(snap: KeySnapshot, mac: bool = IS_MAC) -> str:
    """Что сейчас нажато, словами: для живой подсказки в настройках."""
    if not isinstance(snap, KeySnapshot):
        return "ничего"  # снимка нет — как пустой (клавиатура недоступна), а не AttributeError
    if not snap.mods and not snap.keys:
        return "ничего"
    names = (
        {"ctrl": "Control", "alt": "Option", "shift": "Shift", "cmd": "Command"}
        if mac
        else {"ctrl": "Ctrl", "alt": "Alt", "shift": "Shift", "cmd": "Win"}
    )
    parts = [names[m] for m in MODIFIERS if m in snap.mods]
    parts += sorted(k.upper() if k in KEYS else f"клавиша {k.removeprefix('vk')}" for k in snap.keys)
    return " + ".join(parts)


_CG_LOCK = threading.Lock()  # CoreGraphics из разных потоков одновременно не опрашиваем


class MacKeyboard:
    """CoreGraphics напрямую через ctypes: для опроса состояния клавиш Swift-помощник не нужен."""

    def __init__(self) -> None:
        cg = ctypes.CDLL(_CORE_GRAPHICS)
        self._flags = cg.CGEventSourceFlagsState
        self._flags.restype = ctypes.c_uint64
        self._flags.argtypes = [ctypes.c_int32]
        self._key = cg.CGEventSourceKeyState
        self._key.restype = ctypes.c_bool
        self._key.argtypes = [ctypes.c_int32, ctypes.c_uint16]

    # Фоновый опрос горячей клавиши («лёгкий»): пока не зажат ни один модификатор, остальные 128 клавиш не опрашиваем —
    # это 20 раз в секунду по 128 обращений к системе ни о чём. Настройки показывают все клавиши («полный» опрос).
    light = False

    _allowed: bool | None = None
    _checked_at = 0.0

    def _access(self) -> bool:
        """Есть ли «Мониторинг ввода». Без него каждый опрос клавиши — запрос к системе разрешений; такой поток
        запросов из двух потоков сразу ронял программу (сбой памяти внутри macOS). Нет разрешения — не опрашиваем,
        только раз в две секунды смотрим, не выдали ли его."""
        import time

        now = time.monotonic()
        if self._allowed is None or now - self._checked_at >= (30.0 if self._allowed else 2.0):
            self._allowed = input_monitoring_status() is not False
            self._checked_at = now
        return bool(self._allowed)

    def snapshot(self) -> KeySnapshot:
        with _CG_LOCK:  # опрос из потока горячей клавиши и из окна настроек — по очереди
            if not self._access():
                return KeySnapshot()
            flags = self._flags(0)  # kCGEventSourceStateCombinedSessionState
            mods = frozenset(name for name, bit in _MAC_FLAGS.items() if flags & bit)
            if self.light and not mods:
                return KeySnapshot(mods, frozenset())
            keys = frozenset(
                _MAC_NAMES.get(code, f"vk{code}")
                for code in range(0, 128)
                if code not in _MAC_MOD_CODES and self._key(0, code)
            )
            return KeySnapshot(mods, keys)


# Windows: какое сочетание переключает язык ввода ("1" Alt+Shift — по умолчанию, "2" Ctrl+Shift, "3" нет)
_WINDOWS_SWITCH = {"1": frozenset({"alt", "shift"}), "2": frozenset({"ctrl", "shift"})}


def windows_language_switch() -> frozenset[str] | None:
    """Модификаторы, которыми в Windows переключают язык ввода. None — не Windows, переключение выключено или не узнать."""
    if not IS_WINDOWS:
        return None
    import winreg

    value = None
    try:
        # типы winreg есть только под Windows: на других системах mypy видит голый модуль
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Keyboard Layout\Toggle") as key:  # type: ignore[attr-defined]
            for name in ("Language Hotkey", "Hotkey"):
                try:
                    value = str(winreg.QueryValueEx(key, name)[0])  # type: ignore[attr-defined]
                    break
                except FileNotFoundError:
                    continue
    except OSError:
        pass
    return _WINDOWS_SWITCH.get(value or "1")


def conflicts_with_language_switch(chord: Chord, switch: frozenset[str] | None) -> bool:
    """Комбинация из одних модификаторов совпадает с переключением языка: при записи сменится и раскладка."""
    if not isinstance(chord, Chord):
        return False
    return chord.key is None and switch is not None and chord.mods == switch


class LinuxKeyboard:
    """X11: читаем состояние клавиш через XQueryKeymap. Wayland без XWayland — честная ошибка.

    Xlib работает из любого потока под замком: XInitThreads нужно вызывать до первого открытия дисплея.
    """

    _lock = threading.Lock()
    _display = None
    _map: dict[int, str] = {}

    def __init__(self) -> None:
        import ctypes.util

        name = ctypes.util.find_library("X11") or "libX11.so.6"
        self._x11 = ctypes.CDLL(name)
        self._x11.XOpenDisplay.restype = ctypes.c_void_p
        self._x11.XKeysymToKeycode.restype = ctypes.c_ubyte
        self._x11.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        self._x11.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        with LinuxKeyboard._lock:
            if LinuxKeyboard._display is None:
                self._x11.XInitThreads()
                LinuxKeyboard._display = self._x11.XOpenDisplay(None)
                if not LinuxKeyboard._display:
                    raise RuntimeError("Не нашёлся X11 (на Wayland нужны XWayland или права на ввод)")
                LinuxKeyboard._map = self._build_map()

    def _build_map(self) -> dict[int, str]:
        display = LinuxKeyboard._display
        names = {
            "Control_L": "ctrl", "Control_R": "ctrl", "Shift_L": "shift", "Shift_R": "shift",
            "Alt_L": "alt", "Alt_R": "alt", "Super_L": "cmd", "Super_R": "cmd",
            "space": "space",
            **{c: c for c in _LETTERS},
            **{d: d for d in _DIGITS},
            **{f"f{n}": f"f{n}" for n in range(1, 25)},
        }
        keymap: dict[int, str] = {}
        for symbol, name in names.items():
            keysym = ord(symbol) if len(symbol) == 1 else {
                "Control_L": 0xFFE3, "Control_R": 0xFFE4, "Shift_L": 0xFFE1, "Shift_R": 0xFFE2,
                "Alt_L": 0xFFE9, "Alt_R": 0xFFEA, "Super_L": 0xFFEB, "Super_R": 0xFFEC, "space": 0x20,
            }.get(symbol, 0xFFBE + int(symbol[1:]) - 1 if symbol.startswith("f") else 0)
            code = self._x11.XKeysymToKeycode(display, keysym)
            if code and code not in keymap:
                keymap[code] = name
        return keymap

    def snapshot(self) -> KeySnapshot:
        buffer = ctypes.create_string_buffer(32)
        with LinuxKeyboard._lock:
            self._x11.XQueryKeymap(LinuxKeyboard._display, buffer)
        bits = buffer.raw
        mods: set[str] = set()
        keys: set[str] = set()
        for code, name in LinuxKeyboard._map.items():
            if bits[code >> 3] & (1 << (code & 7)):
                (mods if name in MODIFIERS else keys).add(name)
        return KeySnapshot(frozenset(mods), frozenset(keys))


def system_keyboard() -> Keyboard:
    if IS_WINDOWS:
        return WindowsKeyboard()
    if IS_MAC:
        return MacKeyboard()
    return LinuxKeyboard()


# ---------- фоновый опрос ----------


class HotkeyWatcher:
    """Поток, который следит за клавишами и вызывает on_trigger, когда комбинация сработала."""

    def __init__(
        self,
        on_trigger: Callable[[], None],
        on_error: Callable[[str], None] = lambda _: None,
        keyboard: Keyboard | None = None,
        clock: Callable[[], float] | None = None,
        on_release: Callable[[], None] = lambda: None,
        on_dictate_start: Callable[[], None] = lambda: None,
        on_dictate_stop: Callable[[bool], None] = lambda _cancelled: None,
        external_ticks: bool = False,
    ) -> None:
        import time

        # обработчики/часы мусором: тихие заглушки и настоящие monotonic, а не TypeError из tick() до try
        self._on_trigger = on_trigger if callable(on_trigger) else (lambda: None)
        self._on_error = on_error if callable(on_error) else (lambda _text: None)
        # После срабатывания ждём, когда отпустят все клавиши: так работает жест кругового меню
        # «зажал → навёл мышь на сектор → отпустил».
        self._on_release = on_release if callable(on_release) else (lambda: None)
        self._awaiting_release = False
        self._keyboard = keyboard
        self._clock = clock if callable(clock) else time.monotonic
        self._detector: HotkeyDetector | None = None
        # Диктовка: своя комбинация. Начало — после короткого удержания, конец — как только её отпустили
        # (а не когда отпущено всё). Если, держа её, начали печатать, это не диктовка: отменяем.
        self._dictation: HotkeyDetector | None = None
        self._dictating = False
        self._on_dictate_start = on_dictate_start if callable(on_dictate_start) else (lambda: None)
        self._on_dictate_stop = on_dictate_stop if callable(on_dictate_stop) else (lambda _cancelled: None)
        self._paused = threading.Event()  # пока в настройках записывают новую комбинацию, старая не должна срабатывать
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="hotkey-watcher", daemon=True)
        # Mac: клавиатуру можно опрашивать только из главного потока — из фонового новые macOS прерывают программу
        # (Aborted / сбой памяти, как только окно обрабатывает щелчок). Тогда опрос ведёт таймер окна: tick().
        self.needs_ticks = external_ticks
        self._last_snap = KeySnapshot()
        self._reported = False
        self._failures = 0
        self._retry_at = 0.0

    def start(self) -> None:
        keep_awake()  # Mac: без этого опрос клавиш засыпает вместе с программой, когда окно не на виду
        if not self.needs_ticks:
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=2)

    def pause(self) -> None:
        self._paused.set()
        self._cancel_dictation()  # пока опрос стоит, отпускания клавиш не увидим: идущую диктовку отменяем сразу

    def _cancel_dictation(self) -> None:
        """Диктовку, которая шла, отменяем: иначе микрофон писал бы до предела в 2 минуты, а потом вставил текст
        туда, где окажется курсор."""
        if self._dictating:
            self._dictating = False
            self._call(lambda: self._on_dictate_stop(True))

    def resume(self) -> None:
        with self._lock:  # начинаем с чистого листа: клавиши, зажатые во время паузы, не считаются нажатием
            if self._detector is not None:
                self._detector = HotkeyDetector(self._detector.chord, self._detector.hold_s)
            if self._dictation is not None:
                self._dictation = HotkeyDetector(self._dictation.chord, self._dictation.hold_s)
        self._paused.clear()

    def set_chord(self, chord: Chord | None) -> None:
        """None выключает горячую клавишу."""
        with self._lock:
            self._detector = HotkeyDetector(chord) if chord else None

    def set_dictation_chord(self, chord: Chord | None) -> None:
        """Комбинация диктовки; None выключает диктовку."""
        with self._lock:
            self._dictation = HotkeyDetector(chord, DICTATION_HOLD_S) if chord else None
        if chord is None:
            self._cancel_dictation()

    def wait_released(self, timeout: float = 1.5) -> None:
        """Ждёт, пока отпустят модификаторы: вставка Ctrl+V при зажатом Win открыла бы журнал буфера обмена.
        Смотрит на последний опрос, а не опрашивает сам: на Mac клавиатуру читают только из главного потока."""
        import time

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if not self._last_snap.mods:
                return
            time.sleep(POLL_S)

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            self.tick()

    def tick(self) -> None:
        """Один опрос клавиатуры. В потоке (Windows) — 20 раз в секунду, на Mac — из таймера окна."""
        if self._stop.is_set() or self._clock() < self._retry_at:
            return
        with self._lock:
            detector, dictation = self._detector, self._dictation
        if (detector is None and dictation is None) or self._paused.is_set():
            return
        try:
            if self._keyboard is None:
                self._keyboard = system_keyboard()
                if hasattr(self._keyboard, "light"):
                    self._keyboard.light = True  # Mac: не опрашивать все клавиши, пока нет модификаторов
            snap = self._keyboard.snapshot()
            self._last_snap = snap
            now = self._clock()
            fired = detector.update(snap, now) if detector is not None else False
            if dictation is not None:
                self._watch_dictation(dictation, snap, now)
        except Exception:  # noqa: BLE001 — опрос не должен умирать молча, но и не должен падать
            self._failures += 1
            if self._failures == 1 or self._failures % 30 == 0:  # раз в минуту, а не каждые две секунды
                log.exception("Не получается читать состояние клавиш (подряд сбоев: %d)", self._failures)
            if not self._reported:
                self._reported = True
                self._on_error("Горячая клавиша не работает: не получается читать клавиши, подробности в журнале govorilka.log")
            self._retry_at = self._clock() + 2.0
            return
        if fired:
            self._awaiting_release = True
            try:
                self._on_trigger()
            except Exception:
                log.exception("Ошибка в обработчике горячей клавиши")
        elif self._awaiting_release and not snap.mods and not snap.keys:
            self._awaiting_release = False
            try:
                self._on_release()
            except Exception:
                log.exception("Ошибка в обработчике отпускания горячей клавиши")

    def _watch_dictation(self, detector: HotkeyDetector, snap: KeySnapshot, now: float) -> None:
        chord = detector.chord
        if detector.update(snap, now):
            self._dictating = True
            self._call(self._on_dictate_start)
            return
        if not self._dictating:
            return
        typing = chord.key is None and bool(snap.keys)  # держа модификаторы, нажали букву: это сочетание, не диктовка
        if typing or not chord_held(chord, snap):
            self._dictating = False
            self._call(lambda: self._on_dictate_stop(typing))

    @staticmethod
    def _call(handler: Callable[[], None]) -> None:
        try:
            handler()
        except Exception:
            log.exception("Ошибка в обработчике диктовки")
