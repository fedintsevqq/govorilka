"""Общие настройки тестов: Qt работает без экрана и без видеокарты (программная отрисовка)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_glossary_files(tmp_path, monkeypatch):
    """Личный словарь и счётчик правок слов — в tmp: тесты не пишут в настоящий словарь человека.

    Правка слова в ленте (fixWord/editSpeech) теперь учит словарь на диск; без изоляции такие
    тесты загрязняли бы личный glossary.txt и ломали соседние тесты (suggest видел пары не из тестов).
    """
    from govorilka import glossary

    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")
    glossary._invalidate()  # кэш таблицы мог остаться от чужого файла с тем же mtime


@pytest.fixture(scope="session")
def qapp():
    from PySide6.QtQuickControls2 import QQuickStyle
    from PySide6.QtWidgets import QApplication

    QQuickStyle.setStyle("Basic")
    app = QApplication.instance() or QApplication(["govorilka-tests"])
    yield app
    # Гасим цикл событий до завершения интерпретатора: иначе на ubuntu-раннерах Qt-библиотеки
    # выгружаются в случайном порядке, и процесс падает сегфолтом (139) уже после зелёного прогона.
    # Сам объект не удаляем насильно: живые QObject из тестов ещё могут на него ссылаться.
    app.quit()
    app.processEvents()
    del app


def pump(app, condition, timeout: float = 3.0) -> bool:
    """Крутит цикл событий Qt, пока условие не выполнится: сигналы из потоков приходят именно через него."""
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if condition():
            return True
        time.sleep(0.01)
    return condition()
