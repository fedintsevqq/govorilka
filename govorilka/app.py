"""Точка входа Говорилки: настройка журнала и запуск интерфейса (Qt) или самопроверки."""

from __future__ import annotations

import errno
import logging
import os
import sys
import threading
from pathlib import Path

from govorilka.config import DATA_DIR, FROZEN

BACKGROUND_FLAG = "--background"
_KEEP_ALIVE: list[object] = []  # ссылки на объекты, которые обязаны пережить функцию


def setup_logging() -> None:
    log_format = "%(asctime)s %(levelname)s %(name)s: %(message)s"
    # у оконного .exe и у pythonw нет stdout/stderr, а прогресс-бар скачивания модели пишет в stderr
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
    if FROZEN:
        os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
        # у собранного приложения нет консоли — пишем лог в файл, чтобы было что прислать при сбое
        from logging.handlers import RotatingFileHandler

        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            # лог не растёт бесконечно: 3 файла по 2 МБ хватает, чтобы разобрать любую проблему
            handler = RotatingFileHandler(DATA_DIR / "govorilka.log", maxBytes=2_000_000, backupCount=3,
                                          encoding="utf-8")
        except OSError as exc:
            # папка данных недоступна (нет прав, кончилось место): работаем без файла журнала,
            # иначе собранное приложение умирало бы до того, как успело что-то сказать
            logging.basicConfig(level=logging.INFO, format=log_format)
            logging.getLogger(__name__).warning("Журнал в файл не пишется, папка данных недоступна: %s", exc)
        else:
            logging.basicConfig(level=logging.INFO, format=log_format, handlers=[handler])
            enable_crash_trace()
    else:
        logging.basicConfig(level=logging.INFO, format=log_format)
    # исключение в фоновом потоке не должно пропасть молча: пишем его в журнал с полным стеком
    threading.excepthook = lambda args: logging.getLogger("thread").error(
        "Необработанная ошибка в потоке %s", args.thread.name if args.thread else "?",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )


def enable_crash_trace() -> None:
    """Если программа падает целиком (сбой памяти, abort), Python успевает записать, где был каждый поток, в crash.log:
    отчёт macOS и Windows этого не показывает. Файл держим открытым всё время работы — так требует faulthandler."""
    import faulthandler
    import time

    try:
        path = DATA_DIR / "crash.log"
        if path.exists() and path.stat().st_size > 1_000_000:  # старые сбои не копим бесконечно
            path.unlink()
        trace = open(path, "a", encoding="utf-8")  # noqa: SIM115 — живёт до конца процесса
        trace.write(f"\n=== запуск {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        trace.flush()
        faulthandler.enable(file=trace, all_threads=True)
    except OSError:
        logging.getLogger(__name__).exception("Не включил запись сбоев")


def startup_failure_text(exc: BaseException) -> str:
    """Что показать человеку, если программа не смогла запуститься."""
    if not isinstance(exc, BaseException):
        cause = "произошла ошибка при запуске"  # не исключение — честно без подробностей, а не «NoneType: None»
    elif isinstance(exc, OSError):
        # Самая частая причина — недоступная папка данных (сюда же падает первый экземпляр
        # при правах или файле вместо папки). Английский strerror системы не показываем.
        if exc.errno == errno.ENOSPC:
            cause = "не хватило места на диске"
        elif exc.errno in (errno.EACCES, errno.EPERM):
            cause = "нет прав на папку данных"
        elif exc.errno == errno.ENOTDIR:
            cause = "место для данных занято файлом, а не папкой"
        elif exc.errno == errno.ENOENT:
            cause = "не нашлась папка данных"
        else:
            cause = "не получилось открыть папку данных"
        if exc.filename:
            cause += f" («{exc.filename}»)"
    else:
        cause = f"{type(exc).__name__}: {exc}"
    return ("Говорилка не смогла запуститься.\n\n"
            f"{cause}\n\n"
            "Чаще всего это занятое или недоступное место для данных: проверьте свободное место на диске, "
            "права на папку данных и переменную GOVORILKA_DATA_DIR.")


def show_startup_failure(text: str) -> None:
    """Системное окно с причиной: у оконного .exe нет консоли, и без него сбой выглядит как «не открывается»."""
    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        # приложение нельзя создавать «на время»: без живой ссылки окно исчезло бы вместе с объектом
        _KEEP_ALIVE.append(QApplication.instance() or QApplication([]))
        QMessageBox.critical(None, "Говорилка не запустилась", text)
    except Exception:  # noqa: BLE001 — окна может не быть вовсе (сломанная установка Qt, нет экрана)
        print(text, file=sys.stderr or sys.stdout)


def main() -> None:
    try:
        _start()
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001 — любая причина обязана дойти до человека, а не умереть в пустоту
        logging.getLogger(__name__).exception("Говорилка не запустилась")
        show_startup_failure(startup_failure_text(exc))
        sys.exit(1)


def _start() -> None:
    setup_logging()
    from govorilka import net

    net.use_system_certificates()  # до первого запроса: модели качает и huggingface_hub, у него свои сертификаты
    if len(sys.argv) == 3 and sys.argv[1] == "--selftest":
        from govorilka.selftest import run

        sys.exit(run(Path(sys.argv[2])))
    if len(sys.argv) == 2 and sys.argv[1] == "--selftest-ui":
        from govorilka.selftest import run_ui

        sys.exit(run_ui())
    from govorilka import version
    from govorilka.qt.app import run

    logging.getLogger(__name__).info("Говорилка %s, %s", version.VERSION, sys.platform)  # версия нужна в любом отчёте о сбое
    from govorilka.installer import UPDATED_FLAG

    sys.exit(run(background=BACKGROUND_FLAG in sys.argv, updated=UPDATED_FLAG in sys.argv, live_check="--selftest-live" in sys.argv))


if __name__ == "__main__":
    main()
