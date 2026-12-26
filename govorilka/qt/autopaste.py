"""Вставить разговор в чат нейросети, как только он откроется в браузере (Windows, macOS и Linux).

Веб-чаты не умеют принимать длинный текст снаружи. Поэтому Говорилка кладёт разговор в буфер обмена, открывает чат
и ждёт, пока впереди окажется окно браузера с этим чатом (по заголовку вкладки: «ChatGPT», «Gemini», «DeepSeek»…).
Когда страница загрузилась, Говорилка ставит курсор в поле ввода чата через специальные возможности системы
(Windows — UI Automation, macOS — Accessibility API: не все чаты ставят курсор сами, DeepSeek например)
и нажимает Ctrl+V (на Mac ⌘V).
Enter не нажимает никогда: отправляете вы сами, посмотрев текст.

Вход в аккаунт. Если вместо чата открылась страница входа («Вход — Google Аккаунты», «Log in — OpenAI»), ждём:
после входа браузер вернётся в чат, и текст вставится тогда. Если чат открылся без входа и разговор уже вставился,
а потом человек ушёл входить — после возвращения в чат вставляем ещё раз (прежняя вставка пропала вместе со страницей).

Осторожно, чтобы не вставить не туда: только когда впереди именно окно этого чата, и не позже пяти минут.

macOS разрешает нажимать клавиши за пользователя только программам с «Универсальным доступом»
(Настройки → Конфиденциальность и безопасность → Универсальный доступ). Без него вставки не будет, разговор
остаётся в буфере, а окно подскажет, где включить.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import time
from collections.abc import Callable

log = logging.getLogger(__name__)

WAIT_S = 300.0  # пять минут: хватит, чтобы войти в аккаунт, даже с кодом из почты
SETTLE_S = 2.5  # страница чата успевает загрузиться и поставить курсор в поле ввода
POLL_S = 1.0 if sys.platform == "darwin" else 0.4  # на Mac каждый опрос — запуск osascript, не чаще раза в секунду
VK_CONTROL, VK_V, KEYUP = 0x11, 0x56, 0x0002

# как узнать вкладку чата по заголовку окна браузера
TITLES: dict[str, tuple[str, ...]] = {
    "chatgpt": ("chatgpt",),
    "claude": ("claude",),
    "gemini": ("gemini",),
    "deepseek": ("deepseek",),
    "gigachat": ("gigachat", "гигачат"),
    "alice": ("алиса", "alice"),
}
# страница входа: после неё браузер вернётся в чат — тогда и вставим
LOGIN_MARKERS = ("вход", "войти", "log in", "login", "sign in", "sign up", "регистрац", "аккаунт", "account", "auth")


class NoPermissionError(RuntimeError):
    """macOS не дал нажать клавиши: нет «Универсального доступа»."""


def supported() -> bool:
    return sys.platform in ("win32", "darwin") or sys.platform.startswith("linux")


def matches(title: str, target: str) -> bool:
    if not isinstance(title, str) or not isinstance(target, str):
        return False  # заголовок/цель не строкой: не совпало, а не TypeError на нехешируемой цели
    lowered = title.lower()
    return any(marker in lowered for marker in TITLES.get(target, ()))


def is_login(title: str) -> bool:
    if not isinstance(title, str):
        return False
    lowered = title.lower()
    return any(marker in lowered for marker in LOGIN_MARKERS)


# ---------- Windows ----------


def _windows_title() -> str:
    user32 = ctypes.windll.user32
    hwnd = user32.GetForegroundWindow()
    length = user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


# поле ввода чата: «Message DeepSeek», «Спросите ChatGPT», «Enter a prompt here»… Адресную строку браузера не трогаем
_INPUT_HINTS = ("message", "сообщ", "спрос", "ask", "prompt", "запрос", "введите", "напишите", "chat", "чат")
_BROWSER_UI = ("адресн", "address", "omnibox", "search bar", "строка поиска")
UIA_EDIT, UIA_CONTROL_TYPE, UIA_DESCENDANTS = 50004, 30003, 4
WIDE_INPUT = 500  # поле ввода чата широкое; поля логина и поиска уже


def _windows_focus_input(attempts: int = 8) -> bool:
    """Ставит курсор в поле ввода чата во окне впереди. True — нашли и поставили.
    Браузер отдаёт содержимое страницы специальным возможностям не сразу, а после первого запроса — поэтому повторяем."""
    import comtypes
    import comtypes.client

    comtypes.CoInitialize()
    try:
        comtypes.client.GetModule("UIAutomationCore.dll")
        from comtypes.gen.UIAutomationClient import CUIAutomation, IUIAutomation

        automation = comtypes.client.CreateObject(CUIAutomation, interface=IUIAutomation)
        root = automation.ElementFromHandle(ctypes.windll.user32.GetForegroundWindow())
        condition = automation.CreatePropertyCondition(UIA_CONTROL_TYPE, UIA_EDIT)
        for _ in range(attempts):
            best, best_score = None, -1
            found = root.FindAll(UIA_DESCENDANTS, condition)
            for i in range(found.Length):
                element = found.GetElement(i)
                name = (element.CurrentName or "").lower()
                if any(marker in name for marker in _BROWSER_UI) or not element.CurrentIsKeyboardFocusable:
                    continue
                box = element.CurrentBoundingRectangle
                width = box.right - box.left
                hinted = any(h in name for h in _INPUT_HINTS)
                if not hinted and width < WIDE_INPUT:
                    continue  # узкое поле без подсказки — скорее email на странице входа, туда разговор не вставляем
                score = width + (10_000 if hinted else 0)
                if score > best_score:
                    best, best_score = element, score
            if best is not None:
                best.SetFocus()
                return True
            time.sleep(0.4)
        return False
    finally:
        comtypes.CoUninitialize()


class NoInputError(RuntimeError):
    """Поле ввода чата не нашлось (страница ошибки, вход в аккаунт): вставлять некуда."""


def _windows_paste(still_there: Callable[[], bool] = lambda: True) -> None:
    try:
        found = _windows_focus_input()
    except Exception as exc:  # noqa: BLE001 — поиск поля не удался: вслепую не вставляем, разговор остаётся в буфере
        log.warning("Не искал поле ввода через UI Automation: %s", exc)
        found = False
    if not found:
        raise NoInputError("поле ввода чата не нашлось")
    if not still_there():  # пока искали поле, впереди оказалось другое окно: туда разговор не вставляем
        raise NoInputError("окно чата ушло назад")
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 0, 0)
    user32.keybd_event(VK_V, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)


def _linux_title() -> str:
    """Заголовок окна впереди на Linux. X11 отдаёт его через xdotool; Wayland заголовков чужих окон не показывает
    (вставка всё равно сработает по Ctrl+V, но ждать именно окно чата не выйдет) — возвращаем пустую строку."""
    import shutil
    import subprocess

    if not shutil.which("xdotool"):
        return ""
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowname"],  # noqa: S603 — известная утилита
            capture_output=True, text=True, timeout=2, check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


_LINUX_PASTE_TOOLS = (
    ("xdotool", ["xdotool", "key", "--clearmodifiers", "ctrl+v"]),
    ("wtype", ["wtype", "-M", "ctrl", "-k", "v", "-m", "ctrl"]),
    ("ydotool", ["ydotool", "key", "29:1", "47:1", "47:0", "29:0"]),
)


def _linux_paste_tool() -> str | None:
    """Первая установленная утилита вставки под Linux; нет ни одной — None (аудит C-04)."""
    import shutil

    return next((tool for tool, _args in _LINUX_PASTE_TOOLS if shutil.which(tool)), None)


def _linux_paste(still_there: Callable[[], bool] = lambda: True) -> None:
    """Linux: Ctrl+V утилитой, которая умеет слать клавиши (X11 или Wayland). Ничего нет — просьба нажать самому."""
    import shutil
    import subprocess

    for tool, args in _LINUX_PASTE_TOOLS:
        if shutil.which(tool):
            if not still_there():  # пока выбирали утилиту, впереди могло оказаться другое окно: туда не вставляем
                raise NoInputError("окно чата ушло назад")
            result = subprocess.run(args, capture_output=True, text=True, timeout=10, check=False)
            if result.returncode == 0:
                return
            log.warning("%s не вставил текст: %s", tool, result.stderr.strip()[:200])
    raise NoInputError("не нашлось xdotool/wtype/ydotool для вставки")


def paste_at_cursor() -> None:
    """Диктовка: Ctrl+V (⌘V) туда, где сейчас курсор, в любом приложении — браузер, Claude, Discord, Telegram, Word.
    Mac без «Универсального доступа» — NoPermissionError (текст остаётся в буфере)."""
    if sys.platform == "darwin":
        from govorilka import mac_ax

        try:
            mac_ax.press_paste()
        except mac_ax.NotTrustedError as exc:
            raise NoPermissionError(str(exc)) from exc
        return
    if sys.platform.startswith("linux"):
        _linux_paste()
        return
    user32 = ctypes.windll.user32
    user32.keybd_event(VK_CONTROL, 0, 0, 0)
    user32.keybd_event(VK_V, 0, 0, 0)
    user32.keybd_event(VK_V, 0, KEYUP, 0)
    user32.keybd_event(VK_CONTROL, 0, KEYUP, 0)


# ---------- macOS ----------

def _mac_title() -> str:
    """Заголовок окна впереди через специальные возможности macOS (без AppleScript и «Автоматизации»)."""
    from govorilka import mac_ax

    try:
        return mac_ax.front_window_title()
    except mac_ax.NotTrustedError as exc:
        raise NoPermissionError(str(exc)) from exc


def _mac_paste(still_there: Callable[[], bool] = lambda: True) -> None:
    """Курсор в поле ввода чата, потом ⌘V. Поля не нашли — вставлять некуда (страница входа, ошибка)."""
    from govorilka import mac_ax

    try:
        found = mac_ax.focus_chat_input()
    except mac_ax.NotTrustedError as exc:
        raise NoPermissionError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 — поиск поля не удался: вслепую не вставляем, разговор остаётся в буфере
        log.warning("Не искал поле ввода через специальные возможности: %s", exc)
        found = False
    if not found:
        raise NoInputError("поле ввода чата не нашлось")
    if not still_there():  # пока искали поле, впереди оказалось другое окно (мессенджер): туда не вставляем
        raise NoInputError("окно чата ушло назад")
    mac_ax.press_paste()


# ---------- ожидание ----------


def paste_when_ready(
    target: str,
    title: Callable[[], str] | None = None,  # подменяются в тестах
    paste: Callable[[], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Ждёт окно чата впереди и вставляет. Возвращает, сколько раз вставил (0 — не дождались).
    Блокирует: зовите из фонового потока. NoPermissionError — на Mac нет «Универсального доступа»."""
    mac = sys.platform == "darwin"
    linux = sys.platform.startswith("linux")
    if linux and title is None and os.environ.get("WAYLAND_DISPLAY") and not os.environ.get("DISPLAY"):
        # Wayland без XWayland: заголовки чужих окон не прочитать — окно чата никогда не «найдётся»,
        # и пять минут ожидания были бы тихим отказом без объяснения (аудит C-04)
        raise NoInputError(
            "сессия Wayland без XWayland: Говорилка не видит заголовки окон и не дождётся именно окно чата; "
            "разговор остался в буфере — нажмите Ctrl+V в чате вручную")
    if linux and paste is None and _linux_paste_tool() is None:
        raise NoInputError("не нашлось xdotool/wtype/ydotool для вставки: разговор остался в буфере — нажмите Ctrl+V в чате вручную")
    title = title or (_mac_title if mac else _linux_title if linux else _windows_title)
    if paste is None:
        native = _mac_paste if mac else _linux_paste if linux else _windows_paste
        paste = lambda: native(lambda: matches(title(), target) and not is_login(title()))  # noqa: E731
    deadline = clock() + WAIT_S
    seen_at: float | None = None
    pasted = 0
    login_after_paste = False
    while clock() < deadline:
        try:
            current = title()
        except OSError as exc:  # окно сменилось на ходу — просто спросим ещё раз
            log.debug("Не прочитал заголовок окна: %s", exc)
            current = ""
        if matches(current, target) and not is_login(current):
            seen_at = seen_at if seen_at is not None else clock()
            ready = clock() - seen_at >= SETTLE_S
            if ready and (pasted == 0 or login_after_paste):
                try:
                    paste()
                except NoInputError:  # страница ещё не та (ошибка, вход) — подождём, вдруг человек войдёт
                    seen_at = clock() + 5.0  # не долбим каждые полсекунды
                    sleep(POLL_S)
                    continue
                pasted += 1
                login_after_paste = False
                log.info("Вставил разговор в %s (%d-й раз)", target, pasted)
                if pasted >= 2:
                    return pasted  # после входа вставили — больше не трогаем
        else:
            seen_at = None  # другое окно или страница входа — в чужое окно не вставляем
            if pasted and is_login(current):
                login_after_paste = True  # ушли входить: вставленное пропадёт, после входа вставим снова
        sleep(POLL_S)
    if not pasted:
        log.info("Окно %s так и не оказалось впереди — разговор остался в буфере", target)
    return pasted


def start(target: str, on_no_permission: Callable[[], None] = lambda: None) -> None:
    """Запускает ожидание в фоне. on_no_permission зовётся из фонового потока (на Mac без «Универсального доступа»)."""
    if not supported() or not isinstance(target, str) or target not in TITLES:
        return  # цель не строкой: ждать нечего (нехешируемый тип ронял проверку в словаре)

    def run() -> None:
        try:
            paste_when_ready(target)
        except NoPermissionError:
            log.info("macOS не дал вставить: нет «Универсального доступа»")
            on_no_permission()
        except NoInputError as exc:
            log.info("Автовставка недоступна: %s", exc)  # причину человек увидит плашкой, а не только в журнале (аудит C-04)
            on_no_permission()
        except Exception:  # noqa: BLE001 — вставка лишь удобство: её сбой не должен ничего ронять
            log.exception("Автовставка не сработала")

    threading.Thread(target=run, name="autopaste", daemon=True).start()
