"""Значок в строке меню macOS и в трее Windows.

Состояния: ожидание, запись (красный), пауза (янтарный). Меню собирается заново при каждом открытии,
поэтому пункты всегда соответствуют состоянию: «Начать запись» или «Остановить», «Пауза» или «Продолжить».
На Windows щелчок по значку показывает окно, на macOS щелчок открывает меню (так принято в строке меню).
"""

from __future__ import annotations

import logging
import sys

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction, QIcon
from PySide6.QtWidgets import QMenu, QSystemTrayIcon

from govorilka.config import ASSETS_DIR
from govorilka.qt.backend import Backend

log = logging.getLogger(__name__)
IS_MAC = sys.platform == "darwin"


def tray_icon(state: str) -> QIcon:
    icon = _tray_icon(state)
    if icon.isNull():
        log.warning("Нет файла значка для трея (%s): папка %s", state, ASSETS_DIR)
    return icon


def _tray_icon(state: str) -> QIcon:
    """Иконка под состояние. На Mac ожидание — «шаблон»: система сама красит её под тему строки меню."""
    if state in ("recording", "paused"):
        return QIcon(str(ASSETS_DIR / f"tray-{state}-disc.png"))
    if IS_MAC:
        icon = QIcon(str(ASSETS_DIR / "tray-idle-template.png"))
        icon.setIsMask(True)
        return icon
    return QIcon(str(ASSETS_DIR / "icon.png"))  # цветной знак виден и на светлой, и на тёмной панели задач


class Tray(QObject):
    def __init__(self, backend: Backend, show_window, open_settings, quit_app, parent: QObject | None = None) -> None:  # noqa: ANN001
        super().__init__(parent)
        self._backend = backend
        # колбэки мусором: тихие заглушки, а не TypeError при клике по меню
        self._show_window = show_window if callable(show_window) else (lambda: None)
        self._open_settings = open_settings if callable(open_settings) else (lambda: None)
        self._quit = quit_app if callable(quit_app) else (lambda: None)
        self._icon = QSystemTrayIcon(tray_icon("idle"), self)
        self._icon.setToolTip("Говорилка")
        self._menu = QMenu()
        self._menu.aboutToShow.connect(self._rebuild)
        self._icon.setContextMenu(self._menu)
        self._icon.activated.connect(self._on_activated)
        self._hint_shown = False
        # сигналы бэкенда мусором: без подписки, а не AttributeError в конструкторе
        for signal_name, slot in (
            ("stateChanged", self._on_state),
            ("hiddenToTray", self._explain_once),
            ("trayNotice", self._show_notice),
            ("elapsedChanged", self._update_tooltip),
        ):
            connect = getattr(getattr(backend, signal_name, None), "connect", None)
            if callable(connect):
                try:
                    connect(slot)
                except (RuntimeError, TypeError):
                    log.warning("Трей: не подписался на %s", signal_name)
        self._rebuild()

    @staticmethod
    def available() -> bool:
        return QSystemTrayIcon.isSystemTrayAvailable()

    def show(self) -> None:
        self._icon.show()

    def hide(self) -> None:
        self._icon.hide()

    # ---------- меню ----------

    def _action(self, text: str, slot, enabled: bool = True) -> QAction:  # noqa: ANN001
        action = QAction(text, self._menu)
        action.setEnabled(enabled)

        def run() -> None:
            try:
                slot()
            except Exception:  # действие мусором/сбоем не роняет приложение из слота Qt
                log.exception("Трей: действие «%s» не выполнилось", text)

        action.triggered.connect(lambda _checked=False: run())
        self._menu.addAction(action)
        return action

    def _screen_enabled(self) -> bool:
        """Запись экрана по настройкам бэкенда (мусором — выключена): единый источник с чипом и настройками."""
        settings = getattr(self._backend, "settings", None)
        return isinstance(settings, dict) and settings.get("record_screen") is True

    def _add_screen_action(self) -> None:
        """Пункт «Записывать экран» (M1 шаг 6, FR-13): тот же record_screen, что чип и настройки."""
        action = QAction("Записывать экран", self._menu)
        action.setCheckable(True)
        action.setChecked(self._screen_enabled())

        def run(checked: bool = False) -> None:
            try:
                value = checked if isinstance(checked, bool) else not self._screen_enabled()
                self._backend.setOption("record_screen", value)
            except Exception:  # noqa: BLE001 — пункт меню не должен ронять приложение
                log.exception("Трей: не переключил запись экрана")

        action.triggered.connect(run)
        self._menu.addAction(action)

    def _rebuild(self) -> None:
        # бэкенд мусором/неполный: меню собирается из того, что есть, а не падает на атрибутах
        state = getattr(self._backend, "state", None)
        live = state in ("recording", "paused")
        idle = state == "idle"
        self._menu.clear()
        self._action("Остановить запись" if live else "Начать запись", lambda: self._backend.toggleRecording(""), idle or live)
        if live:
            self._action("Продолжить" if state == "paused" else "Пауза", getattr(self._backend, "togglePause", None) or (lambda: None))
            self._action("Поставить отметку ★", getattr(self._backend, "addMark", None) or (lambda: None))
        self._add_screen_action()
        self._menu.addSeparator()
        target = getattr(self._backend, "aiTarget", None)
        if not isinstance(target, dict):
            target = {}
        target_name = target.get("name") if isinstance(target.get("name"), str) and target.get("name") else "нейросеть"
        self._action(
            "Скопировать для нейросети" if target.get("id") == "clipboard" else f"Отправить в {target_name}",
            getattr(self._backend, "sendToAi", None) or (lambda: None),
        )
        self._action("Открыть транскрипт", getattr(self._backend, "openTranscript", None) or (lambda: None))
        self._action("Папка с транскриптами", getattr(self._backend, "openFolder", None) or (lambda: None))
        self._menu.addSeparator()
        self._action("Показать окно", self._show_window)
        self._action("Настройки…", self._open_settings)
        self._menu.addSeparator()
        self._action("Выйти из Говорилки", self._quit)

    # ---------- состояние ----------

    def _on_state(self) -> None:
        state = getattr(self._backend, "state", None)
        self._icon.setIcon(tray_icon(state))
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        state = getattr(self._backend, "state", None)
        label = {"recording": "Запись", "paused": "Пауза"}.get(state) if isinstance(state, str) else None
        self._icon.setToolTip(f"Говорилка — {label} {getattr(self._backend, 'elapsed', '')}" if label else "Говорилка")

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if not IS_MAC and reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._show_window()

    def _explain_once(self) -> None:
        """Первый раз, когда окно ушло в трей: объясняем, что программа не закрылась."""
        if self._hint_shown:
            return
        self._hint_shown = True
        where = "значок в строке меню" if IS_MAC else "значок возле часов"
        self._icon.showMessage(
            "Говорилка осталась в фоне",
            f"Запись и горячая клавиша работают. Чтобы выйти совсем — {where} → «Выйти из Говорилки».",
            QSystemTrayIcon.MessageIcon.Information,
            6000,
        )

    def _show_notice(self, title: str, text: str) -> None:
        """Уведомление в трей: напоминание о записи или готовые итоги — видно, даже когда окно спрятано."""
        self._icon.showMessage(title, text, QSystemTrayIcon.MessageIcon.Information, 10_000)
