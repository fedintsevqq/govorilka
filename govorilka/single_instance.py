"""Один экземпляр приложения.

Если Говорилка уже запущена (например, свёрнута в фоне после автозапуска), повторный запуск
не открывает вторую копию, а просит первую показать окно. Две копии боролись бы за горячую клавишу
и за микрофон.

Кто первый, решает замок на файле в папке данных: система снимает его сама, даже если программа упала.
Порт для просьбы «покажись» выбирается свободный и записывается рядом. Раньше порт был фиксированный,
и если его занимала посторонняя программа, Говорилка считала себя уже запущенной и молча закрывалась.
"""

from __future__ import annotations

import logging
import os
import socket
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from govorilka.config import DATA_DIR

log = logging.getLogger(__name__)

SHOW = b"show\n"
ACCEPT_TIMEOUT_S = 0.5  # как часто поток приёма проверяет, не пора ли завершиться
LOCK_NAME = "govorilka.lock"
PORT_NAME = "govorilka.port"
LOCK_RETRY_S = 0.3


def _try_lock(handle) -> bool:  # noqa: ANN001 — открытый файл
    try:
        if sys.platform == "win32":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _lock_with_retry(handle) -> bool:  # noqa: ANN001
    """Если прежняя копия только что упала, система снимает её замок за несколько миллисекунд: чуть подождём."""
    deadline = time.monotonic() + LOCK_RETRY_S
    while True:
        if _try_lock(handle):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


class InstanceLock:
    def __init__(  # noqa: PLR0913
        self, handle, server: socket.socket, stop: threading.Event, thread: threading.Thread, port_file: Path  # noqa: ANN001
    ) -> None:
        self._handle = handle
        self._port_file = port_file
        self._server = server
        self._stop = stop
        self._thread = thread

    def close(self) -> None:
        """Освобождает замок и порт. Поток приёма ждём: close() сокета не будит accept() на macOS и Linux."""
        self._stop.set()
        self._thread.join(timeout=2)
        try:
            self._port_file.unlink(missing_ok=True)
        except OSError:
            pass
        for resource in (self._server, self._handle):
            try:
                resource.close()  # закрытие файла снимает и замок
            except OSError:
                pass


def _fallback_folder() -> Path:
    """Временная папка замка: ОДНА И ТА ЖЕ у всех запусков этого пользователя.

    Случайная папка (mkdtemp) на каждый запуск ломала бы взаимное исключение: вторая копия
    искала бы замок в своей папке, не находила — и обе Говорилки стартовали разом."""
    suffix = ""
    getuid = getattr(os, "getuid", None)
    if callable(getuid):
        suffix = str(getuid())
    else:  # Windows: uid нет — в суффиксе достаточно имени пользователя
        import getpass

        try:
            suffix = (getpass.getuser() or "").replace("\\", "_").replace("/", "_")
        except Exception:  # noqa: BLE001 — имя не узнали: папка общая, замок всё равно лучше случайной
            suffix = ""
    folder = Path(tempfile.gettempdir()) / (f"govorilka-instance-{suffix}" if suffix else "govorilka-instance")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError:
        return Path(tempfile.gettempdir())  # папку создать нельзя: замок — прямо в корне временной
    return folder


def acquire(
    on_show: Callable[[], None], folder: Path | None = None, notify_existing: bool = True
) -> InstanceLock | None:
    """Замок, если мы первый экземпляр. None — уже запущена другая копия (ей отправлено «покажись»)."""
    if not callable(on_show):
        def on_show() -> None:  # обработчик «покажись» мусором: замок наш, поток не умрёт от вызова числа
            return None
    folder = folder or DATA_DIR
    try:
        folder = Path(folder)  # путь строкой от вызывающего — нормализуем, а не падаем на mkdir
    except (TypeError, ValueError):
        folder = DATA_DIR
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handle = open(folder / LOCK_NAME, "a+b")  # noqa: SIM115 — держим открытым, пока живёт программа
    except OSError:
        # папка данных оказалась файлом или недоступна: запуск не должен падать сырым FileExistsError —
        # замок переезжает во временную папку, вторая копия там же его и найдёт
        log.warning("Не получилось открыть папку данных %s: беру временную для замка от второй копии", folder)
        folder = _fallback_folder()
        try:
            handle = open(folder / LOCK_NAME, "a+b")  # noqa: SIM115
        except OSError:
            # и там замок открыть нельзя: анонимный файл — запуск не падает сырым OSError,
            # вторая копия такой замок не увидит, но это лучше падения при старте
            log.warning("Не получилось открыть замок и во временной папке %s: беру анонимный файл", folder)
            handle = tempfile.TemporaryFile()  # noqa: SIM115
    if not _lock_with_retry(handle):
        handle.close()
        if notify_existing:
            _ask_to_show(folder)
        return None
    port_file = folder / PORT_NAME
    port_file.unlink(missing_ok=True)  # файл от упавшей копии мог указывать на порт, который теперь чужой
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        server.bind(("127.0.0.1", 0))  # любой свободный порт, только локально
        server.listen(4)
        server.settimeout(ACCEPT_TIMEOUT_S)
        port_file.write_text(str(server.getsockname()[1]), encoding="ascii")
    except OSError:
        # без канала «покажись» всё равно работаем: замок уже наш, вторую копию он не пустит
        log.exception("Не получилось открыть канал для второй копии")
    stop = threading.Event()
    thread = threading.Thread(target=_serve, args=(server, on_show, stop), name="single-instance", daemon=True)
    thread.start()
    return InstanceLock(handle, server, stop, thread, port_file)


def _ask_to_show(folder: Path) -> None:
    try:
        port = int((Path(folder) / PORT_NAME).read_text(encoding="ascii").strip())  # путь строкой — норма; мусором — TypeError ниже в общий отказ
        if not 0 < port < 65536:
            raise ValueError(f"порт вне диапазона: {port}")  # мусор в файле: OverflowError ронял второй запуск
        with socket.create_connection(("127.0.0.1", port), timeout=1.0) as conn:
            conn.sendall(SHOW)
    except (OSError, TypeError, ValueError, OverflowError):
        log.info("Другая копия запущена, но не ответила на просьбу показать окно")


def _serve(server: socket.socket, on_show: Callable[[], None], stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        except OSError:
            return  # сокет закрыт или так и не открылся
        with conn:
            try:
                conn.settimeout(1.0)
                if conn.recv(16).startswith(b"show"):
                    try:
                        on_show()
                    except Exception:  # noqa: BLE001 — окно не поднялось: канал «покажись» не должен умирать
                        log.exception("Не показал окно по просьбе второй копии")
            except (OSError, TimeoutError):
                continue


# Версии до 0.2.2 искали вторую копию по этому порту. Если он занят, скорее всего, ещё работает старая
# Говорилка: она не видит замок новой, и горячая клавиша сработает в обеих. Проверка ничего не меняет,
# только подсказывает закрыть старую версию.
LEGACY_PORT = 47653


def legacy_instance_suspected(port: int = LEGACY_PORT) -> bool:
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        return False  # порт мусором/вне диапазона: старого экземпляра нет, а не TypeError/OverflowError из bind
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind(("127.0.0.1", port))
        return False
    except OSError:
        return True
    finally:
        probe.close()
