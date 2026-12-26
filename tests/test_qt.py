"""Интерфейс на Qt без экрана: иконки, модель ленты, мост к контроллеру, загрузка окон QML, трей."""

import os
import sys
import threading
from datetime import datetime
from pathlib import Path

import pytest

pytest.importorskip("PySide6")

from conftest import pump  # noqa: E402
from PySide6.QtCore import QModelIndex, QObject  # noqa: E402
from PySide6.QtGui import QColor  # noqa: E402

from govorilka.config import Settings  # noqa: E402
from govorilka.controller import AppState, Controller  # noqa: E402
from govorilka.pipeline import TextEvent  # noqa: E402
from govorilka.qt.backend import HOTKEY_TICK_MS, Backend, map_to_settings, sector_for, settings_to_map, to_path  # noqa: E402
from govorilka.qt.icons import ICONS, IconProvider, render, svg  # noqa: E402
from govorilka.qt.models import ME, SpeakerColors, TranscriptModel, build_rows  # noqa: E402
from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, Transcript, Utterance  # noqa: E402


class NoHotkeys:
    def __init__(self):
        self.paused = False

    def set_chord(self, chord): ...
    def start(self): ...
    def stop(self): ...
    def pause(self): ...
    def resume(self): ...


@pytest.fixture
def backend(qapp, tmp_path, monkeypatch):
    from govorilka import glossary
    from govorilka.qt import backend as backend_module

    monkeypatch.setattr(backend_module, "DATA_DIR", tmp_path)  # календарь и журнал — только во временном каталоге
    # словарь написаний и счётчик правок слов — туда же: fixWord/editSpeech учат словарь на диск,
    # без изоляции тесты загрязняли настоящий личный словарь (suggest в соседних тестах видел чужие пары)
    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")
    glossary._invalidate()
    settings = Settings(transcripts_dir=str(tmp_path))
    created = Backend(lambda listener: Controller(listener, settings, hotkeys=NoHotkeys()))
    yield created
    # Объект, который тест бросил, живёт в цикле событий Qt и получает таймеры уже после конца теста: в долгом
    # ожидании другого теста это давало случайное падение. Убираем его явно.
    from PySide6.QtCore import QEvent

    created.shutdown()
    created.setParent(None)
    created.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def speech(who, start, text, source="system"):
    return Utterance(who, start, text, start + 2, source)


def test_summary_ready_reaches_the_tray_when_the_window_is_hidden(backend):
    notices: list[tuple[str, str]] = []
    backend.trayNotice.connect(lambda title, text: notices.append((title, text)))
    backend._on_summary_done("ok", "")
    assert notices == []  # окно на виду — в трее молчим, в окне показывается плашка
    backend.setTrayMode(True)
    backend._on_summary_done("ok", "")
    assert notices and notices[0][0] == "Итоги готовы"
    # неудача сборки — симметрично успеху: при спрятанном окне плашку-ошибку никто не увидит
    backend.setTrayMode(False)
    backend._on_summary_done("error", "Модель вернула пустой ответ. Попробуйте ещё раз")
    assert len(notices) == 1  # окно на виду — ошибку покажет плашка
    backend.setTrayMode(True)
    backend._on_summary_done("error", "Модель вернула пустой ответ. Попробуйте ещё раз")
    assert notices[-1] == ("Итоги не получились", "Модель вернула пустой ответ. Попробуйте ещё раз")
    backend._on_summary_done("error", "Отменено")
    assert len(notices) == 2  # отменённая сборка в трей не стучится
    backend.setTrayMode(False)


def test_vox_answer_reaches_the_tray_when_window_hidden_without_voice(backend):
    # ответ Vox при спрятанном окне: карточку никто не видит, а голос Piper в тестах не скачан —
    # без уведомления в трей команда wake-word выполнялась бы полностью молча
    notices: list[tuple[str, str]] = []
    backend.trayNotice.connect(lambda title, text: notices.append((title, text)))
    backend._vox_generation += 1
    backend._on_vox_done(backend._vox_generation, "Останавливаю запись.")
    assert notices == []  # окно на виду — ответ покажет карточка
    backend.setTrayMode(True)
    backend._vox_generation += 1
    backend._on_vox_done(backend._vox_generation, "Останавливаю запись.")
    assert notices == [("Вокс", "Останавливаю запись.")]
    # длинный ответ в уведомлении обрезается, а не уходит в трей целиком
    backend._vox_generation += 1
    backend._on_vox_done(backend._vox_generation, "а" * 300)
    assert notices[-1][0] == "Вокс" and len(notices[-1][1]) <= 250 and notices[-1][1].endswith("…")
    backend.setTrayMode(False)


def test_finished_job_reaches_the_tray_when_the_window_is_hidden(backend, tmp_path):
    # долгая фоновая работа (расшифровка файла, сохранение записи) при спрятанном окне:
    # статус и плашка в окне не видны — о завершении обязано сказать уведомление в трее
    notices: list[tuple[str, str]] = []
    backend.trayNotice.connect(lambda title, text: notices.append((title, text)))
    saved = tmp_path / "call.md"
    backend._on_finished(saved, "Готово. Сохранено: call.md")
    assert notices == []  # окно на виду — завершение покажет само окно
    backend.setTrayMode(True)
    backend._on_finished(saved, "Готово. Сохранено: call.md")
    assert notices == [("Сохранено", "Готово. Сохранено: call.md")]
    # отменённая пользователем расшифровка в трей не стучится: он отменил сам и знает
    backend._on_finished(None, "Расшифровка отменена")
    assert notices == [("Сохранено", "Готово. Сохранено: call.md")]
    backend.setTrayMode(False)


def test_error_reaches_the_tray_when_the_window_is_hidden(backend):
    # фоновые ошибки (не началась запись с горячей клавиши, файл не сохранился при остановке,
    # диктовка не распозналась) при спрятанном окне показывались только плашкой в невидимом окне
    notices: list[tuple[str, str]] = []
    backend.trayNotice.connect(lambda title, text: notices.append((title, text)))
    backend._on_error("Не удалось начать запись: подробности в журнале")
    assert notices == []  # окно на виду — ошибку покажет плашка
    backend.setTrayMode(True)
    backend._on_error("Не удалось начать запись: подробности в журнале")
    assert notices == [("Ошибка", "Не удалось начать запись: подробности в журнале")]
    # длинный текст ошибки в уведомлении обрезается, а не уходит в трей целиком
    backend._on_error("ш" * 300)
    assert notices[-1][0] == "Ошибка" and len(notices[-1][1]) <= 250 and notices[-1][1].endswith("…")
    backend.setTrayMode(False)


def test_permission_request_reaches_the_tray_when_the_window_is_hidden(backend):
    # лист «Нужен доступ» — Popup в главном окне: окно спрятано в трей — отказ в разрешении
    # не виден вообще, хотя запись с горячей клавиши при этом не началась
    from govorilka.audio_base import PermissionDeniedError

    notices: list[tuple[str, str]] = []
    backend.trayNotice.connect(lambda title, text: notices.append((title, text)))
    backend._on_permission(PermissionDeniedError("Microphone", "Нет доступа к микрофону"))
    assert notices == []  # окно на виду — откроется лист разрешений
    backend.setTrayMode(True)
    backend._on_permission(PermissionDeniedError("Microphone", "Нет доступа к микрофону"))
    assert notices == [("Нужен доступ", "Нет доступа к микрофону")]
    # второй путь сюда же: статус отказа записи экрана тоже открывает лист — в трей дублируем его
    backend._set_status("Запись экрана не началась: Нет доступа к записи экрана — разрешите доступ в настройках")
    assert notices[-1][0] == "Нужен доступ"
    backend.setTrayMode(False)
    backend._set_status("Запись экрана не началась: Нет доступа к записи экрана — разрешите доступ в настройках")
    assert len(notices) == 2


def test_calendar_slot_saves_edits_and_deletes(backend):
    assert backend.saveEvent({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00"}) == ""
    events = backend.calendarEvents
    assert [event["title"] for event in events] == ["Планёрка"]
    uid = events[0]["uid"]
    assert backend.saveEvent({"uid": uid, "title": "Планёрка перенесена", "date": "22.12.2026",
                              "startTime": "15:00", "endTime": "16:00"}) == ""
    assert [event["title"] for event in backend.calendarEvents] == ["Планёрка перенесена"]
    backend.removeEvent(uid)
    assert backend.calendarEvents == []


def test_calendar_feed_connects_updates_and_disconnects(backend, qapp, monkeypatch):
    from govorilka import icalfeed

    ics = (
        "BEGIN:VCALENDAR\nBEGIN:VEVENT\nUID:feed-1\nSUMMARY:Созвон с клиентом\n"
        "DTSTART:20261221T150000Z\nDTEND:20261221T160000Z\nEND:VEVENT\nEND:VCALENDAR"
    )
    monkeypatch.setattr(icalfeed, "fetch", lambda url, timeout=0, opener=None: ics)

    assert "http" in backend.addCalendarFeed("ftp://неправильно")
    assert backend.calendarFeeds == []
    assert backend.addCalendarFeed("https://cal.example/feed.ics") == ""
    assert backend.calendarFeeds == ["https://cal.example/feed.ics"]
    assert backend.addCalendarFeed("https://cal.example/feed.ics") != ""  # ту же ссылку второй раз не берём
    assert pump(qapp, lambda: len(backend.calendarEvents) == 1, timeout=3.0)
    assert backend.calendarEvents[0]["title"] == "Созвон с клиентом"
    backend.removeCalendarFeed("https://cal.example/feed.ics")
    assert backend.calendarFeeds == [] and backend.calendarEvents == []


def test_calendar_feed_first_failure_removes_the_link_and_says_why(backend, qapp, monkeypatch):
    from govorilka import icalfeed

    def broken(url, timeout=0, opener=None):
        raise ValueError("Не получилось загрузить календарь: нет сети")

    monkeypatch.setattr(icalfeed, "fetch", broken)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    assert backend.addCalendarFeed("https://cal.example/feed.ics") == ""
    assert pump(qapp, lambda: backend.calendarFeeds == [], timeout=3.0)  # ссылку убрали
    assert toasts and "нет сети" in toasts[-1][0]


def test_calendar_feed_link_rolls_back_when_saving_fails(backend, monkeypatch):
    # диск отказал при записи списка ссылок: обещание «подключено» нельзя оставлять только в памяти —
    # после перезапуска ссылка «потерялась» бы молча
    from govorilka import icalfeed

    def no_space(path, urls):
        raise OSError("нет места")

    monkeypatch.setattr(icalfeed, "save_feeds", no_space)
    error = backend.addCalendarFeed("https://cal.example/feed.ics")
    assert "Не получилось сохранить ссылку" in error
    assert backend.calendarFeeds == []


def test_remove_calendar_feed_keeps_link_when_saving_fails(backend, qapp, monkeypatch):
    from govorilka import icalfeed

    monkeypatch.setattr(icalfeed, "fetch", lambda url, timeout=0, opener=None: "BEGIN:VCALENDAR\nEND:VCALENDAR")
    assert backend.addCalendarFeed("https://cal.example/feed.ics") == ""
    assert pump(qapp, lambda: backend.calendarFeeds == ["https://cal.example/feed.ics"])
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))

    def no_space(path, urls):
        raise OSError("нет места")

    monkeypatch.setattr(icalfeed, "save_feeds", no_space)
    backend.removeCalendarFeed("https://cal.example/feed.ics")
    assert backend.calendarFeeds == ["https://cal.example/feed.ics"]  # отключение не записалось — ссылка на месте
    assert toasts and "Не получилось отключить" in toasts[-1][0]


def test_remove_event_says_so_when_saving_fails(backend, monkeypatch):
    assert backend.saveEvent({"title": "Планёрка", "date": "21.12.2026", "startTime": "15:00", "endTime": "16:00"}) == ""
    uid = backend.calendarEvents[0]["uid"]
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))

    def no_space(uid):
        raise OSError("нет места")

    monkeypatch.setattr(backend._calendar, "delete", no_space)
    assert backend.removeEvent(uid) is False  # окно редактора по False останется открытым
    assert [event["uid"] for event in backend.calendarEvents] == [uid]
    assert toasts and "Не получилось удалить встречу" in toasts[-1][0]


def test_add_caldav_rolls_back_when_saving_connection_fails(backend, monkeypatch):
    from govorilka import secrets_store

    monkeypatch.setattr(secrets_store, "set_secret", lambda name, value: None)
    deleted: list[str] = []
    monkeypatch.setattr(secrets_store, "delete_secret", lambda name: deleted.append(name))

    def no_space():
        raise OSError("нет места")

    monkeypatch.setattr(backend, "_save_caldav_entries", no_space)
    error = backend.addCaldav("https://dav.example", "u@example.com", "pw")
    assert "Не получилось сохранить подключение" in error
    assert backend.caldavList == []
    assert deleted == ["caldav:https://dav.example"]  # пароль тоже откатили


def test_remove_caldav_cleans_events_even_without_saved_collections(backend, monkeypatch):
    # коллекции не успели записаться (сбой после загрузки) — при отключении встречи не должны остаться призраками
    from govorilka import secrets_store
    from govorilka.eventcal import CalEvent

    monkeypatch.setattr(secrets_store, "delete_secret", lambda name: None)
    with backend._caldav_lock:
        backend._caldav.append({"url": "https://dav.example", "user": "u", "collections": []})
    backend._save_caldav_entries()
    backend._calendar.replace_calendar(
        "caldav:https://dav.example/cal/",
        [CalEvent(uid="ghost", title="Призрак", start="2026-12-21T15:00:00+03:00",
                  end="2026-12-21T16:00:00+03:00", source="caldav", calendar="caldav:https://dav.example/cal/")],
    )
    assert len(backend.calendarEvents) == 1
    backend.removeCaldav("https://dav.example")
    assert backend.caldavList == [] and backend.calendarEvents == []


def test_opening_a_call_file_failure_is_reported(backend, tmp_path, monkeypatch):
    # программа по умолчанию не запустилась (нет xdg-open): раньше слот умирал молча
    from govorilka import controller as controller_module

    call = tmp_path / "созвон.md"
    call.write_text("текст", encoding="utf-8")

    def no_opener(path):
        raise FileNotFoundError("нет xdg-open")

    monkeypatch.setattr(controller_module, "open_path", no_opener)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.openCallFile(str(call))
    assert toasts and toasts[-1][1] == "error" and "открыть файл" in toasts[-1][0]


def test_edit_speech_when_file_save_fails_does_not_claim_success(backend, monkeypatch):
    # файл не записался: раньше одновременно висели ошибка из контроллера и ложное «в файле тоже»
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "старый текст", 2, "mic", "Я"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    monkeypatch.setattr(backend.controller, "save_now", lambda: False)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.editSpeech(0, "новый текст")
    assert backend._model.rows[0].text == "новый текст"  # в ленте правка видна сразу
    assert toasts and toasts[-1][1] == "error" and "файл сохранить не получилось" in toasts[-1][0]
    assert not any(kind == "success" for _, kind in toasts)  # а ложного «в файле тоже» нет


def test_rename_speaker_when_file_save_fails_does_not_claim_success(backend, monkeypatch):
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("speaker-1", 0, "привет", 2, "system", "speaker-1"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    monkeypatch.setattr(backend.controller, "save_now", lambda: False)
    monkeypatch.setattr(backend.controller, "_voicebook", lambda: None)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.renameSpeaker("speaker-1", "Аня")
    assert any("файл сохранить не получилось" in text for text, _ in toasts)
    assert not any(kind == "success" for _, kind in toasts)  # счётчик подписанных в файл не врём


def test_copy_summary_and_glossary_remove_explain_failure_and_no_text(backend, monkeypatch):
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.copySummary()
    assert toasts == [("Текста итогов пока нет: сначала составьте итоги", "notice")]
    toasts.clear()
    backend.controller.glossary_remove = lambda variant: False  # type: ignore[method-assign]
    backend.removeGlossaryPair("кубер")
    assert toasts == [("Не удалось убрать слово из словаря", "error")]


def test_unknown_model_key_is_explained_not_silent(backend):
    # каталог обновился из сети между рендером списка и кликом: кнопка не должна молчать
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.downloadModel("нет-такой-модели")
    backend.deleteModel("нет-такой-модели")
    backend.downloadLlm("нет-такой-модели")
    backend.deleteLlm("нет-такой-модели")
    assert [kind for _text, kind in toasts] == ["error"] * 4
    assert all("каталоге" in text for text, _kind in toasts)


def test_assistant_check_answers_even_on_unexpected_failure(backend, qapp, monkeypatch):
    # раньше непредвиденная ошибка в потоке проверки убивала его молча: кнопка «Проверить» висела вечно
    def boom():
        raise RuntimeError("странный сбой")

    monkeypatch.setattr(backend.controller, "assistant_endpoint", boom, raising=False)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.checkAssistantApi()
    assert pump(qapp, lambda: bool(toasts), timeout=3.0)
    assert toasts[0][1] == "error" and "странный сбой" not in toasts[0][0]


def test_foreign_feed_event_cannot_be_edited_or_deleted(backend):
    # чужая встреча по ссылке: правка выглядела сохранённой, но при обновлении фида молча откатывалась
    from govorilka.eventcal import CalEvent

    backend._calendar.replace_calendar(
        "https://cal.example/f.ics",
        [CalEvent(uid="feed-1", title="Чужая планёрка", start="2026-12-21T15:00:00+03:00",
                  end="2026-12-21T16:00:00+03:00", source="ics:https://cal.example/f.ics",
                  calendar="https://cal.example/f.ics")],
    )
    error = backend.saveEvent({"uid": "feed-1", "title": "Моя правка", "date": "21.12.2026",
                               "startTime": "16:00", "endTime": "17:00"})
    assert "чужой" in error.lower()
    assert backend.calendarEvents[0]["title"] == "Чужая планёрка"
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    assert backend.removeEvent("feed-1") is False  # окно редактора останется и объяснит причину
    assert len(backend.calendarEvents) == 1  # удаление не применилось: встреча не воскреснет при обновлении
    assert toasts and "чужой" in toasts[-1][0].lower()


def test_editing_already_deleted_event_is_reported(backend):
    # окно было открыто, а встречу уже удалили (например, на сервере CalDAV): не воскрешаем её локально
    error = backend.saveEvent({"uid": "призрак", "title": "X", "date": "21.12.2026",
                               "startTime": "15:00", "endTime": "16:00"})
    assert "уже удалена или изменена" in error
    assert backend.calendarEvents == []
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    assert backend.removeEvent("призрак") is True  # цель уже достигнута — окну можно закрыться
    assert toasts and "уже удалена" in toasts[-1][0]


def test_caldav_events_without_href_are_synced_on_save_and_remove(backend, monkeypatch):
    from govorilka import caldav
    from govorilka.eventcal import CalEvent
    from govorilka.qt import backend as backend_module

    put, delete = [], []
    monkeypatch.setattr(caldav, "put_event", lambda event, login, password, **kw: put.append(event))
    monkeypatch.setattr(caldav, "delete_event",
                        lambda event, login, password, **kw: delete.append((event, kw.get("calendar_url"))))

    class SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target is not None:
                self._target()

    monkeypatch.setattr(backend_module.threading, "Thread", SyncThread)
    monkeypatch.setattr(backend_module.secrets_store, "get_secret", lambda key: "pass")
    backend._calendar.replace_calendar(
        "caldav:https://dav.example/cal/",
        [CalEvent(uid="server-1", title="Серверная", start="2026-12-21T15:00:00+03:00",
                  end="2026-12-21T16:00:00+03:00", source="caldav:https://dav.example/cal/",
                  calendar="caldav:https://dav.example/cal/")],
    )
    backend._caldav = [{"url": "https://dav.example", "user": "user",
                        "collections": [{"url": "https://dav.example/cal/", "name": "Главная"}]}]
    assert backend.saveEvent({"uid": "server-1", "title": "Моя правка", "date": "21.12.2026",
                              "startTime": "16:00", "endTime": "17:00"}) == ""
    assert [event.title for event in put] == ["Моя правка"]
    assert backend.removeEvent("server-1") is True
    assert delete == [(put[0], "https://dav.example/cal/")]


def test_search_runs_in_background_and_late_query_wins(backend, qapp, tmp_path):
    # раньше поиск читал весь архив синхронно в главном потоке: окно висло, пока идёт подсчёт
    (tmp_path / "2026-01-01 созвон.md").write_text(
        "# Созвон\n\nДата: 01.01.2026 10:00\n\n**[10:00] Аня:** обсудим бюджет и смету\n", encoding="utf-8")
    backend.runSearch("бюджет", "", 0)
    assert pump(qapp, lambda: not backend.searching and len(backend.searchResults) == 1)
    assert backend.searchResults[0]["speaker"] == "Аня"
    backend.runSearch("бюджет", "", 0)
    backend.runSearch("несуществующее", "", 0)  # ответ первого запроса не должен вернуть старое
    assert pump(qapp, lambda: not backend.searching)
    assert backend.searchResults == []


def test_caldav_edit_that_failed_to_send_is_resynced_from_server(backend, qapp, monkeypatch):
    # правка записалась локально, но на сервер не ушла: без перечитывания серверной копии
    # Говорилка показывает не то, что на сервере, а потом молча откатывает при обновлении
    from govorilka import caldav as caldav_mod, secrets_store
    from govorilka.eventcal import CalEvent

    monkeypatch.setattr(secrets_store, "get_secret", lambda name: "pw")
    with backend._caldav_lock:
        backend._caldav.append({"url": "https://dav.example", "user": "u", "collections": []})
    backend._calendar.replace_calendar(
        "caldav:https://dav.example/cal/",
        [CalEvent(uid="e1", title="Старое название", start="2026-12-21T15:00:00+03:00",
                  end="2026-12-21T16:00:00+03:00", source="caldav", calendar="caldav:https://dav.example/cal/",
                  href="https://dav.example/cal/e1.ics")],
    )

    def refused(event, user, password, open_url=None):
        raise RuntimeError("сервер недоступен")

    monkeypatch.setattr(caldav_mod, "put_event", refused)
    reloaded: list[str] = []
    monkeypatch.setattr(backend, "_load_caldav", lambda entry: reloaded.append(entry["url"]))
    assert backend.saveEvent({"uid": "e1", "title": "Новое название", "date": "21.12.2026",
                              "startTime": "15:00", "endTime": "16:00"}) == ""
    assert pump(qapp, lambda: bool(reloaded))
    assert reloaded == ["https://dav.example"]


def test_install_is_not_started_while_summary_is_running(backend):
    from types import SimpleNamespace

    backend._update = SimpleNamespace(version="9.9.9")  # тип не важен, пока установка не стартовала
    backend._summary_busy = True  # итоги ещё считаются: перезапуск при установке потеряет их молча
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.installUpdate()
    assert backend._installing is False
    assert toasts and "итог" in toasts[-1][0].lower()


def test_caldav_connects_edits_and_disconnects(backend, qapp, monkeypatch):
    from govorilka import caldav as caldav_mod, secrets_store
    from govorilka.eventcal import CalEvent

    monkeypatch.setattr(secrets_store, "set_secret", lambda name, value: None)
    monkeypatch.setattr(secrets_store, "delete_secret", lambda name: None)
    monkeypatch.setattr(secrets_store, "get_secret", lambda name: "пароль")
    monkeypatch.setattr(
        caldav_mod, "discover",
        lambda url, user, password, open_url=None: [caldav_mod.CalCollection(url.rstrip("/") + "/cal/", "Основной")],
    )
    monkeypatch.setattr(
        caldav_mod, "fetch_events",
        lambda collection, user, password, open_url=None: [
            CalEvent(uid="e1", title="Встреча с клиентом", start="2026-12-21T15:00:00+03:00",
                     end="2026-12-21T16:00:00+03:00", href=collection.url + "e1.ics",
                     calendar=f"caldav:{collection.url}", source="caldav")
        ],
    )
    assert "логин" in backend.addCaldav("https://dav.example", "", "pw")
    assert backend.addCaldav("https://dav.example", "user@example.com", "pw") == ""
    assert backend.caldavList == [{"url": "https://dav.example", "user": "user@example.com"}]
    assert pump(qapp, lambda: len(backend.calendarEvents) == 1, timeout=3.0)
    assert backend.calendarEvents[0]["title"] == "Встреча с клиентом"

    sent: list[str] = []
    monkeypatch.setattr(caldav_mod, "put_event", lambda event, user, password, open_url=None: sent.append(event.uid))
    monkeypatch.setattr(caldav_mod, "delete_event", lambda event, user, password, open_url=None: sent.append(event.uid))
    event = backend.calendarEvents[0]
    assert backend.saveEvent({"uid": event["uid"], "title": "Встреча перенесена", "date": "22.12.2026",
                              "startTime": "15:00", "endTime": "16:00"}) == ""
    assert pump(qapp, lambda: sent == ["e1"], timeout=3.0)  # правка ушла на сервер
    assert backend.calendarEvents[0]["calendar"].startswith("caldav:")  # календарь не слетел при правке
    backend.removeEvent(event["uid"])
    assert pump(qapp, lambda: sent == ["e1", "e1"], timeout=3.0)  # и удаление ушло
    backend.removeCaldav("https://dav.example")
    assert backend.caldavList == [] and backend.calendarEvents == []


def test_caldav_first_failure_removes_the_connection_and_says_why(backend, qapp, monkeypatch):
    from govorilka import caldav as caldav_mod, secrets_store

    monkeypatch.setattr(secrets_store, "set_secret", lambda name, value: None)
    monkeypatch.setattr(secrets_store, "delete_secret", lambda name: None)

    def refused(url, user, password, open_url=None):
        raise ValueError("Неверный логин или пароль календаря")

    monkeypatch.setattr(caldav_mod, "discover", refused)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    assert backend.addCaldav("https://dav.example", "user@example.com", "pw") == ""
    assert pump(qapp, lambda: backend.caldavList == [], timeout=3.0)
    assert toasts and "логин или пароль" in toasts[-1][0]


def test_meeting_proposal_comes_once_and_only_with_a_visible_window(backend):
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    seen: list[tuple[str, str]] = []
    backend.meetingProposal.connect(lambda date_text, time_text, title: seen.append((date_text, time_text)))
    backend._transcript = Transcript(datetime.now())
    backend._transcript.add(Utterance("Я", 1.0, "Созвонимся 24 декабря 2030 года в 15:00", 3.0, "system"))
    backend._maybe_propose_meeting()
    assert seen == [("24.12.2030", "15:00")]
    backend._maybe_propose_meeting()
    assert len(seen) == 1  # одну и ту же встречу дважды не предлагаем
    backend._meeting_proposed = ""
    backend._window_hidden = True  # окно спрятано — в трей лезть с предложением не будем
    backend._maybe_propose_meeting()
    assert len(seen) == 1
    backend._window_hidden = False
    backend._meeting_proposed = ""
    backend._transcript = Transcript(datetime.now())  # другой разговор — без дат и времён
    backend._transcript.add(Utterance("Я", 5.0, "Просто поболтать", 6.0, "system"))
    backend._maybe_propose_meeting()
    assert len(seen) == 1  # без даты и времени — не о чём спрашивать


def test_calendar_slot_explains_mistakes_in_russian(backend):
    assert "Не разобрал дату" in backend.saveEvent(
        {"title": "x", "date": "послезавтра", "startTime": "10:00", "endTime": "11:00"}
    )
    assert "позже начала" in backend.saveEvent(
        {"title": "x", "date": "21.12.2026", "startTime": "12:00", "endTime": "11:00"}
    )


def test_save_as_extension_follows_the_chosen_filter(backend, tmp_path, monkeypatch):
    seen: list[Path] = []
    monkeypatch.setattr(backend.controller, "save_as", lambda path: seen.append(path) or "Сохранено")
    backend.saveAs(str(tmp_path / "разговор"), "Word (*.docx)")  # без точки в имени
    backend.saveAs(str(tmp_path / "разговор.md"), "Word (*.docx)")  # диалог дописал .md, формат — Word
    backend.saveAs(str(tmp_path / "разговор"), "Текст (*.txt)")
    assert [path.suffix for path in seen] == [".docx", ".docx", ".txt"]


def test_problem_report_carries_version_and_the_fresh_end_of_the_journal(tmp_path):
    from govorilka.qt.backend import problem_report

    log = tmp_path / "govorilka.log"
    log.write_text("\n".join(f"строка {i}" for i in range(100)), encoding="utf-8")
    report = problem_report(log, lines=5)
    assert "Говорилка" in report and sys.platform in report
    assert "строка 99" in report and "строка 94" not in report
    missing = problem_report(tmp_path / "нет-такого.log")
    assert "журнал" in missing


def test_report_problem_opens_a_prefilled_form_and_falls_back_to_the_clipboard(backend, monkeypatch):
    from PySide6.QtGui import QDesktopServices, QGuiApplication

    opened: dict[str, str] = {}
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.update(url=url.toString()) or True)
    toasts: list[tuple[str, str]] = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.reportProblem()
    assert "template=bug.yml" in opened["url"] and "govorilka" in opened["url"]
    assert toasts and "Форма сообщения" in toasts[0][0]

    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: False)
    backend.reportProblem()
    assert "Говорилка" in QGuiApplication.clipboard().text()
    assert "не получилось" in toasts[-1][0]


def test_reminder_fires_on_the_chosen_day_and_time_and_only_once():
    from govorilka.qt.backend import reminder_due

    monday = datetime(2026, 12, 21, 10, 0, 5)  # понедельник
    assert reminder_due("10:00", "12345", monday, "")
    assert reminder_due("10:00", "12345", datetime(2026, 12, 21, 10, 1, 59), "")  # две минуты запаса
    assert not reminder_due("10:00", "12345", monday, "2026-12-21 10:00")  # в этот слот уже напомнили
    assert not reminder_due("10:00", "12345", datetime(2026, 12, 21, 9, 59), "")  # ещё рано
    assert not reminder_due("10:00", "12345", datetime(2026, 12, 21, 10, 3), "")  # опоздали больше чем на две минуты
    assert not reminder_due("10:00", "234567", monday, "")  # понедельник не выбран
    assert not reminder_due("семь утра", "12345", monday, "")  # мусор вместо времени
    assert not reminder_due("", "12345", monday, "")  # напоминание выключено
    assert reminder_due("10:00", "7", datetime(2026, 12, 20, 10, 0, 0), "")  # воскресенье, если выбрано


def test_reminder_settings_survive_a_round_trip_and_can_be_turned_off():
    from govorilka.config import Settings

    data = settings_to_map(Settings())
    assert data["reminder_time"] == "" and data["reminder_days"] == "12345"
    changed = map_to_settings(Settings(), {"reminder_time": "09:30", "reminder_days": "1"})
    assert (changed.reminder_time, changed.reminder_days) == ("09:30", "1")
    cleared = map_to_settings(Settings(reminder_time="09:30"), {"reminder_time": ""})
    assert cleared.reminder_time == ""  # пустое время — и напоминание выключено


def test_hotkey_timer_uses_only_apis_this_pyside6_has(backend):
    # Ветка опроса клавиш исполняется на Mac: вызов несуществующего у PySide6 метода ронял запуск там же,
    # где о нём нельзя было узнать (на серверах Linux ветка вообще не выполняется).
    backend._start_hotkey_timer()
    assert backend._hotkey_timer.isActive()
    assert backend._hotkey_timer.interval() == HOTKEY_TICK_MS


# ---------- иконки ----------


def test_every_icon_renders_with_the_requested_color(qapp):
    for name in ICONS:
        image = render(name, QColor("#ff0000"), 48)
        visible = [image.pixelColor(x, y) for x in range(0, 48, 2) for y in range(0, 48, 2) if image.pixelColor(x, y).alpha() > 200]
        assert visible, name
        assert all(c.red() > 200 and c.green() < 60 and c.blue() < 60 for c in visible), name


def test_icon_provider_accepts_color_with_and_without_hash(qapp):
    from PySide6.QtCore import QSize

    provider = IconProvider()
    for color in ("00ff00", "#00ff00"):
        size = QSize()
        image = provider.requestImage(f"mic/{color}", size, QSize(32, 32))
        assert image.width() == 32 and size.width() == 32
        assert any(image.pixelColor(16, y).green() > 200 for y in range(32))


def test_unknown_icon_does_not_crash(qapp):
    from PySide6.QtCore import QSize

    assert not IconProvider().requestImage("нет-такой/ffffff", QSize(), QSize(24, 24)).isNull()
    assert b"viewBox" in svg("mic", "#ffffff")


# ---------- модель ленты ----------


def test_rows_group_same_speaker_and_color_is_stable():
    colors = SpeakerColors()
    rows = build_rows(
        [
            speech("Собеседник 1", 1, "а"),
            speech("Собеседник 1", 4, "б"),
            speech("Я", 8, "в", "mic"),
            speech("Собеседник 2", 12, "г"),
            speech("Собеседник 1", 16, "д"),
        ],
        [],
        colors,
    )
    assert [r.first for r in rows] == [True, False, True, True, True]
    assert [r.color for r in rows] == [0, 0, ME, 1, 0]  # первый собеседник всегда один и тот же цвет


def test_marks_and_notes_have_their_own_rows_and_break_groups():
    rows = build_rows(
        [
            speech("Собеседник 1", 1, "а"),
            Utterance("", 5, "Баги по оплате", 5, SOURCE_MARK),
            speech("Собеседник 1", 9, "б"),
            Utterance("", 12, "Пауза", 12, SOURCE_NOTE),
        ],
        [],
        SpeakerColors(),
    )
    assert [r.kind for r in rows] == ["speech", "mark", "speech", "note"]
    assert rows[2].first  # после отметки имя показываем снова


def test_partial_goes_last_and_empty_partials_are_skipped():
    partial = TextEvent("system", "Собеседник 1", "partial", "недосказанное", 20, 22)
    blank = TextEvent("mic", "Я", "partial", "", 21, 22)
    rows = build_rows([speech("Собеседник 1", 1, "а")], [blank, partial], SpeakerColors())
    assert [r.kind for r in rows] == ["speech", "partial"]
    assert rows[-1].text == "недосказанное"


def test_rows_carry_translation_states():
    # LT-1 шаг 5: строки ленты знают перевод реплики и его состояние (pending/ready/failed)
    ready = Utterance("Я", 1, "бюджет принят", 2, "mic", translation="The budget was approved")
    waiting = Utterance("Я", 3, "ждём перевода", 4, "mic")
    broken = Utterance("Аня", 5, "сбой перевода", 6, "system")
    plain = Utterance("Аня", 7, "обычная реплика", 8, "system")
    rows = build_rows([ready, waiting, broken, plain], [], SpeakerColors(),
                      pending={id(waiting)}, failed={id(broken)})
    by_text = {r.text: r for r in rows}
    assert by_text["бюджет принят"].translation == "The budget was approved"
    assert by_text["бюджет принят"].translation_state == "ready"
    assert by_text["ждём перевода"].translation_state == "pending"
    assert by_text["сбой перевода"].translation_state == "failed"
    assert by_text["обычная реплика"].translation_state == ""


def test_rows_survive_garbage_translation_state():
    rows = build_rows([speech("Я", 1, "а", "mic")], [], SpeakerColors(), pending=123, failed="мусор")
    assert rows[0].translation_state == ""


def test_model_appends_only_the_tail(qapp):
    model = TranscriptModel()
    inserted, removed = [], []
    model.rowsInserted.connect(lambda parent, first, last: inserted.append((first, last)))
    model.rowsRemoved.connect(lambda parent, first, last: removed.append((first, last)))
    items = [speech("Собеседник 1", 1, "а")]
    model.update(items, [])
    items = [*items, speech("Я", 5, "б", "mic")]
    model.update(items, [])
    assert inserted == [(0, 0), (1, 1)] and removed == []  # вторая реплика — вставка одной строки, а не перерисовка всего


def test_model_replaces_partial_with_final_without_touching_earlier_rows(qapp):
    model = TranscriptModel()
    first = speech("Собеседник 1", 1, "а")
    partial = TextEvent("system", "Собеседник 1", "partial", "что-то", 5, 7)
    model.update([first], [partial])
    changes = []
    model.rowsRemoved.connect(lambda parent, a, b: changes.append(("removed", a, b)))
    model.rowsInserted.connect(lambda parent, a, b: changes.append(("inserted", a, b)))
    model.update([first, speech("Собеседник 1", 5, "что-то сказал")], [])
    assert changes == [("removed", 1, 1), ("inserted", 1, 1)]  # изменился только хвост
    assert model.rowCount() == 2


def test_model_exposes_roles_to_qml(qapp):
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 65, "текст")], [])
    names = {bytes(n).decode() for n in model.roleNames().values()}
    assert {"kind", "time", "speaker", "text", "colorIndex", "first"} <= names
    index = model.index(0, 0)
    by_name = {bytes(n).decode(): role for role, n in model.roleNames().items()}
    assert model.data(index, by_name["text"]) == "текст" and model.data(index, by_name["time"]) == "01:05"


def test_selection_within_one_row_returns_just_the_words(qapp):
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "привет мир")], [])
    assert model.selection_text(0, 0, 0, 6) == "привет"


def test_selection_across_rows_keeps_time_and_speaker(qapp):
    # через несколько реплик — по строке на реплику с временем и говорящим, как в «Скопировать весь разговор»
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "первая фраза"), speech("Я", 5, "вторая фраза", "mic")], [])
    text = model.selection_text(0, 8, 1, 6)
    assert text.splitlines()[0] == "[00:01] Собеседник 1: раза"  # от позиции выделения в первой строке
    assert text.splitlines()[1] == "[00:05] Я: вторая"  # до позиции во второй


def test_selection_backwards_is_normalised(qapp):
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "привет")], [])
    assert model.selection_text(0, 6, 0, 0) == "привет"


def test_selection_of_a_mark_row_keeps_the_star(qapp):
    model = TranscriptModel()
    model.update([Utterance("", 5, "важное", 5, SOURCE_MARK)], [])
    assert model.selection_text(0, 0, 0, 0) == "[00:05] ★ важное"


def test_selection_in_an_empty_model_is_empty(qapp):
    assert TranscriptModel().selection_text(0, 0, 0, 0) == ""


def test_selection_rows_are_clamped_to_the_feed(qapp):
    # прокрутка может запросить строку, которой уже нет: вместо падения — крайняя
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "единственная")], [])
    assert model.selection_text(5, 0, 9, 4) == "един"


def test_clear_resets_rows_and_colors(qapp):
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "а")], [])
    model.clear()
    assert model.rowCount() == 0 and model.rows == []
    model.update([speech("Собеседник 2", 1, "б")], [])
    assert model.rows[0].color == 0  # первый собеседник новой записи снова первый цвет


def test_marks_are_passed_to_qml_as_plain_dicts(qapp):
    model = TranscriptModel()
    item = speech("Собеседник 1", 1, "марына")
    model.update([item], [])
    role = {bytes(name).decode(): number for number, name in model.roleNames().items()}["marks"]
    marks = model.data(model.index(0, 0), role)
    assert isinstance(marks, tuple) and (not marks or isinstance(marks[0], dict))


def test_data_for_broken_index_is_none(qapp):
    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "а")], [])
    assert model.data(model.index(5, 0), 0) is None
    assert model.data(QModelIndex(), 0) is None


# ---------- настройки ----------


def test_settings_roundtrip_through_qml_map():
    original = Settings(hotkey="alt+cmd", hotkey_action="record", theme="light")
    data = settings_to_map(original)
    assert data["hotkeyLabel"] and data["hotkey_action"] == "record"
    assert map_to_settings(Settings(), data) == original


def test_settings_from_qml_ignore_wrong_types_and_unknown_fields():
    result = map_to_settings(Settings(), {"capture_mic": 0, "theme": "  ", "hotkey": "ctrl+alt+r", "левое": 1})
    assert result.capture_mic is False and result.theme == "system" and result.hotkey == "ctrl+alt+r"


def test_file_url_becomes_a_path():
    if sys.platform == "win32":
        assert to_path("file:///C:/Users/me/Мой файл.mp3") == Path("C:/Users/me/Мой файл.mp3")
    else:
        assert to_path("file:///Users/me/Мой файл.mp3") == Path("/Users/me/Мой файл.mp3")
    assert to_path("/tmp/a.wav") == Path("/tmp/a.wav")


# ---------- круговое меню ----------


@pytest.mark.parametrize(
    ("dx", "dy", "expected"),
    [(0, -100, 0), (100, 0, 1), (0, 100, 2), (-100, 0, 3), (35, -90, 0), (90, -35, 1), (10, 5, -1)],
)
def test_sector_by_direction(dx, dy, expected):
    assert sector_for(dx, dy, 4, 40) == expected


def test_sector_zero_looks_up_and_goes_clockwise_for_six():
    assert [sector_for(100 * s, -100 * c, 6, 40) for s, c in [(0, 1), (0.87, 0.5), (0.87, -0.5), (0, -1), (-0.87, -0.5), (-0.87, 0.5)]] == [0, 1, 2, 3, 4, 5]


def test_sector_edge_cases():
    assert sector_for(0, 0, 6, 40) == -1 and sector_for(100, 0, 0, 40) == -1


# ---------- мост к контроллеру ----------


def test_events_from_background_threads_reach_the_ui_thread(backend, qapp):
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(speech("Собеседник 1", 3, "привет"))
    done = threading.Event()

    def worker():  # так события приходят из потоков записи
        backend._listener.on_transcript(transcript, Path("a.md"))
        backend._listener.on_text(TextEvent("system", "Собеседник 1", "final", "привет", 3, 5))
        done.set()

    threading.Thread(target=worker).start()
    assert pump(qapp, lambda: backend.transcript.rowCount() == 1)
    assert done.is_set() and backend.transcriptTitle == "Тема"


def test_state_change_updates_properties_and_timer(backend, qapp):
    seen = []
    backend.stateChanged.connect(lambda: seen.append(backend.state))
    backend.controller.state = AppState.RECORDING
    backend._listener.on_state(AppState.RECORDING)
    assert pump(qapp, lambda: seen)
    assert backend.state == "recording" and backend._elapsed_timer.isActive()
    backend.controller.state = AppState.IDLE
    backend._listener.on_state(AppState.IDLE)
    assert pump(qapp, lambda: not backend._elapsed_timer.isActive())


def test_levels_decay_smoothly_after_a_loud_moment(backend, qapp):
    backend._listener.on_level("mic", 0.4)
    assert pump(qapp, lambda: backend.micLevel > 0.5)  # ×3: тихий звук должен быть заметен на индикаторе
    assert pump(qapp, lambda: backend.micLevel < 0.05, timeout=4)


def test_hotkey_opens_the_radial_menu_at_the_cursor_or_records_directly(backend, qapp):
    opened = []
    backend.radialRequested.connect(lambda x, y: opened.append((x, y)))
    backend._listener.on_hotkey()
    assert pump(qapp, lambda: opened)
    toggled = []
    backend.controller.toggle_recording = lambda title="": toggled.append(title)
    backend.controller.settings = Settings(hotkey_action="record")
    backend._listener.on_hotkey()
    assert pump(qapp, lambda: toggled == [""]) and len(opened) == 1


def test_permission_error_reaches_qml_with_reset_flag(backend, qapp):
    from govorilka.audio_base import PermissionDeniedError

    asked = []
    backend.permissionRequested.connect(lambda text, service, can_reset: asked.append((text, service, can_reset)))
    backend._listener.on_permission(PermissionDeniedError("ScreenCapture", "Нет доступа"))
    assert pump(qapp, lambda: asked) and asked[0][:2] == ("Нет доступа", "ScreenCapture")


def test_tour_practice_never_runs_the_chosen_action(backend, qapp):
    calls, practiced = [], []
    backend.controller.toggle_recording = lambda title="": calls.append("record")
    backend.practiced.connect(practiced.append)
    backend.setTourActive(True)
    backend.radialAction("record")
    assert calls == [] and practiced == ["record"]
    backend.setTourActive(False)
    backend.radialAction("record")
    assert calls == ["record"]


def test_tour_practice_opens_the_menu_even_when_the_hotkey_starts_recording(backend, qapp):
    backend.controller.settings = Settings(hotkey_action="record")
    calls, opened = [], []
    backend.controller.toggle_recording = lambda title="": calls.append("record")
    backend.radialRequested.connect(lambda x, y: opened.append((x, y)))
    backend.setTourActive(True)
    backend._on_hotkey()
    assert opened and calls == []


def test_finishing_the_tour_is_remembered(backend, qapp, monkeypatch):
    from govorilka import controller as controller_module

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    assert backend.settings["tour_done"] is False
    backend.setTourActive(True)
    backend.finishTour()
    assert backend.settings["tour_done"] is True
    assert backend._tour_active is False


def test_radial_actions_call_the_controller(backend, qapp):
    calls = []
    backend.controller.session = object()  # пауза уходит в контроллер только во время записи (слот togglePause)
    backend.controller.toggle_pause = lambda: calls.append("pause")
    backend.controller.stop_recording = lambda: calls.append("stop")
    backend.controller.toggle_recording = lambda title="": calls.append("record")
    for name in ("pause", "stop", "record", "нет-такого"):
        backend.radialAction(name)
    assert calls == ["pause", "stop", "record"]
    shown = []
    backend.windowRequested.connect(lambda: shown.append(1))
    backend.radialAction("window")
    assert shown == [1]


def test_mark_without_recording_explains_itself(backend, qapp):
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.addMark()
    assert toasts and "во время записи" in toasts[0][0]


def test_applying_settings_saves_and_reports(backend, qapp, monkeypatch):
    from govorilka import controller as controller_module

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.applySettings({"theme": "dark", "hotkey": "ctrl+alt+r", "capture_mic": False}, False)
    assert backend.controller.settings.theme == "dark" and backend.controller.settings.capture_mic is False
    assert toasts[-1][1] == "success"


# ---------- окна QML ----------


def test_qml_windows_load_without_warnings(backend, qapp):
    from govorilka.qt.app import create_engine

    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]
    for name in ("settings", "radial"):
        assert root.findChild(QObject, name) is not None, name
    assert root.property("title") == "Говорилка"


def test_saving_settings_with_invalid_reminder_time_keeps_the_previous_one(backend, qapp):
    # клик по «Сохранить» не уводит фокус из поля времени: onEditingFinished не успевает вернуть прежнее
    # значение, и раньше мусор («25:99») молча сбрасывал напоминание при сохранении
    from dataclasses import replace

    from PySide6.QtCore import QMetaObject, QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    from govorilka.qt.app import create_engine

    backend.controller.settings = replace(backend.controller.settings, reminder_time="10:00")
    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]
    settings = root.findChild(QObject, "settings")
    assert settings is not None
    assert QMetaObject.invokeMethod(settings, "open")
    assert pump(qapp, lambda: settings.property("visible"), timeout=2.0)
    field = settings.findChild(QObject, "reminderTime")
    save_button = next(item for item in settings.findChildren(QObject) if item.property("text") == "Сохранить")
    assert field is not None

    def click_save() -> None:
        center = save_button.mapToScene(QPointF(save_button.property("width") / 2, save_button.property("height") / 2))
        QTest.mouseClick(settings, Qt.LeftButton, pos=QPoint(int(center.x()), int(center.y())))
        qapp.processEvents()

    field.setProperty("text", "25:99")
    field.forceActiveFocus()
    qapp.processEvents()
    click_save()
    assert backend.controller.settings.reminder_time == "10:00"  # мусор не сбросил прежнее время

    assert QMetaObject.invokeMethod(settings, "open")
    assert pump(qapp, lambda: settings.property("visible"), timeout=2.0)
    field.setProperty("text", "")
    field.forceActiveFocus()
    qapp.processEvents()
    click_save()
    assert backend.controller.settings.reminder_time == ""  # а пустое поле по-прежнему выключает напоминание


@pytest.mark.parametrize("size,spare", [((1120, 740), 24), ((900, 700), 0)])
def test_recording_panel_fits_the_window_at_first_launch(backend, qapp, size, spare):
    # всё влезает при первом запуске: пульт записи без прокрутки и без обрезанных кнопок, и в окне по умолчанию,
    # и в самом маленьком. В окне по умолчанию ещё и запас в 24 точки — на чуть более широкие шрифты Mac;\n    # не хватит места — пульт прокручивается, а не обрезается
    from govorilka.qt.app import create_engine

    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]
    root.setWidth(size[0])
    root.setHeight(size[1])
    pump(qapp, lambda: False, timeout=0.3)  # даём раскладке посчитать размеры
    deck = root.findChild(QObject, "deck")
    column = root.findChild(QObject, "deckColumn")
    assert deck is not None and column is not None
    assert column.property("implicitHeight") + spare <= deck.property("height"), (column.property("implicitHeight"), deck.property("height"))


def test_broken_qml_fails_loudly_instead_of_showing_an_empty_window(backend, qapp, monkeypatch, tmp_path):
    from govorilka.qt import app as qt_app

    (tmp_path / "Main.qml").write_text("import QtQuick\nItem { nonsense }", encoding="utf-8")
    monkeypatch.setattr(qt_app, "QML_DIR", tmp_path)
    with pytest.raises(qt_app.QmlLoadError):
        qt_app.create_engine(backend)


def test_qml_files_use_only_integer_pixel_sizes_and_known_icons():
    """Ловим опечатки, которые Qt прощает молча: дробный шрифт и несуществующая иконка."""
    import re

    qml = Path(__file__).resolve().parent.parent / "govorilka" / "qml"
    for path in qml.glob("*.qml"):
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"pixelSize:\s*\d+\.\d", text), path.name
        for name in re.findall(r'(?:iconName|name):\s*"([a-z]+)"', text):
            assert name in ICONS or name in {"idle"}, (path.name, name)


# ---------- трей ----------


def test_tray_menu_follows_the_state(backend, qapp):
    from govorilka.qt.tray import Tray

    tray = Tray(backend, lambda: None, lambda: None, lambda: None)

    def labels():
        tray._rebuild()
        return [a.text() for a in tray._menu.actions() if a.text()]

    idle = labels()
    assert "Начать запись" in idle and "Пауза" not in idle
    backend.controller.state = AppState.RECORDING
    live = labels()
    assert "Остановить запись" in live and "Пауза" in live and "Поставить отметку ★" in live
    backend.controller.state = AppState.PAUSED
    assert "Продолжить" in labels()
    backend.controller.state = AppState.STARTING  # пока запись запускается, начать вторую нельзя
    tray._rebuild()
    starting = [a for a in tray._menu.actions() if a.text() == "Начать запись"]
    assert starting and not starting[0].isEnabled()
    tray.deleteLater()  # иначе трей переживёт тест в связке с бэкендом и умрёт в чужом цикле событий


def test_tray_icons_exist_for_every_state(qapp):
    from govorilka.qt.tray import tray_icon

    for state in ("idle", "recording", "paused"):
        assert not tray_icon(state).isNull()


def test_tray_survives_garbage_backend_and_callbacks(qapp):
    # бэкенд/колбэки мусором: трей собирается пустым, а не падает на stateChanged в конструкторе
    from govorilka.qt.tray import Tray

    tray = Tray(None, None, None, None)
    tray._rebuild()
    tray.hide()
    tray.deleteLater()


def test_tray_screen_toggle_mirrors_record_screen_setting(backend, qapp, monkeypatch):
    # M1 шаг 6 (AC-13.1): пункт трея — тот же record_screen, что чип и настройки; клик меняет настройку
    import govorilka.controller as controller_module
    from govorilka.qt.tray import Tray

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    tray = Tray(backend, lambda: None, lambda: None, lambda: None)

    def screen_action():
        tray._rebuild()
        actions = [a for a in tray._menu.actions() if a.text() == "Записывать экран"]
        assert len(actions) == 1
        return actions[0]

    action = screen_action()
    assert action.isCheckable() and not action.isChecked()
    backend.setOption("record_screen", True)
    assert screen_action().isChecked()  # единое состояние: настройка отразилась в трее
    screen_action().trigger()
    assert backend.controller.settings.record_screen is False
    screen_action().trigger()
    assert backend.controller.settings.record_screen is True
    tray.deleteLater()


def test_main_window_has_live_screen_chip():
    # M1 шаг 6 (FR-13): чип «Экран» рядом с остальными, пишет тот же record_screen и жив во время записи
    from pathlib import Path

    main_qml = (Path(__file__).parent.parent / "govorilka" / "qml" / "Main.qml").read_text(encoding="utf-8")
    assert 'text: "Экран"' in main_qml
    assert 'backend.setOption("record_screen", checked)' in main_qml
    assert "window.idle || window.live" in main_qml  # выключить видео можно прямо посреди записи (AC-13.2)


def test_icons_render_survives_garbage(qapp):
    # размер/цвет мусором: картинка по умолчанию, а не TypeError из PySide на конструкторах
    from govorilka.qt import icons

    image = icons.render("mic", 123, "x")
    assert not image.isNull() and image.width() == 24
    image = icons.render(None, None, None)
    assert not image.isNull()


def test_mac_menu_survives_garbage_callbacks(qapp):
    # колбэки мусором: меню строится, а клик по пункту не роняет процесс
    from govorilka.qt.mac_menu import build

    bar = build(None, None, None, None, None, None, None, None)
    for action in bar.findChildren(type(bar.actions()[0])) if bar.actions() else []:
        action.trigger()
    bar.deleteLater()


# ---------- тихие ошибки QML ----------


def _qml_messages(qapp, action) -> list[str]:
    """Qt молча теряет привязки, которые ссылаются на несуществующее (чужой id, опечатка): пишет в журнал,
    а окно просто выглядит сломанным. Собираем эти сообщения, пока выполняется действие."""
    from PySide6.QtCore import QtMsgType, qInstallMessageHandler

    messages: list[str] = []
    previous = qInstallMessageHandler(
        lambda kind, context, text: messages.append(text) if kind in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg) else None
    )
    try:
        action()
        for _ in range(25):
            qapp.processEvents()
    finally:
        qInstallMessageHandler(previous)
    return messages


BAD = ("ReferenceError", "TypeError", "is not defined", "Unable to assign", "Cannot read", "Binding loop", "Cannot assign")


def test_no_qml_runtime_errors_in_any_window_or_state(backend, qapp):
    from govorilka.qt.app import create_engine

    engine = create_engine(backend)
    root = engine.rootObjects()[0]

    def exercise():
        root.show()
        for state in (AppState.RECORDING, AppState.PAUSED, AppState.FILE, AppState.IDLE):
            backend.controller.state = state
            backend.stateChanged.emit()
            qapp.processEvents()
        transcript = Transcript(datetime(2026, 1, 1), "Тема")
        for i, (who, source) in enumerate([("Собеседник 1", "system"), ("Я", "mic"), ("Собеседник 2", "system")]):
            transcript.add(speech(who, i * 5, "Текст реплики " + str(i), source))
        transcript.add(Utterance("", 20, "Баги по оплате", 20, SOURCE_MARK))
        backend._on_transcript(transcript, Path("a.md"))
        backend._partials["system"] = TextEvent("system", "Собеседник 1", "partial", "недосказанное", 25, 27)
        backend._refresh()
        backend._listener.on_permission(__import__("govorilka.audio_base", fromlist=["x"]).PermissionDeniedError("ScreenCapture", "Нет доступа"))
        backend.toast.emit("Готово", "success")
        backend.toast.emit("Ошибка", "error")
        root.findChild(QObject, "settings").open()
        backend.radialRequested.emit(300, 300)
        backend.controller.state = AppState.RECORDING
        backend.stateChanged.emit()
        for theme in ("light", "dark"):
            backend.controller.settings = Settings(theme=theme, reduce_motion=theme == "light")
            backend.settingsChanged.emit()
            qapp.processEvents()

    problems = [m for m in _qml_messages(qapp, exercise) if any(bad in m for bad in BAD)]
    assert problems == []


def test_recording_pill_shows_only_while_recording_with_the_main_window_out_of_the_way(backend, qapp):
    from govorilka.qt.app import create_engine

    engine = create_engine(backend)
    root = engine.rootObjects()[0]
    pill = root.findChild(QObject, "pill")
    assert pill is not None
    backend.controller.settings = Settings(show_indicator=True)
    backend.settingsChanged.emit()
    root.hide()
    backend.controller.state = AppState.RECORDING
    backend.stateChanged.emit()
    assert pump(qapp, lambda: pill.property("visible") is True), "плашка не показалась, хотя запись идёт, а окно скрыто"
    backend.controller.state = AppState.IDLE
    backend.stateChanged.emit()
    assert pump(qapp, lambda: pill.property("visible") is False)


def test_radial_menu_opens_even_when_the_main_window_is_hidden(backend, qapp):
    """Главное окно в трее — меню по горячей клавише всё равно должно появиться."""
    from govorilka.qt.app import create_engine

    engine = create_engine(backend)
    root = engine.rootObjects()[0]
    radial = root.findChild(QObject, "radial")
    root.hide()
    backend.radialRequested.emit(400, 300)
    assert pump(qapp, lambda: radial.property("visible") is True), "круговое меню не открылось при скрытом главном окне"
    assert radial.property("width") >= 400


# ---------- подписи говорящих в ленте ----------


def test_rows_keep_grouping_and_color_after_a_speaker_is_renamed(qapp):
    colors = SpeakerColors()
    before = [speech("Собеседник 2", 1, "а"), speech("Собеседник 1", 5, "б"), speech("Собеседник 2", 9, "в")]
    rows_before = build_rows(before, [], colors)
    transcript = Transcript(datetime(2026, 1, 1), "т")
    for u in before:
        transcript.add(Utterance(u.speaker, u.start, u.text, u.end, u.source, u.speaker))
    transcript.rename_voice("Собеседник 2", "Аня")
    rows_after = build_rows(transcript.utterances, [], colors)
    assert [r.speaker for r in rows_after] == ["Аня", "Собеседник 1", "Аня"]
    assert [r.color for r in rows_after] == [r.color for r in rows_before]  # имя не перекрашивает человека
    assert [r.voice_id for r in rows_after] == ["Собеседник 2", "Собеседник 1", "Собеседник 2"]


def test_backend_rename_updates_the_feed_and_confirms(backend, qapp, tmp_path, monkeypatch):
    from govorilka import controller as controller_module

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(Utterance("Собеседник 1", 3, "привет", 5, "system", "Собеседник 1"))
    backend.controller.transcript = transcript
    backend.controller.last_file = tmp_path / "x.md"
    backend._on_transcript(transcript, tmp_path / "x.md")
    backend._refresh()
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.renameSpeaker("Собеседник 1", "Аня")
    assert pump(qapp, lambda: backend.transcript.rows[0].speaker == "Аня")
    assert toasts and "Аня" in toasts[0][0]
    backend.renameSpeaker("Собеседник 1", "   ")  # пустое имя игнорируется молча
    assert backend.transcript.rows[0].speaker == "Аня"


def test_forgetting_voices_reports_the_count(backend, qapp, tmp_path, monkeypatch):
    import numpy as np

    from govorilka import controller as controller_module
    from govorilka.voices import VoiceBook

    monkeypatch.setattr(controller_module, "DATA_DIR", tmp_path)
    book = VoiceBook(tmp_path / "voices.json")
    book.remember("Аня", np.ones(256, np.float32))
    book.save()
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append(text))
    assert backend.knownVoices == 1
    backend.forgetVoices()
    assert backend.knownVoices == 0 and toasts[-1] == "Забыл голосов: 1"


def test_key_watch_stays_on_while_any_window_needs_it(backend, qapp):
    backend.watchKeys("settings", True)
    backend.watchKeys("tour", True)
    backend.watchKeys("settings", False)
    assert backend._capture_timer.isActive()  # закрыли настройки — подсветка в знакомстве живёт
    backend.watchKeys("tour", False)
    assert not backend._capture_timer.isActive()


def test_start_button_never_stops_a_running_recording(backend, qapp):
    calls = []
    backend.controller.start_recording = lambda title="": calls.append("start")
    backend.controller.state = AppState.RECORDING
    backend.startRecording("")
    assert calls == []
    backend.controller.state = AppState.IDLE
    backend.startRecording("")
    assert calls == ["start"]


def test_pause_and_mark_explain_themselves_when_nothing_is_recorded(backend, qapp):
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append(text))
    backend.togglePause()
    backend.addMark()
    assert len(toasts) == 2 and "во время записи" in toasts[0] and "важный момент" in toasts[1]


def test_claude_workdir_can_be_cleared_but_other_texts_keep_their_value():
    current = Settings(claude_workdir="C:/work", transcripts_dir="C:/t")
    result = map_to_settings(current, {"claude_workdir": "  ", "transcripts_dir": ""})
    assert result.claude_workdir == "" and result.transcripts_dir == "C:/t"


def test_window_action_brings_back_a_minimized_window(qapp, tmp_path, monkeypatch):
    from PySide6.QtGui import QWindow

    from govorilka.qt import backend as backend_module
    from govorilka.qt.app import create_engine

    monkeypatch.setattr(backend_module, "DATA_DIR", tmp_path)
    settings = Settings(transcripts_dir=str(tmp_path), tour_done=True)
    backend = Backend(lambda listener: Controller(listener, settings, hotkeys=NoHotkeys()))
    engine = create_engine(backend, strict=True)
    window = engine.rootObjects()[0]
    assert pump(qapp, window.isExposed)
    window.showMinimized()
    assert pump(qapp, lambda: window.visibility() == QWindow.Visibility.Minimized)
    backend.windowRequested.emit()  # то же, что «Окно» в круговом меню и в трее
    assert pump(qapp, lambda: window.visibility() != QWindow.Visibility.Minimized and window.isVisible())
    window.hide()
    assert pump(qapp, lambda: not window.isVisible())
    backend.windowRequested.emit()  # окно было убрано в трей
    assert pump(qapp, window.isVisible)
    window.hide()
    # Уничтожаем оба объекта здесь же, не откладывая: удаление через deleteLater/сборку мусора
    # в чужом pump() позже роняло процесс сегфолтом (QML ссылается на бэкенд, у бэкенда таймеры).
    import shiboken6

    shiboken6.delete(engine)
    backend.shutdown()
    backend.setParent(None)
    shiboken6.delete(backend)
    assert not shiboken6.isValid(backend)


def test_mac_overlay_sets_the_three_window_properties_in_order():
    from govorilka.qt import mac_overlay

    calls = []

    def send(receiver, selector, restype=None, argtypes=(), args=()):
        calls.append((selector, args))
        return 1234 if selector == "window" else None

    assert mac_overlay.apply(77, send=send)
    assert [c[0] for c in calls] == ["window", "styleMask", "setStyleMask:", "setHidesOnDeactivate:", "setCollectionBehavior:", "setLevel:"]
    assert calls[2][1][0] & mac_overlay.NONACTIVATING_PANEL  # панель не активирует приложение
    assert calls[3][1] == (False,)  # не прятать, когда приложение неактивно
    behavior = calls[4][1][0]
    assert behavior & mac_overlay.CAN_JOIN_ALL_SPACES and behavior & mac_overlay.FULL_SCREEN_AUXILIARY
    assert calls[5][1] == (mac_overlay.LEVEL_POP_UP_MENU,)


def test_mac_overlay_never_breaks_the_app():
    from govorilka.qt import mac_overlay

    assert mac_overlay.apply(77, send=lambda *a, **k: None) is False  # у вида нет окна
    assert mac_overlay.apply(77, send=lambda *a, **k: (_ for _ in ()).throw(OSError("нет"))) is False
    if sys.platform != "darwin":
        assert mac_overlay.apply(77) is False  # вне macOS ничего не делает


def test_access_rows_are_empty_outside_macos_and_know_all_four_permissions(backend, qapp):
    from govorilka import permissions

    assert [row[0] for row in permissions.ACCESS_ROWS] == ["microphone", "screen", "input", "accessibility"]
    if sys.platform != "darwin":
        assert backend.access == [] and backend.accessAvailable is False
        assert set(permissions.access_status().values()) == {None}


def test_privacy_links_point_to_the_right_system_settings_pane():
    from govorilka import permissions

    assert permissions.privacy_link("Microphone") == "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
    assert permissions.privacy_link("ListenEvent").endswith("Privacy_ListenEvent")


def test_reset_all_resets_every_service_and_reports_failures(monkeypatch):
    from govorilka import permissions

    seen = []
    monkeypatch.setattr(permissions, "reset_permission", lambda service, bundle_id=permissions.BUNDLE_ID: seen.append(service) or (None if service != "Accessibility" else "нет прав"))
    problems = permissions.reset_all()
    assert seen == list(permissions.ALL_SERVICES) and problems == ["Accessibility: нет прав"]


def test_reset_all_from_the_app_quits_only_when_everything_was_reset(backend, qapp, monkeypatch):
    from govorilka import permissions

    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append(kind))
    monkeypatch.setattr(permissions, "can_reset", lambda: True)
    monkeypatch.setattr(permissions, "reset_all", lambda: ["Microphone: не вышло"])
    backend.resetAllPermissions()
    assert toasts == ["error"]  # не вышло — не закрываем приложение, человек видит причину


def test_microphone_and_automation_statuses_are_decoded():
    from govorilka import permissions

    assert permissions.decode_microphone(3) is True  # разрешено
    assert permissions.decode_microphone(2) is False and permissions.decode_microphone(1) is False
    assert permissions.decode_microphone(0) is None and permissions.decode_microphone(None) is None
    assert permissions.decode_automation(0) is True and permissions.decode_automation(-1743) is False
    assert permissions.decode_automation(-1744) is None and permissions.decode_automation(-600) is None


def test_allow_button_first_asks_then_opens_the_pane_on_the_next_click(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    asked, opened = [], []
    monkeypatch.setattr(permissions, "request", asked.append)
    monkeypatch.setattr(backend_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    monkeypatch.setattr(permissions, "access_status", lambda: {"screen": None, "microphone": True})
    backend.requestAccess("screen")
    assert pump(qapp, lambda: asked == ["screen"])
    pump(qapp, lambda: False, timeout=0.3)
    assert opened == []  # системный запрос на экране: раздел настроек поверх него не открываем
    backend.requestAccess("screen")
    assert pump(qapp, lambda: opened)
    assert asked == ["screen"] and opened[0].endswith("Privacy_ScreenCapture")  # запрос не повторяется, открылся нужный раздел
    opened.clear()
    backend.requestAccess("microphone")  # разрешили в ответ на запрос — настройки не нужны
    assert pump(qapp, lambda: asked.count("microphone") == 1)
    pump(qapp, lambda: False, timeout=0.3)
    assert opened == []
    backend.requestAccess("нет-такого")  # неизвестная служба игнорируется
    assert "нет-такого" not in asked


def test_refused_screen_access_opens_the_pane_at_once(backend, qapp, monkeypatch):
    # macOS показывает свой запрос записи экрана один раз: после отказа он не появится,
    # поэтому первое же нажатие обязано открыть раздел настроек, иначе кнопка кажется сломанной
    from conftest import pump

    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    asked, opened = [], []
    monkeypatch.setattr(permissions, "request", asked.append)
    monkeypatch.setattr(backend_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    monkeypatch.setattr(permissions, "access_status", lambda: {"screen": False, "input": False, "microphone": None})
    backend.requestAccess("screen")
    assert pump(qapp, lambda: opened) and opened[0].endswith("Privacy_ScreenCapture")
    assert asked == []  # запрос не показываем: macOS его уже не покажет
    opened.clear()
    backend.requestAccess("input")
    assert pump(qapp, lambda: opened) and opened[0].endswith("Privacy_ListenEvent")


def test_fresh_monitoring_request_is_asked_before_opening_the_pane(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    asked, opened = [], []
    monkeypatch.setattr(permissions, "request", asked.append)
    monkeypatch.setattr(backend_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    monkeypatch.setattr(permissions, "access_status", lambda: {"input": None})
    backend.requestAccess("input")
    assert pump(qapp, lambda: asked == ["input"])
    pump(qapp, lambda: False, timeout=0.3)
    assert opened == []  # человек ещё не ответил — раздел не мешает системному запросу


def test_denied_microphone_opens_the_pane_right_after_the_prompt_was_refused(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    opened = []
    monkeypatch.setattr(permissions, "request", lambda key: None)
    monkeypatch.setattr(backend_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    monkeypatch.setattr(permissions, "access_status", lambda: {"microphone": False})
    backend.requestAccess("microphone")
    assert pump(qapp, lambda: opened) and opened[0].endswith("Privacy_Microphone")


def test_quit_request_lets_the_window_close_instead_of_hiding_to_tray(backend, qapp):
    assert backend.quitting is False
    backend.begin_quit()
    assert backend.quitting is True  # окно в этот момент закрывается по-настоящему
    backend._end_quit()
    assert backend.quitting is False


def test_autostart_refuses_a_path_that_will_not_exist_after_reboot():
    from govorilka import autostart

    assert autostart.unstable_location("/private/var/folders/x/AppTranslocation/ABC/d/Govorilka.app/Contents/MacOS/Govorilka")
    assert autostart.unstable_location("/Volumes/Govorilka/Govorilka.app/Contents/MacOS/Govorilka")
    assert not autostart.unstable_location("/Applications/Govorilka.app/Contents/MacOS/Govorilka")



def test_loading_indicator_follows_the_download_status(backend, qapp):
    states = []
    backend.loadChanged.connect(lambda: states.append((backend.loading, round(backend.loadFraction, 2))))
    backend._set_status("Скачиваю модель распознавания: 120 из 852 МБ (14%)")
    assert backend.loading is True and backend.loadFraction == 0.14
    backend._set_status("Скачиваю детектор речи: 1 МБ…")  # размер неизвестен — кольцо крутится
    assert backend.loading is True and backend.loadFraction == -1.0
    from govorilka.engines import LOADING

    backend._set_status(LOADING)
    assert backend.loading is True and backend.loadFraction == -1.0
    backend._set_status("Модели готовы")
    assert backend.loading is False
    assert states[0] == (True, 0.14) and states[-1] == (False, -1.0)


def test_prefetch_downloads_only_missing_models_smallest_first(monkeypatch):
    from govorilka import models

    downloaded = {"silero"}
    monkeypatch.setattr(models, "is_downloaded", lambda kind, name: name in downloaded)
    assert [label for _k, _n, label in models.missing("gigaam-v3-e2e-rnnt")] == ["модель голосов", "модель распознавания"]
    order, statuses = [], []
    monkeypatch.setattr(models, "_download", lambda kind, name, label, on_status: order.append(kind) or downloaded.add(name))
    assert models.prefetch("gigaam-v3-e2e-rnnt", statuses.append) is True
    assert order == ["se", "asr"] and statuses[-1] == models.DOWNLOADED
    assert models.prefetch("gigaam-v3-e2e-rnnt", statuses.append) is False  # всё уже скачано: ничего не делаем


def test_custom_model_check_reports_a_missing_folder_and_a_bad_address(backend, qapp):
    from conftest import pump

    results = []
    backend.customModelChecked.connect(lambda ok, message, key: results.append((ok, message, key)))
    backend.checkCustomModel("dir", r"E:\такой\папки\нет", "nemo-conformer-ctc", False)
    assert pump(qapp, lambda: len(results) == 1, timeout=20)
    ok, message, key = results[0]
    assert ok is False and key == "" and message  # человек видит причину, настройки не меняются
    backend.checkCustomModel("hf", "просто слово", "", False)
    assert pump(qapp, lambda: len(results) == 2, timeout=20)
    assert results[1][0] is False and "автор/репозиторий" in results[1][1]


def test_model_list_ends_with_the_custom_item_and_labels_custom_keys(backend):
    from govorilka import asr_models

    assert backend.models[-1]["id"] == "__custom__"
    assert {entry["id"] for entry in backend.models[:-1]} >= {"gigaam-v3-e2e-rnnt", "gigaam-v3-e2e-rnnt@int8"}
    assert backend.isCustomModel(asr_models.hf_key("a/b")) and not backend.isCustomModel("gigaam-v3-e2e-ctc")
    assert backend.modelLabel(asr_models.hf_key("a/b")) == "Своя модель: a/b"


def test_manual_update_check_shows_the_new_version_or_says_you_are_up_to_date(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import updates, version

    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((kind, text)))
    newer = updates.UpdateInfo("9.9.9", "https://github.com/x/releases/9.9.9", "Что нового", "f.exe", "https://example/f.exe", 150_000_000, "ab")
    monkeypatch.setattr(updates, "check", lambda: newer)
    backend.checkForUpdates()
    assert backend.updateStatus == "checking"
    assert pump(qapp, lambda: backend.updateInfo.get("available") is True)
    assert backend.updateInfo["version"] == "9.9.9" and backend.updateStatus == "available" and backend.updateInfo["sizeMb"] == 143
    backend.dismissUpdate()  # «Позже»: плашка скрыта
    assert backend.updateInfo == {"available": False}
    monkeypatch.setattr(updates, "check", lambda: None)
    backend.checkForUpdates()
    assert pump(qapp, lambda: backend.updateStatus == "latest")
    assert ("success", f"У вас последняя версия: {version.VERSION}") in toasts


def test_update_check_failure_is_loud_only_when_you_asked(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import updates

    def fail():
        raise updates.UpdateError("нет связи с GitHub (таймаут)")

    monkeypatch.setattr(updates, "check", fail)
    backend.checkForUpdates()
    assert pump(qapp, lambda: backend.updateStatus == "error") and "нет связи" in backend.updateMessage
    backend.controller.check_for_update(manual=False)  # автопроверка: тихо
    pump(qapp, lambda: False, timeout=0.4)
    assert backend.updateStatus == "error" or backend.updateStatus == ""  # не показывает людям лишнего


def test_skipped_version_is_not_offered_again_by_the_automatic_check(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import controller as controller_module
    from govorilka import updates

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    newer = updates.UpdateInfo("9.9.9", "https://example/p", "", "", "", 0, "")
    monkeypatch.setattr(updates, "check", lambda: newer)
    backend.checkForUpdates()
    assert pump(qapp, lambda: backend.updateStatus == "available")
    backend.skipUpdate()
    assert backend.settings["skipped_update"] == "9.9.9" and backend.updateInfo == {"available": False}
    backend.controller.check_for_update(manual=False)  # автопроверка про пропущенную версию молчит
    pump(qapp, lambda: False, timeout=0.5)
    assert backend.updateInfo == {"available": False}
    backend.checkForUpdates()  # а вручную показываем всё равно
    assert pump(qapp, lambda: backend.updateStatus == "available")


def test_automatic_check_is_off_for_source_runs_and_when_disabled(backend, monkeypatch):
    from govorilka import version

    c = backend.controller
    c._schedule_update_check(1)
    assert c._update_timer is None  # из исходников (dev) автопроверка не запускается
    monkeypatch.setattr(version, "is_release", lambda: True)
    c.settings = c.settings.__class__(check_updates=False)
    c._schedule_update_check(1)
    assert c._update_timer is None
    c.settings = c.settings.__class__(check_updates=True)
    c._schedule_update_check(3600)
    assert c._update_timer is not None
    c._update_timer.cancel()


def test_install_update_prepares_swaps_and_quits_the_app(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import installer, updates

    info = updates.UpdateInfo("9.9.9", "https://github.com/x", "", "f.exe", "https://github.com/f.exe", 100, "ab")
    backend._update = info
    calls = []
    monkeypatch.setattr(installer, "can_install", lambda: True)
    monkeypatch.setattr(installer, "install", lambda i, status: calls.append("install"))
    quits = []
    monkeypatch.setattr(backend, "quit", lambda: quits.append(1))
    backend.installUpdate()
    assert backend.installing
    assert pump(qapp, lambda: quits, timeout=5)
    assert calls == ["install"]


def test_install_update_failure_keeps_the_app_and_explains(backend, qapp, monkeypatch):
    from conftest import pump

    from govorilka import installer, updates

    backend._update = updates.UpdateInfo("9.9.9", "https://github.com/x", "", "f.exe", "https://github.com/f.exe", 100, "ab")
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((kind, text)))
    monkeypatch.setattr(installer, "can_install", lambda: True)

    def broken(*a, **k):
        raise installer.InstallError("Контрольная сумма не совпала")

    monkeypatch.setattr(installer, "install", broken)
    quits = []
    monkeypatch.setattr(backend, "quit", lambda: quits.append(1))
    backend.installUpdate()
    assert pump(qapp, lambda: toasts, timeout=5)
    assert not backend.installing and not quits and "Контрольная сумма" in toasts[0][1]


def test_install_update_falls_back_to_browser_when_not_installable(backend, monkeypatch):
    from govorilka import installer, updates

    backend._update = updates.UpdateInfo("9.9.9", "https://github.com/x", "", "f.exe", "https://github.com/f.exe", 100, "ab")
    monkeypatch.setattr(installer, "can_install", lambda: False)
    opened = []
    monkeypatch.setattr(backend, "downloadUpdate", lambda: opened.append(1))
    backend.installUpdate()
    assert opened and not backend.installing


# ---------- выделение текста в ленте ----------


def test_selection_text_is_a_fragment_inside_one_line_and_labelled_lines_across_several():
    model = TranscriptModel()
    model.update([speech("Я", 1, "Первая фраза про сроки"), Utterance("", 3, "Важное", 3, SOURCE_MARK), speech("Собеседник 1", 5, "Вторая фраза")], [])
    assert model.selection_text(0, 7, 0, 12) == "фраза"
    assert model.selection_text(2, 6, 0, 7) == "[00:01] Я: фраза про сроки\n[00:03] ★ Важное\n[00:05] Собеседник 1: Вторая"  # тянули снизу вверх
    assert model.selection_text(0, 0, 9, 10**6).endswith("Собеседник 1: Вторая фраза")  # «до конца» за краем ленты
    assert TranscriptModel().selection_text(0, 0, 1, 1) == ""


@pytest.fixture
def feed(qapp):
    """Настоящая лента TranscriptView в окне: протягиваем мышью и жмём Ctrl+C, как человек."""
    from PySide6.QtCore import QUrl
    from PySide6.QtQml import QQmlComponent, QQmlEngine

    from govorilka.config import QML_DIR

    model = TranscriptModel()
    model.update([speech("Я", 1, "Первая фраза про проект и сроки"), speech("Собеседник 1", 5, "Вторая фраза от собеседника")], [])
    engine = QQmlEngine()
    engine.addImportPath(str(QML_DIR))
    engine.rootContext().setContextProperty("feedModel", model)
    component = QQmlComponent(engine)
    component.setData(
        f'import QtQuick\nimport QtQuick.Window\nimport "{QUrl.fromLocalFile(str(QML_DIR)).toString()}"\n'
        'Window { width: 700; height: 500; visible: true\n'
        '  property var copied: []\n'
        '  TranscriptView { objectName: "feed"; anchors.fill: parent; model: feedModel\n'
        '    onCopyRequested: (a, b, c, d) => copied = [a, b, c, d] } }'.encode(),
        QUrl.fromLocalFile(str(QML_DIR / "feed_test.qml")),
    )
    window = component.create()
    assert window is not None, component.errorString()
    pump(qapp, lambda: False, timeout=0.5)
    yield window, model
    # Окно удаляем сразу и раньше движка: иначе отложенное удаление дошло бы до окна уже без движка — падение в другом тесте.
    from PySide6.QtCore import QEvent

    window.close()
    window.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    del window, component
    engine.deleteLater()
    qapp.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def bodies(window):
    def walk(item):
        yield item
        for child in item.childItems():
            yield from walk(child)

    return [i for i in walk(window.contentItem()) if i.metaObject().className().startswith("QQuickTextEdit")]


def test_dragging_selects_across_replies_and_ctrl_c_copies_them(feed, qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    window, model = feed
    first, second = bodies(window)[:2]
    start, end = first.mapToScene(QPointF(60, 8)), second.mapToScene(QPointF(40, 8))
    QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(start.x()), int(start.y())))
    for step in range(1, 13):
        y = start.y() + (end.y() - start.y()) * step / 12
        x = start.x() + (end.x() - start.x()) * step / 12
        QTest.mouseMove(window, QPoint(int(x), int(y)), 10)
    QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(end.x()), int(end.y())))
    pump(qapp, lambda: False, timeout=0.1)
    assert first.property("selectedText") and second.property("selectedText")  # подсвечены обе реплики
    QTest.keyClick(window, Qt.Key_C, Qt.ControlModifier)  # на Mac Qt называет так ⌘
    assert pump(qapp, lambda: bool(window.property("copied").toVariant()))
    text = model.selection_text(*[int(v) for v in window.property("copied").toVariant()])
    assert text.startswith("[00:01] Я: ") and "\n[00:05] Собеседник 1: Вт" in text


def test_click_clears_the_selection_and_ctrl_a_selects_everything(feed, qapp):
    from PySide6.QtCore import QPoint, QPointF, Qt
    from PySide6.QtTest import QTest

    window, _ = feed
    first, second = bodies(window)[:2]
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(first.mapToScene(QPointF(10, 8)).x()), int(first.mapToScene(QPointF(10, 8)).y())))
    QTest.keyClick(window, Qt.Key_A, Qt.ControlModifier)  # на Mac Qt называет так ⌘
    pump(qapp, lambda: False, timeout=0.1)
    assert first.property("selectedText") == first.property("text") and second.property("selectedText") == second.property("text")
    point = first.mapToScene(QPointF(30, 8))
    QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(point.x()), int(point.y())))
    pump(qapp, lambda: False, timeout=0.1)
    assert not first.property("selectedText") and not second.property("selectedText")


# ---------- диктовка ----------


def test_dictated_text_is_pasted_and_the_old_clipboard_comes_back(backend, qapp, monkeypatch):
    from PySide6.QtGui import QGuiApplication

    from govorilka.qt import autopaste

    clipboard = QGuiApplication.clipboard()
    clipboard.setText("то, что было в буфере")
    pasted = []
    monkeypatch.setattr(autopaste, "paste_at_cursor", lambda: pasted.append(clipboard.text()))
    backend._on_dictation_text("Купить хлеб.")
    assert pump(qapp, lambda: pasted == ["Купить хлеб."])  # в момент Ctrl+V в буфере диктовка
    assert pump(qapp, lambda: clipboard.text() == "то, что было в буфере")  # а потом прежнее содержимое


def test_without_accessibility_the_text_stays_in_the_clipboard_with_a_hint(backend, qapp, monkeypatch):
    from PySide6.QtGui import QGuiApplication

    from govorilka.qt import autopaste

    def refuse():
        raise autopaste.NoPermissionError("нет доступа")

    monkeypatch.setattr(autopaste, "paste_at_cursor", refuse)
    backend._on_dictation_text("Купить хлеб.")
    assert pump(qapp, lambda: "Универсальный доступ" in backend.dictationNote)
    pump(qapp, lambda: False, timeout=0.8)
    assert QGuiApplication.clipboard().text() == "Купить хлеб."  # вставить можно руками


def test_empty_dictation_says_it_heard_nothing(backend):
    backend._on_dictation_text("  ")
    assert "Не расслышал" in backend.dictationNote


def test_dictation_phase_and_level_reach_qml(backend):
    backend._on_dictation("listening")
    backend._on_level("dictation", 0.1)
    assert backend.dictationPhase == "listening" and backend.dictationLevel > 0.5
    backend._on_dictation("")
    assert backend.dictationPhase == "" and backend.dictationLevel == 0


# ---------- каталог моделей ----------


def test_catalog_download_reports_progress_and_marks_the_model(backend, qapp, monkeypatch):
    from govorilka import models as model_files

    def fake_download(kind, key, label, on_status):
        on_status(model_files.format_progress(label, 50 * model_files.MB, 100 * model_files.MB))
        time.sleep(0.2)

    import time

    monkeypatch.setattr(model_files, "ensure_downloaded", fake_download)
    backend.downloadModel("t-tech/t-one")
    assert backend.modelDownloading == "t-tech/t-one"
    assert pump(qapp, lambda: backend.modelDownloadFraction == 0.5)
    assert pump(qapp, lambda: backend.modelDownloading == "")
    entry = next(m for m in backend.catalog if m["key"] == "t-tech/t-one")
    assert entry["downloaded"] is True and entry["accuracy"] == 93


def test_catalog_refuses_to_delete_the_chosen_model_and_deletes_another(backend, monkeypatch, tmp_path):
    from govorilka import asr_models

    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append(text))
    backend.deleteModel(backend.controller.settings.model)
    assert "сейчас выбрана" in toasts[-1]
    folder = tmp_path / "vosk"
    folder.mkdir()
    (folder / "model.onnx").write_bytes(b"0" * 2_000_000)
    real_parse = asr_models.parse
    monkeypatch.setattr(asr_models, "parse", lambda key: real_parse(key).__class__(**{**real_parse(key).__dict__, "local_dir": folder}))
    backend.deleteModel("alphacep/vosk-model-small-ru@int8")
    assert not folder.exists() and "освобождено 1 МБ" in toasts[-1]


def test_delete_model_does_not_claim_success_when_the_folder_stays(backend, monkeypatch, tmp_path):
    # файлы заняты другим процессом (Windows): rmtree не справился — каталог и плашка не должны врать
    import govorilka.qt.backend as backend_module
    from govorilka import asr_models

    folder = tmp_path / "vosk"
    folder.mkdir()
    (folder / "model.onnx").write_bytes(b"0" * 2_000_000)
    real_parse = asr_models.parse
    monkeypatch.setattr(asr_models, "parse", lambda key: real_parse(key).__class__(**{**real_parse(key).__dict__, "local_dir": folder}))
    monkeypatch.setattr(backend_module.shutil, "rmtree", lambda *args, **kwargs: None)
    key = "alphacep/vosk-model-small-ru@int8"
    backend._downloaded[key] = True
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.deleteModel(key)
    assert folder.exists()
    assert backend._downloaded[key] is True  # не «удалена», пока папка на диске
    assert toasts[-1][1] == "error" and "не удалилась" in toasts[-1][0]


# ---------- подпись отметки ----------


def marked_backend(backend, tmp_path):
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(speech("Я", 1, "Привет", "mic"))
    transcript.add(Utterance("", 5, "Отметка", 5, SOURCE_MARK))
    transcript.add(Utterance("", 9, "Пауза", 9, SOURCE_NOTE))
    backend._on_transcript(transcript, tmp_path / "созвон.md")
    backend.controller.transcript = transcript
    backend.controller.last_file = tmp_path / "созвон.md"
    backend._refresh()
    return transcript


def test_a_mark_can_be_signed_in_your_own_words_and_the_file_follows(backend, tmp_path):
    transcript = marked_backend(backend, tmp_path)
    row = next(i for i, r in enumerate(backend._model.rows) if r.kind == "mark")
    backend.editMark(row, "договорились про срок")
    assert [u.text for u in transcript.utterances if u.source == SOURCE_MARK] == ["договорились про срок"]
    assert "★ договорились про срок" in (tmp_path / "созвон.md").read_text(encoding="utf-8")
    backend.editMark(row, "   ")  # пусто — прежняя подпись
    assert [u.text for u in transcript.utterances if u.source == SOURCE_MARK] == ["Отметка"]


def test_a_mark_can_be_removed_but_a_persons_line_and_a_pause_cannot(backend, tmp_path):
    transcript = marked_backend(backend, tmp_path)
    kinds = [r.kind for r in backend._model.rows]
    backend.editMark(kinds.index("speech"), "взлом")  # реплику человека так не меняем
    backend.editMark(kinds.index("note"), "взлом")  # паузу тоже
    assert [u.text for u in transcript.utterances if u.source != SOURCE_MARK] == ["Привет", "Пауза"]
    backend.deleteMark(kinds.index("mark"))
    assert not [u for u in transcript.utterances if u.source == SOURCE_MARK]
    assert "★" not in (tmp_path / "созвон.md").read_text(encoding="utf-8")


def test_clicking_the_mark_in_the_feed_asks_to_edit_it_but_dragging_does_not(qapp):
    from PySide6.QtCore import QPoint, QPointF, QUrl, Qt
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtTest import QTest

    from govorilka.config import QML_DIR

    model = TranscriptModel()
    model.update([speech("Я", 1, "Привет"), Utterance("", 5, "договорились про срок", 5, SOURCE_MARK)], [])
    engine = QQmlEngine()
    engine.addImportPath(str(QML_DIR))
    engine.rootContext().setContextProperty("feedModel", model)
    component = QQmlComponent(engine)
    component.setData(
        f'import QtQuick\nimport QtQuick.Window\nimport "{QUrl.fromLocalFile(str(QML_DIR)).toString()}"\n'
        'Window { width: 700; height: 500; visible: true\n'
        '  property var asked: []\n'
        '  TranscriptView { anchors.fill: parent; model: feedModel\n'
        '    onEditMarkRequested: (row, text) => asked = [row, text] } }'.encode(),
        QUrl.fromLocalFile(str(QML_DIR / "mark_test.qml")),
    )
    window = component.create()
    assert window is not None, component.errorString()
    pump(qapp, lambda: False, timeout=0.5)
    try:
        chip = next(i for i in bodies_all(window) if i.objectName() == "markChip")
        point = chip.mapToScene(QPointF(chip.width() / 2, chip.height() / 2))
        target = QPoint(int(point.x()), int(point.y()))
        QTest.mouseMove(window, target, 10)
        QTest.mousePress(window, Qt.LeftButton, Qt.NoModifier, target)
        QTest.mouseMove(window, QPoint(target.x() + 60, target.y()), 10)  # потянули: это выделение, а не щелчок
        QTest.mouseRelease(window, Qt.LeftButton, Qt.NoModifier, QPoint(target.x() + 60, target.y()))
        pump(qapp, lambda: False, timeout=0.1)
        assert not window.property("asked").toVariant()
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, target)
        assert pump(qapp, lambda: bool(window.property("asked").toVariant()))
        assert window.property("asked").toVariant() == [1, "договорились про срок"]
    finally:
        window.close()
        window.deleteLater()
        qapp.sendPostedEvents(None, __import__("PySide6.QtCore", fromlist=["QEvent"]).QEvent.Type.DeferredDelete)
        del window, component
        engine.deleteLater()


def test_clicking_the_pencil_and_the_name_in_the_feed_reach_their_buttons(qapp):
    # селектор ленты лежит поверх строк и клики забирает себе: имя и карандаш он пропускает вниз,
    # иначе правка реплики и подпись говорящего были мёртвыми кнопками
    from PySide6.QtCore import QPoint, QPointF, QUrl, Qt
    from PySide6.QtQml import QQmlComponent, QQmlEngine
    from PySide6.QtTest import QTest

    from govorilka.config import QML_DIR

    model = TranscriptModel()
    model.update([speech("Собеседник 1", 1, "Привет")], [])
    engine = QQmlEngine()
    engine.addImportPath(str(QML_DIR))
    engine.rootContext().setContextProperty("feedModel", model)
    component = QQmlComponent(engine)
    component.setData(
        f'import QtQuick\nimport QtQuick.Window\nimport "{QUrl.fromLocalFile(str(QML_DIR)).toString()}"\n'
        'Window { width: 700; height: 500; visible: true\n'
        '  property var askedEdit: []\n  property var askedRename: []\n'
        '  TranscriptView { anchors.fill: parent; model: feedModel\n'
        '    onEditSpeechRequested: (row, text) => askedEdit = [row, text]\n'
        '    onRenameRequested: (id, name, tint) => askedRename = [id, name] } }'.encode(),
        QUrl.fromLocalFile(str(QML_DIR / "pencil_test.qml")),
    )
    window = component.create()
    assert window is not None, component.errorString()
    pump(qapp, lambda: False, timeout=0.5)
    try:
        QTest.mouseMove(window, QPoint(200, 60), 10)  # карандаш появляется при наведении на строку
        pencil = next(i for i in bodies_all(window) if "IconButton" in i.metaObject().className())
        assert pump(qapp, lambda: pencil.isVisible())
        point = pencil.mapToScene(QPointF(pencil.width() / 2, pencil.height() / 2))
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(point.x()), int(point.y())))
        assert pump(qapp, lambda: bool(window.property("askedEdit").toVariant()))
        assert window.property("askedEdit").toVariant() == [0, "Привет"]

        name = next(
            i for i in bodies_all(window)
            if "AbstractButton" in i.metaObject().className() and i.isVisible() and i.height() == 24
        )
        point = name.mapToScene(QPointF(name.width() / 2, name.height() / 2))
        QTest.mouseClick(window, Qt.LeftButton, Qt.NoModifier, QPoint(int(point.x()), int(point.y())))
        assert pump(qapp, lambda: bool(window.property("askedRename").toVariant()))
        assert window.property("askedRename").toVariant()[1] == "Собеседник 1"
    finally:
        window.close()
        window.deleteLater()
        qapp.sendPostedEvents(None, __import__("PySide6.QtCore", fromlist=["QEvent"]).QEvent.Type.DeferredDelete)
        del window, component
        engine.deleteLater()


def bodies_all(window):
    def walk(item):
        yield item
        for child in item.childItems():
            yield from walk(child)

    return list(walk(window.contentItem()))


# ---------- подсказки в звонке ----------


def test_assistant_states_reach_the_window(backend):
    backend._on_assistant("status", "Загружаю Qwen3 4B…")
    assert backend.assistantPhase == "loading" and "Qwen3" in backend.assistantNote
    backend._on_assistant("question", "Когда релиз?")
    assert backend.assistantPhase == "thinking" and backend.assistantQuestion == "Когда релиз?" and backend.assistantAnswer == ""
    backend._on_assistant("answer", "В пятницу")
    backend._on_assistant("done", "В пятницу, если закроем баги.")
    assert backend.assistantPhase == "ready" and backend.assistantAnswer.startswith("В пятницу, если")
    backend.setAssistantHidden(True)
    backend._on_assistant("off", "")
    assert backend.assistantPhase == "" and not backend.assistantHidden and backend.assistantAnswer == ""


def test_api_key_goes_to_the_system_keychain_not_to_settings(backend, monkeypatch):
    from govorilka import secrets_store

    stored = {}
    monkeypatch.setattr(secrets_store, "set_secret", lambda name, value: stored.__setitem__(name, value))
    backend.setAssistantKey("  sk-test  ")
    assert stored == {"assistant-api-key": "sk-test"} and backend.assistantKeySaved
    assert "sk-test" not in str(backend.settings)
    backend.setAssistantKey("")
    assert not backend.assistantKeySaved


def _nones(value, path="") -> list[str]:
    """Где внутри списков и словарей для QML лежит None."""
    if value is None:
        return [path or "<значение>"]
    if isinstance(value, dict):
        return [p for key, item in value.items() for p in _nones(item, f"{path}.{key}")]
    if isinstance(value, (list, tuple)):
        return [p for index, item in enumerate(value) for p in _nones(item, f"{path}[{index}]")]
    return []


def test_lists_and_maps_for_qml_hold_no_none(backend):
    # None внутри QVariantList/QVariantMap PySide отдаёт в QML обёрткой Python-объекта; на macOS чтение такой
    # обёртки из QML портило память, и окно настроек падало
    meta = backend.metaObject()
    found, checked = [], 0
    for index in range(meta.propertyCount()):
        prop = meta.property(index)
        if prop.typeName() in ("QVariantList", "QVariantMap"):
            checked += 1
            found += _nones(backend.property(prop.name()), prop.name())
    assert checked >= 10 and found == []


def test_mac_access_rows_carry_status_as_text(backend, monkeypatch):
    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    monkeypatch.setattr(backend_module.sys, "platform", "darwin")
    monkeypatch.setattr(permissions, "access_status", lambda: {"microphone": True, "screen": False, "input": None})
    backend._access_status = None
    rows = {row["id"]: row for row in backend._get_access()}
    assert rows["microphone"]["state"] == "yes"
    assert rows["screen"]["state"] == "no"
    assert rows["input"]["state"] == "unknown"
    assert rows["accessibility"]["state"] == "unknown"
    assert _nones(list(rows.values())) == []


def test_mac_menu_bar_is_in_russian_and_every_item_works(qapp):
    from govorilka.qt import mac_menu

    called = []
    names = ("show_window", "hide_window", "settings", "toggle_recording", "add_mark", "features", "tour", "quit_app")
    bar = mac_menu.build(**{name: (lambda n=name: called.append(n)) for name in names})
    menus = [action.menu() for action in bar.actions()]
    assert [m.title() for m in menus] == ["Говорилка", "Запись", "Окно", "Справка"]
    for menu in menus:
        for action in menu.actions():
            action.trigger()
    assert sorted(called) == sorted(names)  # у каждого пункта своё действие
    shortcuts = [a.shortcut().toString() for m in menus for a in m.actions() if not a.shortcut().isEmpty()]
    assert len(shortcuts) == len(set(shortcuts))  # одно сочетание — один пункт


# ---------- новые возможности 0.7.0: задачи, подсветка, живой текст ----------

def test_summary_actions_list_and_checkbox_survive_into_the_file(backend):
    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.summary = "### Кратко\nГоворили о релизе.\n\n### Задачи\n- Иван — подготовить стенды — до пятницы\n- Я — выслать счёт\n"
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))

    actions_list = backend.summaryActions
    assert [a["text"] for a in actions_list] == ["подготовить стенды", "выслать счёт"]
    assert actions_list[0]["owner"] == "Иван" and actions_list[0]["due"] == "до пятницы"
    assert all(not a["done"] for a in actions_list)

    backend.toggleAction(1)
    assert "- [x] Я — выслать счёт" in backend._transcript.summary  # отметка ушла в Markdown
    assert backend.summaryActions[1]["done"] is True
    assert backend.summaryActions[0]["done"] is False


def test_toggle_action_rolls_back_when_the_file_cannot_be_written(backend, tmp_path, monkeypatch):
    # отметка «сделано» живёт в файле: не записалось — в памяти она тоже откатывается, а не висит до перезапуска
    from govorilka import controller as controller_module
    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.summary = "### Задачи\n- Иван — подготовить стенды — до пятницы\n"
    backend.controller.transcript = transcript
    backend.controller.last_file = tmp_path / "a.md"
    backend._on_transcript(transcript, tmp_path / "a.md")

    def broken(path, text):
        raise OSError("диск полон")

    monkeypatch.setattr(controller_module, "write_atomic", broken)
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.toggleAction(0)
    assert backend._transcript.summary == "### Задачи\n- Иван — подготовить стенды — до пятницы\n"
    assert any(kind == "error" for _, kind in toasts)


def test_word_info_offers_dictionary_fix_and_fix_word_applies_it(backend, monkeypatch):
    from govorilka import words
    from govorilka.confidence import Mark
    from govorilka.transcript import Transcript, Utterance

    # как в реальном потоке: текст дошёл уже чистым, а осечка осталась (словарь не был уверен в замене)
    monkeypatch.setattr("govorilka.transcript.textclean.tidy", lambda text, names=(): text)
    monkeypatch.setattr(words, "correction", lambda word: "Ольга" if word == "Олга" else None)
    monkeypatch.setattr(words, "candidates", lambda word, limit=3: ["Ольга"] if word == "Олга" else [])

    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "Олга придёт", 2, "mic", "Я", marks=(Mark(0, 4, 0.2, "модель"),)))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()

    info = backend.wordInfo(0, 1)  # клик по «Олга»
    assert info["word"] == "Олга" and info["reason"] == "модель"
    assert info["suggestions"] == ["Ольга"]  # словарь русского языка предлагает правильное написание

    backend.fixWord(0, info["start"], info["end"], info["suggestions"][0])
    rows = backend._model.rows
    assert rows[0].text == "Ольга придёт" and rows[0].marks == ()  # после правки подсветки нет


def test_fix_word_on_a_replaced_replica_explains(backend, monkeypatch):
    # реплику уже уточнило распознавание: клик по старому месту не должен молчать
    from govorilka.transcript import Transcript, Utterance

    monkeypatch.setattr("govorilka.transcript.textclean.tidy", lambda text, names=(): text)  # add() сам правит «Олга»
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "Олга придёт", 2, "mic", "Я"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    transcript.edit_utterance(transcript.utterances[0], "Ольга придёт")  # реплика уже другая
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.fixWord(0, 0, 4, "Ольга")
    assert any("уже изменилась" in text for text, _ in toasts)


def test_live_text_follows_partials_and_clears_with_state(backend):
    from govorilka.pipeline import TextEvent

    backend._on_text(TextEvent("system", "Собеседник 1", "partial", "Недосказанная фраза", 1, 2))
    assert backend.liveText == "Недосказанная фраза"
    backend._on_text(TextEvent("system", "Собеседник 1", "final", "Недосказанная фраза.", 1, 2))
    assert backend.liveText == ""


def test_glossary_pairs_slot_matches_the_qml_call(backend, tmp_path, monkeypatch):
    # QML зовёт backend.glossaryPairs() без аргументов: слот обязан принимать ноль параметров,
    # иначе окно настроек получает «Insufficient arguments» и список личного словаря всегда пуст
    from govorilka import glossary

    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    assert backend.metaObject().indexOfMethod("glossaryPairs()") >= 0
    assert backend.glossaryPairs() == []
    backend.controller.glossary_add("джирой", "Jira")
    assert backend.glossaryPairs() == [{"variant": "джирой", "canonical": "Jira"}]


def test_glossary_pair_that_sanitizes_to_empty_is_reported(backend, tmp_path, monkeypatch):
    # вариант из одной запятой после чистки пуст: молча «не добавилось» — человек не поймёт, что не так
    from govorilka import glossary

    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.addGlossaryPair(",", "Kubernetes")
    assert any(kind == "error" for _, kind in toasts)


def test_radial_pause_without_recording_explains(backend):
    # радиальное меню зовёт контроллер напрямую — отказ паузы без записи обязан объясниться, как в слоте
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.radialAction("pause")
    assert any("Пауза работает во время записи" in text for text, _ in toasts)


def test_caldav_edit_for_a_disconnected_calendar_is_reported(backend, qapp):
    # календарь отключили между записью правки и отправкой: она не должна раствориться молча
    from govorilka.eventcal import CalEvent

    event = CalEvent(uid="e1", title="Встреча", start="2026-12-21T15:00:00+03:00",
                     end="2026-12-21T16:00:00+03:00", source="caldav", calendar="caldav:https://dav.example/cal/",
                     href="https://dav.example/cal/e1.ics")
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend._caldav_send(event, "put")
    assert pump(qapp, lambda: bool(toasts))
    assert any("не ушла в календарь" in text for text, _ in toasts)


def _backend_with_caldav_file(qapp, tmp_path, monkeypatch, content: bytes):
    # Backend вручную: файл подключений должен лежать до создания, сеть первого запуска глушим
    from govorilka.qt import backend as backend_module

    monkeypatch.setattr(backend_module, "DATA_DIR", tmp_path)
    monkeypatch.setattr(Backend, "_load_caldav", lambda self, entry: None)
    (tmp_path / "caldav.json").write_bytes(content)
    settings = Settings(transcripts_dir=str(tmp_path))
    created = Backend(lambda listener: Controller(listener, settings, hotkeys=NoHotkeys()))
    created.shutdown()
    return created


def test_broken_caldav_file_does_not_stop_the_app(qapp, tmp_path, monkeypatch):
    # «42» вместо списка подключений: раньше TypeError при старте приложения
    for content in (b"42", b"null", b'{"url": "https://dav.example"}', b"not json"):
        created = _backend_with_caldav_file(qapp, tmp_path, monkeypatch, content)
        assert created.caldavList == []


def test_caldav_entry_without_user_is_tolerated(qapp, tmp_path, monkeypatch):
    # запись без логина роняла свойство caldavList: KeyError на ровном месте в окне настроек
    created = _backend_with_caldav_file(qapp, tmp_path, monkeypatch, b'[{"url": "https://dav.example"}]')
    assert created.caldavList == [{"url": "https://dav.example", "user": ""}]


def test_caldav_entry_with_junk_field_types_is_normalized(qapp, tmp_path, monkeypatch):
    content = b'[{"url": "https://dav.example", "user": 5, "collections": "junk"}]'
    created = _backend_with_caldav_file(qapp, tmp_path, monkeypatch, content)
    assert created.caldavList == [{"url": "https://dav.example", "user": ""}]


def test_bom_in_caldav_file_keeps_connections(qapp, tmp_path, monkeypatch):
    # Блокнот добавляет BOM: раньше все подключения молча терялись
    content = b'\xef\xbb\xbf[{"url": "https://dav.example", "user": "u@example.com", "collections": []}]'
    created = _backend_with_caldav_file(qapp, tmp_path, monkeypatch, content)
    assert created.caldavList == [{"url": "https://dav.example", "user": "u@example.com"}]


def test_sector_for_non_finite_is_no_sector():
    # NaN/Inf в смещении роняли слот ValueError — круговое меню молча не открывалось
    nan, inf = float("nan"), float("inf")
    assert sector_for(nan, 0.0, 8, 10.0) == -1
    assert sector_for(0.0, nan, 8, 10.0) == -1
    assert sector_for(inf, 0.0, 8, 10.0) == -1
    assert sector_for(100.0, 0.0, 8, nan) == -1
    assert sector_for(100.0, 0.0, 8, 10.0) == 2  # нормальная работа не сломана


def test_map_to_settings_ignores_wrong_types():
    # None в строковое поле превращался в папку «None», а модель становилась «42» — и это сохранялось на диск
    current = Settings()
    assert map_to_settings(current, None) == current
    result = map_to_settings(current, {"transcripts_dir": None, "model": 42, "participants": ["Аня"], "hotkey": 7})
    assert result.transcripts_dir == current.transcripts_dir
    assert result.model == current.model
    assert result.participants == current.participants
    assert result.hotkey == current.hotkey


def test_save_as_os_error_is_explained_in_russian(backend, tmp_path, monkeypatch):
    # английский errno в плашке «Не сохранил: [Errno 13]…» человек не поймёт
    import errno

    def denied(path):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(backend.controller, "save_as", denied)
    errors = []
    backend.toast.connect(lambda text, kind: errors.append(text) if kind == "error" else None)
    backend.saveAs((tmp_path / "разговор.md").as_uri(), "*.md")
    assert errors and "Permission denied" not in errors[-1] and "место на диске" in errors[-1]


def test_add_caldav_secret_failure_is_explained_in_russian(backend, monkeypatch):
    from govorilka import secrets_store

    def exploded(name, value):
        raise RuntimeError("keyring backend exploded")

    monkeypatch.setattr(secrets_store, "set_secret", exploded)
    error = backend.addCaldav("https://dav.example", "user@example.com", "pw")
    assert "keyring backend exploded" not in error
    assert "хранилище" in error


def test_safe_slot_os_error_toast_is_russian(backend, monkeypatch):
    # общий механизм слотов: OSError показываем по-человечески, английский текст ОС — только в журнал
    import errno

    def denied(settings, autostart_on=None):
        raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(backend.controller, "update_settings", denied)
    errors = []
    backend.toast.connect(lambda text, kind: errors.append(text) if kind == "error" else None)
    backend.applySettings({}, False)
    assert errors and "Permission denied" not in errors[-1]


def test_live_keys_failure_is_explained_without_os_text(backend, monkeypatch):
    # сбой опроса клавиш показывал сырой английский {exc} прямо в настройках — теперь только в журнал
    class Broken:
        def snapshot(self):
            raise RuntimeError("secret-boom-123")

    monkeypatch.setattr(backend, "_get_keyboard", lambda: Broken())
    backend._tick_capture()
    assert "клавиши не читаются" in backend._live_keys and "secret" not in backend._live_keys


def test_safe_slot_other_errors_toast_is_russian_too(backend, monkeypatch):
    # не-OSError раньше показывал сырой {exc} из библиотеки пользователю; теперь детали — только в журнал.
    # Наши ValueError с русским объяснением («Не разобрал дату…») при этом не прячем.
    def exploded(settings, autostart_on=None):
        raise RuntimeError("keyring backend exploded token=secret")

    monkeypatch.setattr(backend.controller, "update_settings", exploded)
    errors = []
    backend.toast.connect(lambda text, kind: errors.append(text) if kind == "error" else None)
    backend.applySettings({}, False)
    assert errors and "exploded" not in errors[-1] and "secret" not in errors[-1]


def test_caldav_bad_url_is_rejected_before_password_store(backend):
    # «http://» без адреса раньше проходил проверку префикса и упирался в хранилище паролей
    error = backend.addCaldav("http://", "user@example.com", "pw")
    assert error and "адрес" in error.lower() and "хранилищ" not in error.lower()
    feed_error = backend.addCalendarFeed("http://")
    assert feed_error and "адрес" in feed_error.lower()


def test_model_labels_survive_garbage_keys(backend):
    # None/число вместо ключа модели раньше роняли слоты AttributeError-ом на startswith
    assert backend.modelLabel(None) == ""
    assert backend.modelLabel(123) == ""
    assert backend.isCustomModel(None) is False
    assert backend.isCustomModel(123) is False


def test_unknown_icon_is_empty_svg_not_keyerror():
    # незнакомый значок в QML раньше ронял KeyError в провайдере картинок
    from govorilka.qt.icons import svg

    assert svg("нет-такого-значка", "#000000").startswith(b"<svg")
    assert svg(None, "#000000").startswith(b"<svg")
    # прозрачность мусором: обычная (полная), а не ValueError «Unknown format code» и не «nan» в разметке
    valid = next(iter(ICONS))
    assert svg(valid, "#000000", opacity="x").startswith(b"<svg")
    assert b"nan" not in svg(valid, "#000000", opacity=float("nan"))
    assert b"inf" not in svg(valid, "#000000", opacity=float("inf"))


def test_calendar_feed_and_caldav_survive_non_string_input(backend):
    # None/число из QML раньше роняли слот на strip: человеку — понятная подсказка про ссылку/логин
    assert "http" in backend.addCalendarFeed(None)
    assert "http" in backend.addCalendarFeed(123)
    assert "http" in backend.addCaldav(None, "user", "pass")
    assert "логин" in backend.addCaldav("https://dav.example.com", None, "pass")


def test_sector_for_non_numbers_is_no_sector():
    # нечисла вместо смещения/числа секторов — мёртвая зона (-1), а не TypeError из math
    assert sector_for(None, 1.0, 8, 10.0) == -1
    assert sector_for(1.0, "x", 8, 10.0) == -1
    assert sector_for(1.0, 1.0, None, 10.0) == -1
    assert sector_for(1.0, 1.0, 8, None) == -1


def test_settings_to_map_survives_none():
    # None вместо настроек — пустая карта для QML, а не TypeError из asdict
    from govorilka.qt.backend import settings_to_map

    assert settings_to_map(None) == {}


def test_backend_path_helpers_survive_garbage_inputs(tmp_path):
    # путь строкой от QML/настроек — нормальный случай: не падаем на is_dir/read_text/QUrl
    from pathlib import Path

    from govorilka.qt.backend import has_model_files, problem_report, to_path

    folder = tmp_path / "models"
    folder.mkdir()
    (folder / "m.onnx").write_bytes(b"x")
    assert has_model_files(folder) is True
    assert has_model_files(str(folder)) is True
    assert has_model_files(None) is False
    assert has_model_files(123) is False

    log = tmp_path / "app.log"
    log.write_text("первая\nвторая\nтретья\n", encoding="utf-8")
    assert "третья" in problem_report(str(log))
    assert "журнал прочитать не получился" in problem_report(None)
    assert "третья" in problem_report(log, lines="5")
    assert "третья" in problem_report(log, lines=None)

    assert to_path(None) == Path(".")
    assert to_path(123) == Path(".")


def test_reminder_and_access_state_survive_garbage_inputs():
    # дни числом/None и нехешируемый флаг раньше роняли таймер напоминаний и статус доступа
    from datetime import datetime

    from govorilka.qt.backend import access_state, reminder_due

    now = datetime(2026, 12, 21, 10, 0, 30)  # понедельник
    assert reminder_due("10:00", "1234567", now, "") is True
    assert reminder_due("10:00", None, now, "") is False
    assert reminder_due("10:00", 123, now, "") is False
    assert reminder_due("10:00", "1234567", None, "") is False
    assert reminder_due("10:00", "1234567", "2026-12-21", "") is False
    assert reminder_due(None, "1234567", now, "") is False

    assert access_state(True) == "yes"
    assert access_state(None) == "unknown"
    assert access_state([]) == "unknown"
    assert access_state({}) == "unknown"


def test_map_to_settings_without_current_uses_defaults():
    # настроек ещё нет (старт окна): словарь применим поверх умолчаний, а не падаем на getattr(None)
    from govorilka.qt.backend import map_to_settings

    result = map_to_settings(None, {"transcripts_dir": "/tmp/x", "split_speakers": True})
    assert result.transcripts_dir == "/tmp/x"
    assert result.split_speakers is True


def test_build_rows_and_common_prefix_survive_garbage():
    # списки/цвета/имена мусором: пустой результат, а не TypeError всего окна расшифровки
    from govorilka.pipeline import TextEvent
    from govorilka.qt.models import common_prefix

    assert build_rows(None, None, SpeakerColors()) == []
    assert build_rows([object()], [], SpeakerColors()) == []
    assert build_rows([], None, SpeakerColors()) == []
    assert build_rows([], [object()], SpeakerColors()) == []
    assert build_rows([], [], None) == []
    partial = TextEvent("system", "Гость", "partial", "привет", 0, 1)
    assert len(build_rows([], [partial], SpeakerColors(), names=123)) == 1
    assert common_prefix(None, []) == 0
    assert common_prefix([], None) == 0
    assert common_prefix(5, []) == 0


def test_safe_slot_returns_false_for_bool_slots_with_string_annotations():
    # аннотации с future-import — строки: bool-слот при ошибке обязан вернуть False, а не None
    from govorilka.qt.backend import safe_slot

    class _Signal:
        def __init__(self):
            self.sent = []

        def emit(self, *args):
            self.sent.append(args)

    class _Fake:
        toast = _Signal()

    def boom_bool(self) -> bool:
        raise ValueError("Не разобрал дату")

    boom_bool.__annotations__ = {"return": "bool"}  # как выглядит под future-annotations
    assert safe_slot(boom_bool)(_Fake()) is False
    assert _Fake.toast.sent[-1][1] == "error"

    def boom_none(self):
        raise OSError("disk")

    boom_none.__annotations__ = {}
    assert safe_slot(boom_none)(_Fake()) is None


def test_backend_model_slots_survive_garbage_keys(backend):
    # ключи моделей мусором: слоты не падают (safe_slot/проверки), а честно возвращают пусто/False
    assert backend.downloadLlm(None) is None
    assert backend.deleteLlm(None) is None
    assert backend.deleteModel(123) is None
    assert isinstance(backend.modelLabel(None), str)
    label = backend.modelLabel([])
    assert label is None or isinstance(label, str)
    assert backend.isCustomModel([]) is False
    assert backend.isCustomModel(None) is False
    backend.setAssistantKey(None)  # без падения: пустой ключ — обычный случай
    backend.showFeatures(None)


def test_backend_misc_slots_survive_garbage(backend):
    # слоты без контракта на мусор из QML: обёртка safe_slot или ранний выход, а не исключения в окно
    backend.protectWindow(None, True)
    backend.toggleAction(None)
    backend.toggleAction("мусор")
    backend.setAssistantHidden(None)
    backend.setAssistantHidden("да")
    backend.copySummary()
    backend.copyActions()
    backend.copyAssistantAnswer()


def test_save_event_garbage_payload_speaks_russian(backend):
    # данные встречи строкой: русский отказ, а не английский текст dict() человеку в окно
    message = backend.saveEvent("строка")
    assert message != ""
    assert "dictionary" not in message


def test_copy_mime_survives_garbage_source(qapp):
    # источник мусором вместо буфера: копировать нечего, а не AttributeError на formats()
    from govorilka.qt.backend import copy_mime

    assert copy_mime(None) is None
    assert copy_mime(123) is None


def test_selection_text_survives_garbage_rows(qapp):
    # строки/позиции выделения мусором: пустой текст, а не TypeError на сравнении с int
    model = TranscriptModel()
    model.update([Utterance("Я", 0, "привет", 1, "mic")], [], lambda value: value)
    assert model.selection_text("a", 0, 0, 0) == ""
    assert model.selection_text(None, None, None, None) == ""


def test_screen_picker_logic(backend, monkeypatch):
    # M1 шаг 4 (AC-1.1/1.3/1.4): пикер нужен только при включённой записи экрана без запомненного главного;
    # выбор с галочкой запоминает, отмена — явное «без видео», источник действует один раз (на одну запись)
    import govorilka.controller as controller_module
    from govorilka.screen_backends import ScreenTarget

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    b = backend
    assert b.screenPickerNeeded is False  # запись экрана выключена — пикера нет
    b.setOption("record_screen", True)
    assert b.screenPickerNeeded is True
    assert len(b.screens) >= 1  # в offscreen — хотя бы главный экран
    assert b.screens[0]["primary"] is True and "главный" not in str(b.screens[0]["detail"])  # «главный» дописывает QML

    b.chooseScreen(0, True)  # главный + «всегда главный, не спрашивать»
    assert b.controller.settings.record_screen_always_main is True
    assert b.screenPickerNeeded is False
    pending = b.controller._take_screen_source()
    # M1 шаг 5: пикер отдаёт цель выбора, а платформенный источник из неё соберёт сессия
    assert isinstance(pending, ScreenTarget) and pending.kind == "screen" and pending.index == 0 and pending.primary is True
    assert b.controller._take_screen_source() is None  # источник — на одну запись

    b.cancelScreenPicker()  # «только звук»: явно без видео, а не умолчание
    assert b.controller._take_screen_source() is False

    b.chooseScreen(0, False)  # главный без галочки: прежнее запоминание не трогаем
    assert b.controller.settings.record_screen_always_main is True
    b.controller._take_screen_source()

    b.chooseScreen(99, False)  # индекс мусором — откат к главному, без падений
    assert b.controller.settings.record_screen_always_main is True
    assert isinstance(b.controller._take_screen_source(), ScreenTarget)

    # FR-3 (M1 шаг 5): свои окна прячутся из захвата на время записи и возвращаются после
    import govorilka.qt.backend as backend_module
    from govorilka.qt import capture_guard

    protected_calls = []

    class FakeWindow(backend_module.QWindow):
        def winId(self):  # noqa: N802 — повторяет API QWindow
            return 4242

    monkeypatch.setattr(backend_module.QGuiApplication, "platformName", staticmethod(lambda: "windows"))
    monkeypatch.setattr(backend_module.QGuiApplication, "topLevelWindows", staticmethod(lambda: [FakeWindow()]))
    monkeypatch.setattr(capture_guard, "protect", lambda wid, hidden=True: protected_calls.append((wid, hidden)))
    b._own_windows_protected(True)
    assert protected_calls == [(4242, True)] and b._capture_protected == {4242}
    b._own_windows_protected(True)  # повторно не звеним в capture_guard
    assert protected_calls == [(4242, True)]
    b._own_windows_protected(False)
    assert protected_calls == [(4242, True), (4242, False)] and b._capture_protected == set()


def test_disk_low_dialog_stops_video_when_window_hidden(backend):
    # M1 шаг 7 (AC-9.2): окно в трее — диалог показать некому, видео останавливается само
    import threading

    backend._window_hidden = True
    assert backend._listener.on_disk_low(10**6) is False
    backend._window_hidden = False
    results = []
    worker = threading.Thread(target=lambda: results.append(backend._listener.on_disk_low(50 * 1024 * 1024)))
    worker.start()
    import time

    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and not backend._disk_asking:
        time.sleep(0.01)
    assert backend._disk_asking
    assert backend.diskLowFreeMb == 50
    backend.answerDiskLow(True)  # человек освободил место и нажал «Продолжить»
    worker.join(timeout=2)
    assert results == [True]


def test_screen_permission_failure_opens_permission_sheet_with_action(backend):
    # M1 шаг 8 (FR-11/AC-10.4): отказ экрана по разрешению — PermissionSheet со службой ScreenCapture
    # (кнопка «Открыть настройки разрешений» ведёт в панель Screen Recording); прочий отказ — без листа
    asked = []
    backend.permissionRequested.connect(lambda text, service, can_reset: asked.append((service, can_reset)))
    backend._set_status("Запись экрана не началась: Нет доступа к записи экрана "
                        "— разрешите запись экрана в настройках системы")
    assert asked and asked[0][0] == "ScreenCapture"
    asked.clear()
    backend._set_status("Запись экрана не началась: экран не записался")
    backend._set_status("Идёт запись экрана. Предупредите участников.")
    backend._set_status("Готово")
    assert asked == []


def test_access_status_refreshes_itself_when_returning_to_app(backend, monkeypatch):
    # M1 шаг 8 (AC-10.3): вернулся в приложение — refreshAccess сам перечитывает статус, кружки зеленеют
    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    state = {"screen": False}
    monkeypatch.setattr(backend_module.sys, "platform", "darwin")
    monkeypatch.setattr(permissions, "access_status",
                        lambda: {"microphone": True, "input": True, "accessibility": True, **state})
    backend._access_status = None
    rows = {row["id"]: row for row in backend._get_access()}
    assert rows["screen"]["state"] == "no"

    fired = []
    backend.accessChanged.connect(lambda: fired.append(True))
    state["screen"] = True  # человек включил переключатель в Системных настройках
    backend.refreshAccess()
    assert fired  # уведомление на перерисовку без ручного «проверить»
    rows = {row["id"]: row for row in backend._get_access()}
    assert rows["screen"]["state"] == "yes"
    assert "видео" in rows["screen"]["hint"]  # строка экрана объясняет и видео, а не только звук


def test_first_screen_permission_click_asks_system_flow_not_settings(backend, qapp, monkeypatch):
    # M1 шаг 8 (AC-10.2/10.4): первый щелчок по строке экрана — системный запрос CGRequestScreenCaptureAccess,
    # панель настроек сразу не открывается; отказано раньше — наоборот, deep-link без запроса
    from conftest import pump

    from govorilka import permissions
    from govorilka.qt import backend as backend_module

    asked, opened = [], []
    monkeypatch.setattr(backend_module.sys, "platform", "darwin")
    monkeypatch.setattr(permissions, "request", asked.append)
    monkeypatch.setattr(backend_module.QDesktopServices, "openUrl", staticmethod(lambda url: opened.append(url.toString())))
    monkeypatch.setattr(permissions, "access_status", lambda: {"screen": None, "input": None, "microphone": None})
    backend.requestAccess("screen")
    assert pump(qapp, lambda: asked)
    assert asked == ["screen"] and opened == []


def test_model_rows_carry_start_seconds_for_video_sync():
    # M2 шаг 1: строка ленты знает секунду начала — по ней клик ведёт видео и превью ищут кадр
    from PySide6.QtCore import Qt

    from govorilka.qt.models import SpeakerColors, TranscriptModel, build_rows
    from govorilka.transcript import SOURCE_MARK

    u = Utterance("Я", 5.0, "привет", 7.0, "mic")
    mark = Utterance("", 3.0, "метка", 3.0, SOURCE_MARK)
    rows = build_rows([mark, u], [], SpeakerColors())
    assert rows[0].start == 3.0 and rows[1].start == 5.0
    model = TranscriptModel()
    model.update([u], [])
    assert model.data(model.index(0, 0), Qt.ItemDataRole.UserRole + 11) == 5.0  # роль start


def test_video_moment_math_and_garbage():
    # M2 шаг 1 (AC-14.1): момент видео реплики — T + offset_s; мусор не роняет и не уводит в минус
    from govorilka.qt.backend import video_moment, video_row_at

    assert video_moment(65.0, 2.5) == 67.5
    assert video_moment(0, 0) == 0.0
    assert video_moment(-5.0, 2.0) == 0.0
    assert video_moment("мусор", None) == 0.0
    assert video_moment(float("nan"), float("inf")) == 0.0

    starts = [0.0, 5.0, 12.0, 20.0]
    assert video_row_at(starts, 7.0, 2.0) == 1  # видео 7 с — реплика с 5 с транскрипта
    assert video_row_at(starts, 14.0, 2.0) == 2
    assert video_row_at(starts, 1.0, 2.0) == -1  # раньше первой реплики
    assert video_row_at([0.0, None, 5.0], 7.0, 2.0) == 2
    assert video_row_at(None, "мусор", None) == -1
    assert video_row_at(starts, float("inf"), 0) == -1


def test_backend_resolves_video_sidecar_and_seeks(backend, tmp_path):
    # M2 шаг 1 (AC-14.1/14.2): sidecar текущего транскрипта даёт видео и offset; seek и текущая строка считаются
    from govorilka.screenrec import RecordingInfo, write_sidecar

    md = tmp_path / "2026-12-19_10-00.md"
    md.write_text("# созвон\n", encoding="utf-8")
    mp4 = tmp_path / "2026-12-19_10-00.mp4"
    mp4.write_bytes(b"video")
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=10,
                                    frames_dropped=0, started_at=0.0, offset_s=1.5))
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    assert backend.videoAvailable is True
    assert backend.videoSource.endswith("2026-12-19_10-00.mp4")

    backend._model.update([Utterance("Я", 0.0, "начало", 2.0, "mic"),
                           Utterance("Собеседник", 10.0, "вопрос", 12.0, "system")], [])
    seeks = []
    backend.videoSeekRequested.connect(seeks.append)
    backend.seekToRow(1)  # клик по второй реплике: видео на 10 + 1.5 = 11.5 с
    assert seeks == [11500]
    backend.setVideoPosition(11500)
    assert backend.currentVideoRow == 1
    backend.setVideoPosition(1400)  # 1.4 с видео — до offset, реплики ещё нет
    assert backend.currentVideoRow == -1
    backend.seekToRow(99)  # строка за пределами ленты — тихий отказ
    backend.seekToRow("мусор")
    assert seeks == [11500]


def test_backend_without_usable_video_seek_is_noop(backend, tmp_path):
    # M2 шаг 1 (AC-14.3): нет sidecar / sidecar мусор / mp4 утерян — видео недоступно, seek молчит
    md = tmp_path / "2026-12-19_10-00.md"
    md.write_text("# без видео\n", encoding="utf-8")
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    assert backend.videoAvailable is False and backend.videoSource == ""

    (tmp_path / "2026-12-19_10-00.video.json").write_text("мусор", encoding="utf-8")
    backend._refresh_video()
    assert backend.videoAvailable is False

    from govorilka.screenrec import RecordingInfo, write_sidecar

    missing = tmp_path / "2026-12-19_10-00.mp4"  # sidecar есть, самого видео уже нет
    write_sidecar(md, RecordingInfo(path=missing, width=64, height=48, fps=5, frames_written=10,
                                    frames_dropped=0, started_at=0.0, offset_s=1.5))
    backend._refresh_video()
    assert backend.videoAvailable is False

    seeks = []
    backend.videoSeekRequested.connect(seeks.append)
    backend._model.update([Utterance("Я", 0.0, "начало", 2.0, "mic")], [])
    backend.seekToRow(0)
    backend.setVideoPosition(5000)
    assert seeks == [] and backend.currentVideoRow == -1


def _settle_video_engine(engine, qapp):
    """Гигиена teardown видео-тестов: MediaPlayer не должен умирать посреди загрузки.

    Бэкенд QtMultimedia на Windows/macOS изредка сегфолтит при разрушении плеера во время load
    (известная хрупкость — см. ретраи UI-прогона в CI). Останавливаем плеер, сбрасываем источник
    и ждём, пока бэкенд дойдёт до StoppedState: тогда движок (умрёт от GC при выходе из теста)
    разрушается в простое. deleteLater тут вреден: удаление срабатывает в ближайшем pump —
    раньше, чем бэкенд успокоится, и это ровно тот access violation, что виден в дампах CI.
    """
    from PySide6.QtCore import QUrl
    from PySide6.QtMultimedia import QMediaPlayer

    root = engine.rootObjects()[0] if engine.rootObjects() else None
    player = root.findChild(QMediaPlayer, "videoPlayer") if root else None
    if player is not None:
        player.stop()
        player.setSource(QUrl())
        pump(qapp, lambda: player.mediaStatus() == QMediaPlayer.StoppedState, timeout=1.0)


def _video_beside_transcript(tmp_path, offset_s=1.5):
    from govorilka.screenrec import RecordingInfo, write_sidecar

    md, mp4 = _recorded_video(tmp_path)  # настоящее видео: загрузчик плеера не должен спотыкаться о мусор
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=10,
                                    frames_dropped=0, started_at=0.0, offset_s=offset_s))
    return md


@pytest.mark.skipif(
    sys.platform in ("win32", "darwin") and os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="QtMultimedia в offscreen на CI-раннерах роняет процесс при загрузке видео в QML-плеер: "
    "WMF/access violation на Windows, AVFoundation/segfault на macOS (см. дампы CI) "
    "— тесты живут на linux и на Windows/macOS с настоящим дисплеем",
)
def test_video_panel_hidden_without_video_and_shown_with_it(backend, qapp, tmp_path):
    # M2 шаг 2 (AC-14.3/14.1): без sidecar панели просмотра нет; с видео — панель и источник плеера
    from govorilka.qt.app import create_engine

    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]
    panel = root.findChild(QObject, "videoPanel")
    player = root.findChild(QObject, "videoPlayer")
    assert panel is not None and player is not None
    assert panel.property("visible") is False

    md = _video_beside_transcript(tmp_path)
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    assert pump(qapp, lambda: panel.property("visible"))
    assert player.property("source").fileName() == "2026-12-19_10-00.mp4"
    _settle_video_engine(engine, qapp)


@pytest.mark.skipif(
    sys.platform in ("win32", "darwin") and os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="QtMultimedia в offscreen на CI-раннерах роняет процесс при загрузке видео в QML-плеер: "
    "WMF/access violation на Windows, AVFoundation/segfault на macOS (см. дампы CI) "
    "— тесты живут на linux и на Windows/macOS с настоящим дисплеем",
)
def test_video_current_row_highlight_follows_position(backend, qapp, tmp_path):
    # M2 шаг 2 (AC-14.2): позиция видео подсвечивает текущую реплику в ленте
    from govorilka.qt.app import create_engine

    md = _video_beside_transcript(tmp_path)
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    backend._model.update([Utterance("Я", 0.0, "начало", 2.0, "mic"),
                           Utterance("Собеседник", 10.0, "вопрос", 12.0, "system")], [])
    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]
    backend.setVideoPosition(11500)  # 11.5 с видео − offset 1.5 = реплика с 10 с
    assert pump(qapp, lambda: any(i.property("videoCurrent") for i in bodies_all(root)
                                  if i.objectName() == "speechRow"))
    backend.setVideoPosition(1400)  # раньше offset — подсветки нет нигде
    assert pump(qapp, lambda: not any(i.property("videoCurrent") for i in bodies_all(root)
                                      if i.objectName() == "speechRow"))
    _settle_video_engine(engine, qapp)


def _recorded_video(tmp_path):
    """Настоящий короткий mp4 из трёх кадров разной яркости (0 / 150 / 210 по серой шкале)."""
    import time as time_module

    from govorilka.screenrec import Frame, ScreenRecorder

    class Source:
        def start(self, on_frame):
            self._on_frame = on_frame

        def stop(self):
            pass

        def push(self, frame):
            self._on_frame(frame)

    md = tmp_path / "2026-12-19_10-00.md"
    md.write_text("# созвон\n", encoding="utf-8")
    mp4 = tmp_path / "2026-12-19_10-00.mp4"
    source = Source()
    recorder = ScreenRecorder(source, mp4, session_t0=1000.0, fps=5)
    recorder.start()
    for i, value in enumerate((90, 150, 210)):
        t = 1000.0 + i * 0.25
        source.push(Frame(rgb=bytes([value]) * (64 * 48 * 3), width=64, height=48, taken_at=t))
    recorder.stop()
    assert mp4.exists()
    _ = time_module
    return md, mp4


@pytest.mark.skipif(
    sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="нативный видеостек PyAV в процессе Qt-тестов на macOS CI-раннерах детерминированно роняет процесс "
    "в ближайшем pump после этих тестов (см. дампы CI) — тесты живут на linux и на macOS с настоящим дисплеем",
)
def test_thumb_provider_extracts_frame_at_moment(backend, tmp_path):
    # M2 шаг 3 (FR-15/AC-15.1): кадр на момент реплики из настоящего видео; мусор — пустой кадр
    from PySide6.QtCore import QSize

    from govorilka.screenrec import RecordingInfo, write_sidecar

    md, mp4 = _recorded_video(tmp_path)
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=3,
                                    frames_dropped=0, started_at=0.0, offset_s=0.25))
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    assert backend.videoOffset == 0.25

    provider = backend.thumb_provider
    dark = provider.requestImage("0.0", QSize(), QSize())
    assert not dark.isNull() and dark.width() == 64
    assert 60 <= dark.pixelColor(2, 2).red() <= 120  # первый кадр (90) с учётом YUV-преобразования
    bright = provider.requestImage("0.25", QSize(), QSize())  # момент реплики 0 + offset 0.25 → поздний кадр
    assert not bright.isNull()
    assert bright.pixelColor(2, 2).red() >= 170
    assert provider.requestImage("мусор", QSize(), QSize()).isNull()
    assert provider.requestImage("-5", QSize(), QSize()).isNull()


@pytest.mark.skipif(
    sys.platform == "darwin" and os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="нативный видеостек PyAV в процессе Qt-тестов на macOS CI-раннерах детерминированно роняет процесс "
    "в ближайшем pump после этих тестов (см. дампы CI) — тесты живут на linux и на macOS с настоящим дисплеем",
)
def test_thumb_provider_caches_and_needs_video(backend, tmp_path):
    # M2 шаг 3 (AC-15.2): повторный запрос того же момента — из кэша; без видео кадров нет
    from PySide6.QtCore import QSize

    from govorilka.screenrec import RecordingInfo, write_sidecar

    md, mp4 = _recorded_video(tmp_path)
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=3,
                                    frames_dropped=0, started_at=0.0, offset_s=0.0))
    provider = backend.thumb_provider
    assert provider.requestImage("0.2", QSize(), QSize()).isNull()  # видео ещё не выбрано бэкендом

    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    first = provider.requestImage("0.2", QSize(), QSize())
    second = provider.requestImage("0.24", QSize(), QSize())  # та же полусекундная корзина
    assert not first.isNull() and not second.isNull()
    assert len(provider._cache) == 1


@pytest.mark.skipif(
    sys.platform in ("win32", "darwin") and os.environ.get("QT_QPA_PLATFORM", "").startswith("offscreen"),
    reason="QtMultimedia в offscreen на CI-раннерах роняет процесс при загрузке видео в QML-плеер: "
    "WMF/access violation на Windows, AVFoundation/segfault на macOS (см. дампы CI) "
    "— тесты живут на linux и на Windows/macOS с настоящим дисплеем",
)
def test_thumb_image_loads_in_feed_with_video(backend, qapp, tmp_path):
    # M2 шаг 3 (AC-15.1/15.2): у реплики с видео в ленте появляется превью кадра её момента
    from govorilka.qt.app import create_engine
    from govorilka.screenrec import RecordingInfo, write_sidecar

    md, mp4 = _recorded_video(tmp_path)
    write_sidecar(md, RecordingInfo(path=mp4, width=64, height=48, fps=5, frames_written=3,
                                    frames_dropped=0, started_at=0.0, offset_s=0.25))
    backend._on_transcript(Transcript(datetime(2026, 12, 19, 10, 0), "тест"), md)
    backend._model.update([Utterance("Я", 0.0, "начало", 2.0, "mic")], [])
    engine = create_engine(backend, strict=True)
    root = engine.rootObjects()[0]

    def thumb_ready():  # готовность кадра строка показывает свойством thumbReady (status Image в Python не читается)
        return any(i.property("thumbReady") for i in bodies_all(root) if i.objectName() == "speechRow")

    assert pump(qapp, thumb_ready, timeout=5.0)
    _settle_video_engine(engine, qapp)


def test_backend_recognition_latency_relay(backend, qapp):
    # волна 0 шаг 3: задержка «сказал → текст» доходит от контроллера (любой поток) до свойства окна
    assert backend.recognitionLatency == -1.0  # пока неизвестно — подпись в UI скрыта
    backend.controller.listener.on_recognition_latency(1.25)
    assert pump(qapp, lambda: backend.recognitionLatency == 1.25)


def test_rows_carry_translation_language():
    # LT-2 шаг 3: строка ленты знает язык перевода (подпись RU:/EN:); у LT-1 реплик пусто — подпись EN
    rus = Utterance("Аня", 1, "the budget", 2, "system", translation="бюджет принят", translation_lang="ru")
    eng = Utterance("Я", 3, "бюджет принят", 4, "mic", translation="The budget was approved")
    rows = build_rows([rus, eng], [], SpeakerColors())
    by_text = {r.text: r for r in rows}
    assert by_text["the budget"].translation_lang == "ru"
    assert by_text["бюджет принят"].translation_lang == ""


def test_backend_settings_carry_translation_engine_and_direction(backend, qapp):
    # LT-2 шаг 2/3: движок и направление перевода едут generic-механизмами настроек; мусор CHOICES отсекают
    assert backend.settings["translate_engine"] == "local"
    assert backend.settings["translate_direction"] == "ru-en"
    assert backend.settings["translate_cloud_warned"] is False
    backend.setOption("translate_engine", "cloud")
    backend.setOption("translate_direction", "en-ru")
    assert backend.settings["translate_engine"] == "cloud"
    assert backend.settings["translate_direction"] == "en-ru"
    backend.setOption("translate_engine", "mars")
    assert backend.settings["translate_engine"] == "cloud"  # мусор прежнее значение не стирает


def test_summary_speech_starts_stops_and_reports_errors(backend, qapp, monkeypatch):
    # волна 3 (Q6): озвучка итогов — слушать/стоп; текст без разметки, стоп ставит отмену синтезу
    import threading

    from govorilka.qt import backend as backend_module

    spoken, release = [], threading.Event()

    def fake_speak(text, key="dmitri", on_status=None, cancelled=lambda: False):
        spoken.append((text, key, cancelled))
        release.wait(5)

    monkeypatch.setattr(backend_module.tts, "speak", fake_speak)
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.toggleSummarySpeech()  # итогов нет — честный notice, речи нет
    assert toasts == [("Озвучивать пока нечего: сначала составьте итоги", "notice")] and not backend.summarySpeaking
    transcript = Transcript(datetime.now())
    transcript.summary = "### Кратко\nОбсудили **релиз**."
    backend._transcript = transcript
    backend.toggleSummarySpeech()
    assert pump(qapp, lambda: backend.summarySpeaking)
    assert spoken[0][0] == "Кратко Обсудили релиз."  # разметка снята
    backend.toggleSummarySpeech()  # стоп: отмена выставлена
    assert spoken[0][2]()
    release.set()
    assert pump(qapp, lambda: not backend.summarySpeaking)
    assert [item for item in toasts if item[1] == "error"] == []

    def boom(*args, **kwargs):
        raise backend_module.tts.TtsError("голос не загрузился")

    monkeypatch.setattr(backend_module.tts, "speak", boom)
    backend.toggleSummarySpeech()
    assert pump(qapp, lambda: any(kind == "error" for _text, kind in toasts))
    assert not backend.summarySpeaking


def test_save_as_pdf_and_obsidian_filters_route_to_the_right_writers(backend, qapp, tmp_path, monkeypatch):
    # волна 3 (Q6): фильтр PDF → Qt-рендер из markdown контроллера; Obsidian → save_as(obsidian=True)
    from govorilka.qt import pdf_export as pdf_module

    seen = []
    # monkeypatch, а не прямое присваивание: модуль pdf_export общий для всех тестов процесса —
    # прямой заменой следующее «настоящий PDF» тест остался бы с фейком вместо писателя
    monkeypatch.setattr(pdf_module, "write_pdf", lambda path, text: seen.append(("pdf", path, text)))
    backend.controller.save_as = lambda path, obsidian=False: seen.append(("save", path, obsidian)) or "Сохранено"  # type: ignore[method-assign]
    backend.controller.markdown_for_export = lambda: "### Кратко\nТекст итогов"  # type: ignore[method-assign]
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    backend.saveAs(str(tmp_path / "разговор"), "PDF (*.pdf)")
    backend.saveAs(str(tmp_path / "разговор"), "Markdown для Obsidian и Notion (*.md)")
    assert seen[0][0] == "pdf" and seen[0][1].suffix == ".pdf" and "Кратко" in seen[0][2]
    assert seen[1] == ("save", tmp_path / "разговор.md", True)
    assert all(kind == "success" for _text, kind in toasts)


def test_pdf_render_writes_a_real_pdf_file_in_a_child_process(tmp_path):
    # волна 3 (Q6): настоящий PDF (QPdfWriter + QTextDocument.print_) рендерим в дочернем процессе:
    # в offscreen на Windows печать изредка роняет процесс при завершении — ребёнок падает как
    # обычный FAILED здесь, а не сегфолтит весь Qt-сьют (проводку saveAs покрывает тест выше с фейком)
    import os
    import subprocess
    import sys

    target = tmp_path / "планёрка.pdf"
    script = (
        "import sys\n"
        "from pathlib import Path\n"
        "from PySide6.QtGui import QGuiApplication\n"
        "app = QGuiApplication(sys.argv)\n"
        "from govorilka.qt.pdf_export import write_pdf\n"
        "write_pdf(Path(sys.argv[1]), '# Планёрка\\n\\n**[00:01] Я:** Начинаем.')\n"
    )
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen"}
    proc = subprocess.run([sys.executable, "-c", script, str(target)], capture_output=True, text=True, timeout=60, env=env)
    assert proc.returncode == 0, proc.stderr
    data = target.read_bytes()
    assert data.startswith(b"%PDF") and len(data) > 500
    assert not (tmp_path / "планёрка.pdf.part").exists()


def test_save_as_pdf_without_text_reports_error_and_writes_nothing(backend, qapp, tmp_path):
    # волна 3 (Q6): пустой разговор — ошибка тостом, файла нет
    backend.controller.transcript = None
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))
    target = tmp_path / "пусто.pdf"
    backend.saveAs(str(target), "PDF (*.pdf)")
    assert any("Пока нечего сохранять" in text and kind == "error" for text, kind in toasts)
    assert not target.exists()


def test_save_as_zip_filter_forces_zip_suffix(backend, tmp_path, monkeypatch):
    # волна 3 (Q5): фильтр «Пакет созвона» ведёт в .zip, собирает контроллер по расширению
    seen = []
    monkeypatch.setattr(backend.controller, "save_as", lambda path: seen.append(path) or "Сохранено")
    backend.saveAs(str(tmp_path / "пакет"), "Пакет созвона (*.zip)")
    assert seen == [tmp_path / "пакет.zip"]


def test_edit_speech_teaches_glossary_after_second_fix(backend, tmp_path, monkeypatch):
    # волна 3 (Q6): ручная правка реплики кормит тот же счётчик, что и fixWord; вторая такая же — в словарь
    from govorilka import glossary
    from govorilka.transcript import Transcript, Utterance

    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")
    monkeypatch.setattr("govorilka.transcript.textclean.tidy", lambda text, names=(): text)  # add() сам правит текст
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "кубернетис упал", 2, "mic", "Я"))
    transcript.add(Utterance("Я", 3, "кубернетис снова", 5, "mic", "Я"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    assert backend.editSpeech(0, "Kubernetes упал")
    assert glossary.personal_pairs() == []  # впервые — только счётчик правок
    assert backend.editSpeech(1, "Kubernetes снова")
    assert glossary.personal_pairs() == [("кубернетис", "Kubernetes")]


def test_word_info_suggests_own_previous_fix_first(backend, tmp_path, monkeypatch):
    # волна 3 (Q6): своя прошлая правка предлагается в подсказке раньше словарной
    from govorilka import glossary
    from govorilka.transcript import Transcript, Utterance

    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")
    monkeypatch.setattr("govorilka.transcript.textclean.tidy", lambda text, names=(): text)
    glossary.remember_fix("кубернетис", "Kubernetes")  # один раз: ещё не словарь, но уже подсказка
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "кубернетис упал", 2, "mic", "Я"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    info = backend.wordInfo(0, 1)  # клик по «кубернетис»
    assert info["suggestions"] and info["suggestions"][0] == "Kubernetes"


def test_feed_rows_carry_tags_and_entities(backend):
    # волна 3 (Q4): строка ленты знает смысловые теги реплики и её сущности для подсветки
    backend.setFeedFilter("")
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "Решили запускать в пятницу за 1,5 млн рублей", 2, "mic", "Я"))
    transcript.add(Utterance("Аня", 3, "просто болтаем про отпуск", 5, "system", "Аня"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    rows = backend._model.rows
    assert rows[0].tags == ("decision", "deadline", "money")
    assert "money" in {item["kind"] for item in rows[0].entities}
    assert rows[1].tags == ()


def test_feed_filter_shows_only_matching_replies(backend):
    # волна 3 (Q4): фильтр ленты оставляет только реплики нужного сорта; «Всё» возвращает как было
    transcript = Transcript(datetime(2026, 1, 1), "Тема")
    transcript.add(Utterance("Я", 0, "Обсудили отпуск и выходные", 2, "mic", "Я"))
    transcript.add(Utterance("Я", 3, "Решили отпуск продлить", 5, "mic", "Я"))
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    backend._refresh()
    assert [row.text for row in backend._model.rows] == ["Обсудили отпуск и выходные", "Решили отпуск продлить"]
    backend.setFeedFilter("decision")
    backend._refresh()
    assert backend.feedFilter == "decision"
    assert [row.text for row in backend._model.rows] == ["Решили отпуск продлить"]
    backend.setFeedFilter("мусор")  # мусор — «Всё», а не пустая лента
    assert backend.feedFilter == ""
    assert len(backend._model.rows) == 2
    assert backend.metaObject().indexOfMethod("setFeedFilter(QString)") >= 0
    assert backend.metaObject().indexOfMethod("runSearch(QString,QString,int,QString)") >= 0


def test_ask_memory_answers_with_sources(backend, qapp, tmp_path):
    # волна 4 (Q4): вопрос памяти — ответ и источники приходят в memoryAnswer
    from govorilka.memory import MemoryAnswer
    from govorilka.search import Match

    call = tmp_path / "2026-03-10_10-00.md"
    call.write_text("# Созвон\nДата: 10.03.2026 10:00\n**[1:00] Борис:** бюджет утвердили\n", encoding="utf-8")

    def fake_ask(question, on_status, cancelled=lambda: False):
        assert question == "что решили про бюджет?"
        return MemoryAnswer("Бюджет утвердили [10.03.2026 10:00 · 1:00].",
                            (Match(call, "Созвон", "10.03.2026 10:00", "1:00", "Борис", "бюджет утвердили", 3),))

    backend.controller.memory_ask = fake_ask  # type: ignore[method-assign]
    backend.askMemory("что решили про бюджет?")
    assert pump(qapp, lambda: not backend.memoryAsking)
    assert backend.memoryAnswer["answer"].startswith("Бюджет утвердили")
    assert backend.memoryAnswer["sources"][0]["speaker"] == "Борис"
    assert backend.metaObject().indexOfMethod("askMemory(QString)") >= 0


def test_ask_memory_superseded_question_is_cancelled(backend, qapp):
    # второй вопрос отменяет первый по поколению: устаревший запрос не должен
    # дорабатывать до конца и занимать локальную модель вхолостую
    from govorilka.memory import MemoryAnswer

    cancelled_seen = []
    release = threading.Event()

    def fake_ask(question, on_status, cancelled=lambda: False):
        cancelled_seen.append(cancelled)
        release.wait(timeout=5.0)
        return MemoryAnswer("ответ", ())

    backend.controller.memory_ask = fake_ask  # type: ignore[method-assign]
    backend.askMemory("первый вопрос")
    assert pump(qapp, lambda: bool(cancelled_seen))
    backend.askMemory("второй вопрос")
    assert cancelled_seen[0]() is True
    release.set()
    assert pump(qapp, lambda: not backend.memoryAsking)


def test_vox_command_flow(backend, qapp, tmp_path):
    # волна 2 (Q5): кнопка «Вокс» слушает, распознанная фраза уходит команде, ответ — в voxAnswer
    calls = []

    def fake_start():
        calls.append("start")

    def fake_stop(cancelled=False):
        calls.append("stop")

    def fake_vox(text, on_status, cancelled=lambda: False):
        calls.append(("vox", text))
        return "Записываю."

    backend.controller.start_dictation = fake_start  # type: ignore[method-assign]
    backend.controller.stop_dictation = fake_stop  # type: ignore[method-assign]
    backend.controller.vox_command = fake_vox  # type: ignore[method-assign]

    backend.toggleVox()
    assert calls == ["start"]
    assert backend.voxState == "listening"

    backend._on_dictation_text("вокс, начни запись")
    assert pump(qapp, lambda: backend.voxState == "")
    assert ("vox", "вокс, начни запись") in calls
    assert backend.voxAnswer == "Записываю."
    assert backend.metaObject().indexOfMethod("toggleVox()") >= 0


def test_wake_word_raises_vox_card_and_runs_the_command(backend, qapp, tmp_path):
    # wake-word «Вокс»: слово в простое поднимает карточку Vox, фраза после него — та же команда
    calls = []

    def fake_vox(text, on_status, cancelled=lambda: False):
        calls.append(text)
        return "Останавливаю запись."

    backend.controller.vox_command = fake_vox  # type: ignore[method-assign]

    backend._on_wake_word()
    assert backend.voxState == "listening"
    assert backend.voxAnswer == "Слушаю команду…"

    backend._on_wake_command("вокс, останови запись")
    assert pump(qapp, lambda: backend.voxState == "")
    assert calls == ["вокс, останови запись"]
    assert backend.voxAnswer == "Останавливаю запись."

    # срок команды истёк / скан остановлен: карточка гаснет, поздняя команда не запускается
    backend._on_wake_word()
    assert backend.voxState == "listening"
    backend._on_wake_expired()
    assert backend.voxState == ""
    assert backend.voxAnswer == ""
    backend._on_wake_command("вокс, останови запись")
    assert calls == ["вокс, останови запись"]


def test_wake_word_ignored_while_recording_is_starting(backend):
    # аудит D-01: запись ещё стартует (сессии пока нет, состояние STARTING) — слово,
    # долетевшее на грани перехода, не должно поднимать карточку «Слушаю команду…»
    from govorilka.controller import AppState

    backend.controller.state = AppState.STARTING
    backend._on_wake_word()
    assert backend.voxState == ""
    assert backend.voxAnswer == ""


def test_wake_command_arriving_during_dictation_is_dropped(backend, qapp):
    # аудит D-01: wake-слово услышано, но человек успел начать диктовку — команду
    # не выполняем (речь заберёт диктовка), карточку гасим
    calls = []
    backend.controller.vox_command = lambda text, on_status, cancelled=lambda: False: calls.append(text) or "ok"  # type: ignore[method-assign]
    backend._on_wake_word()
    assert backend.voxState == "listening"
    backend._on_dictation("listening")
    backend._on_wake_command("вокс, останови запись")
    pump(qapp, lambda: bool(calls), timeout=1.0)  # на старом коде команда уходила в поток — дождаться, чтобы честно покраснеть
    assert calls == []
    assert backend.voxState == ""


def test_wake_expiry_during_dictation_lets_the_text_paste(backend, qapp):
    # аудит D-01: контроллер остановил wake-скан из-за старта диктовки — слушание обязано
    # погаснуть и во время диктовки, иначе её текст уйдёт команде Vox вместо вставки в поле
    from PySide6.QtGui import QGuiApplication

    calls = []
    backend.controller.vox_command = lambda text, on_status, cancelled=lambda: False: calls.append(text) or "ok"  # type: ignore[method-assign]
    backend._on_wake_word()
    backend._on_dictation("listening")
    backend._on_wake_expired()
    assert backend._vox_listening is False
    backend._on_dictation_text("привет из диктовки")
    pump(qapp, lambda: bool(calls), timeout=1.0)
    assert calls == []
    assert QGuiApplication.clipboard().text() == "привет из диктовки"


def test_wake_expired_does_not_cancel_button_vox_capture(backend, qapp):
    # обратная сторона D-01: кнопка «Вокс» слушает через диктовку; сигнал остановки wake-скана
    # (его глушит старт этой же диктовки) не должен гасить кнопочное слушание
    calls = []

    def fake_vox(text, on_status, cancelled=lambda: False):
        calls.append(text)
        return "Записываю."

    backend.controller.start_dictation = lambda: None  # type: ignore[method-assign]
    backend.controller.stop_dictation = lambda cancelled=False: None  # type: ignore[method-assign]
    backend.controller.vox_command = fake_vox  # type: ignore[method-assign]

    backend.toggleVox()
    assert backend.voxState == "listening"
    backend._on_dictation("listening")
    backend._on_wake_expired()
    assert backend._vox_listening is True
    backend._on_dictation_text("вокс, начни запись")
    assert pump(qapp, lambda: backend.voxState == "")
    assert calls == ["вокс, начни запись"]


def test_vox_button_during_wake_listening_does_not_leak_expectation(backend, qapp):
    # wake-слово уже подняло слушание, человек жмёт кнопку «Вокс» поверх: ожидание текста
    # из диктовки (_vox_expect) обязано сгореть вместе с wake-командой, иначе следующая
    # обычная диктовка уйдёт команде Vox вместо вставки (аудит D-01, обратная сторона)
    from PySide6.QtGui import QGuiApplication

    calls = []

    def fake_vox(text, on_status, cancelled=lambda: False):
        calls.append(text)
        return "Останавливаю."

    backend.controller.stop_dictation = lambda cancelled=False: None  # type: ignore[method-assign]
    backend.controller.vox_command = fake_vox  # type: ignore[method-assign]

    backend._on_wake_word()
    backend.toggleVox()  # нажата поверх wake-слушания: ставит _vox_expect и зовёт stop_dictation
    backend._on_wake_command("вокс, останови запись")
    assert pump(qapp, lambda: backend.voxState == "")
    assert calls == ["вокс, останови запись"]
    assert backend._vox_expect is False

    backend._on_dictation_text("обычная диктовка")
    assert QGuiApplication.clipboard().text() == "обычная диктовка"


def test_brief_answers_for_a_meeting(backend, qapp, tmp_path):
    # волна 2 (Q4): «Бриф» по встрече — текст и источники приходят в briefText/briefSources
    from govorilka.brief import BriefAnswer
    from govorilka.search import Match

    call = tmp_path / "2026-03-10_10-00.md"
    call.write_text("# Созвон\nДата: 10.03.2026 10:00\n**[0:05] Анна:** бюджет согласовали\n", encoding="utf-8")
    assert backend.saveEvent({"title": "Созвон с Анной", "date": "21.12.2026",
                              "startTime": "15:00", "endTime": "16:00"}) == ""
    uid = backend.calendarEvents[0]["uid"]

    def fake_brief(title, notes, when, on_status, cancelled=lambda: False):
        assert title == "Созвон с Анной"
        return BriefAnswer("Договорённость: бюджет согласован [10.03.2026 · 0:05].",
                           (Match(call, "Созвон", "10.03.2026 10:00", "0:05", "Анна", "бюджет согласовали", 3),))

    backend.controller.call_brief = fake_brief  # type: ignore[method-assign]
    backend.makeBrief(uid)
    assert pump(qapp, lambda: not backend.briefBusy)
    assert backend.briefText.startswith("Договорённость")
    assert backend.briefSources[0]["speaker"] == "Анна"
    assert backend.metaObject().indexOfMethod("makeBrief(QString)") >= 0


def test_copy_mime_preserves_binary_formats(qapp):
    # аудит B-05: в буфере до диктовки может лежать картинка — её формат обязан пережить сохранение
    from PySide6.QtCore import QMimeData

    from govorilka.qt.backend import copy_mime

    src = QMimeData()
    src.setData("image/png", b"\x89PNG\r\n\x1a\nfake")
    copied = copy_mime(src)
    assert copied is not None
    assert copied.data("image/png") == b"\x89PNG\r\n\x1a\nfake"


def test_dictation_clipboard_restore_waits_for_slow_targets(backend, qapp, monkeypatch):
    # аудит B-05: тяжёлое целевое окно может прочитать буфер позже 600 мс — раннее восстановление
    # тогда подменяет диктовку старым содержимым; окно восстановления должно быть щедрым
    import time

    from govorilka.qt import autopaste
    from govorilka.qt.backend import RESTORE_CLIPBOARD_MS, copy_mime

    assert RESTORE_CLIPBOARD_MS >= 1500
    clipboard = qapp.clipboard()
    clipboard.setText("старый текст")
    saved = copy_mime(clipboard.mimeData())
    monkeypatch.setattr(autopaste, "paste_at_cursor", lambda: None)
    clipboard.setText("продиктованный")
    started = time.monotonic()
    backend._paste_dictation("продиктованный", saved)
    assert clipboard.text() == "продиктованный"
    assert pump(qapp, lambda: clipboard.text() == "старый текст", timeout=5.0)
    assert time.monotonic() - started >= 1.5
    clipboard.setText("")  # буфер не должен держать QMimeData до teardown процесса


def test_add_action_to_calendar_creates_one_event_on_due_date(backend):
    # волна 2: задача из итогов → встреча в своём календаре; повторное нажатие не плодит дублей
    from datetime import date, timedelta

    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 1, 1), "Планёрка")
    transcript.summary = ("### Задачи\n"
                          "- Иван — подготовить стенды — до пятницы\n"
                          "- Я — выслать счёт — скоро\n")
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))

    backend.addActionToCalendar(0)
    backend.addActionToCalendar(0)  # второй клик — та же встреча, не дубль
    events = [e for e in backend._calendar.events() if e.uid.startswith("govorilka-task-")]
    assert len(events) == 1
    event = events[0]
    assert "подготовить стенды" in event.title and "Иван" in event.title
    assert event.source == "local" and event.calendar == "local"
    today = date.today()
    friday = today + timedelta(days=(4 - today.weekday()) % 7)
    assert datetime.fromisoformat(event.start).date() == friday

    backend.addActionToCalendar(1)  # «скоро» не разбирается: отказ плашкой, события нет
    still = [e for e in backend._calendar.events() if e.uid.startswith("govorilka-task-")]
    assert len(still) == 1
    assert any(kind == "error" for _, kind in toasts)


def _connected_caldav(backend, monkeypatch, put_event):
    # подключённый CalDAV с одной коллекцией + синхронная отправка (поток выполняем сразу, как в тестах синх-плана)
    from govorilka import caldav
    from govorilka.qt import backend as backend_module

    monkeypatch.setattr(caldav, "put_event", put_event)
    monkeypatch.setattr(backend_module.secrets_store, "get_secret", lambda key: "pass")

    class SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target is not None:
                self._target()

    monkeypatch.setattr(backend_module.threading, "Thread", SyncThread)
    backend._caldav = [{"url": "https://dav.example", "user": "user",
                        "collections": [{"url": "https://dav.example/cal/", "name": "Главная"}]}]


def _action_transcript():
    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 1, 1), "Планёрка")
    transcript.summary = "### Задачи\n- Я — выслать счёт — завтра\n"
    return transcript


def test_action_goes_to_connected_caldav_when_present(backend, monkeypatch):
    # подключён CalDAV: задача из итогов создаётся в его коллекции и уходит на сервер фоном
    sent = []
    _connected_caldav(backend, monkeypatch,
                      lambda event, login, password, **kw: sent.append((event, login, password)))
    transcript = _action_transcript()
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))

    backend.addActionToCalendar(0)
    tasks = [e for e in backend._calendar.events() if e.uid.startswith("govorilka-task-")]
    assert len(tasks) == 1
    assert tasks[0].calendar == "caldav:https://dav.example/cal/" and tasks[0].source == "caldav"
    assert [event.uid for event, _, _ in sent] == [tasks[0].uid]
    assert sent[0][1:] == ("user", "pass")


def test_action_falls_back_to_local_when_caldav_send_fails(backend, monkeypatch):
    # отправка новой встречи отказала: задача остаётся в локальном календаре, а не откатывается
    # перечитыванием сервера (на сервере её нет — так она потерялась бы); человек видит причину
    def refused(event, login, password, **kw):
        raise ValueError("Календарь не отвечает: сеть недоступна")

    _connected_caldav(backend, monkeypatch, refused)
    transcript = _action_transcript()
    backend.controller.transcript = transcript
    backend._on_transcript(transcript, Path("a.md"))
    toasts = []
    backend.toast.connect(lambda text, kind: toasts.append((text, kind)))

    backend.addActionToCalendar(0)
    tasks = [e for e in backend._calendar.events() if e.uid.startswith("govorilka-task-")]
    assert len(tasks) == 1
    assert tasks[0].calendar == "local" and tasks[0].source == "local"
    assert any("не ушла в подключённый календарь" in text and "осталась в календаре Говорилки" in text
               for text, _ in toasts)


def test_caldav_fetch_replaces_local_copy_with_same_uid(backend, monkeypatch):
    # сервер прислал встречу с uid локальной задачи: остаётся одна (серверная) копия, не две
    from govorilka import caldav as caldav_mod
    from govorilka.eventcal import CalEvent
    from govorilka.qt import backend as backend_module

    backend._calendar.upsert(CalEvent(
        uid="govorilka-task-x", title="Локальная копия", start="2026-12-21T10:00:00+03:00",
        end="2026-12-21T11:00:00+03:00", source="local", calendar="local"))
    fetched = CalEvent(
        uid="govorilka-task-x", title="Серверная копия", start="2026-12-21T10:00:00+03:00",
        end="2026-12-21T11:00:00+03:00", source="caldav", calendar="caldav:https://dav.example/cal/")
    monkeypatch.setattr(caldav_mod, "discover",
                        lambda url, user, pw: [caldav_mod.CalCollection(url="https://dav.example/cal/",
                                                                        name="Главная")])
    monkeypatch.setattr(caldav_mod, "fetch_events", lambda collection, user, pw: [fetched])
    monkeypatch.setattr(backend_module.secrets_store, "get_secret", lambda key: "pass")

    class SyncThread:
        def __init__(self, target=None, name=None, daemon=None):
            self._target = target

        def start(self):
            if self._target is not None:
                self._target()

    monkeypatch.setattr(backend_module.threading, "Thread", SyncThread)
    entry = {"url": "https://dav.example", "user": "u", "collections": []}
    backend._caldav = [entry]
    backend._load_caldav(entry)

    remaining = [e for e in backend._calendar.events() if e.uid == "govorilka-task-x"]
    assert len(remaining) == 1
    assert remaining[0].title == "Серверная копия"
    assert remaining[0].calendar == "caldav:https://dav.example/cal/"
