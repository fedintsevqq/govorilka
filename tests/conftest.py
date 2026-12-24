"""Общие настройки тестов: Qt работает без экрана и без видеокарты (программная отрисовка)."""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")

import pytest  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def _isolated_glossary_files(tmp_path_factory):
    """Личный словарь и счётчик правок слов — во временный каталог: тесты не пишут в настоящий словарь.

    Правка слова в ленте (fixWord/editSpeech) теперь учит словарь на диск; без изоляции такие
    тесты загрязняли бы личный glossary.txt и ломали соседние тесты (suggest видел пары не из тестов).
    Область — сессия: per-test tmp_path у каждого теста сдвигали тайминги так, что нативный
    MediaPlayer в offscreen на macOS детерминированно сегфолтил в видео-тесте (проверено
    контрольным прогоном того же коммита без этой фикстуры — там зелёно).
    Тесты, которым нужны свои файлы, патчат пути сами (monkeypatch поверх сессионных).
    """
    from govorilka import glossary

    folder = tmp_path_factory.mktemp("glossary")
    personal, fixes = glossary.PERSONAL_FILE, glossary.FIXES_FILE
    glossary.PERSONAL_FILE = folder / "glossary.txt"
    glossary.FIXES_FILE = folder / "word_fixes.json"
    glossary._invalidate()  # кэш таблицы мог остаться от чужого файла с тем же mtime
    yield
    glossary.PERSONAL_FILE, glossary.FIXES_FILE = personal, fixes
    glossary._invalidate()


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
