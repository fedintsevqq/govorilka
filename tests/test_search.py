"""Умный поиск по прошлым созвонам: формы слов, разбор строк транскрипта и поиск по папке."""

from pathlib import Path

from govorilka.search import Match, line_matches, relevant_lines, search, words


def test_words_are_normalized_without_case_and_yo():
    assert words("Встретимся, Ёлки-палки!") == ["встретимся", "елки", "палки"]


def test_words_match_in_any_case_form():
    assert line_matches("встреча", "**[0:12] Аня:** обсудим встречу завтра")  # «встречу» — та же основа
    assert line_matches("встречами", "созвонились про встречи")
    assert line_matches("встреч", "на встрече обсуждали")  # надиктовали без окончания — тоже ищем
    assert not line_matches("встреча", "**[0:12] Аня:** обсуждали отпуск")
    assert not line_matches("кот", "обсудили котировку акций")  # короткие слова — только точно


def test_every_word_of_the_query_must_be_in_the_line():
    assert line_matches("хлеб молоко", "купить хлеб и молоко")
    assert not line_matches("хлеб масло", "купить хлеб и молоко")


def test_search_finds_utterances_with_time_and_speaker(tmp_path: Path):
    (tmp_path / "2026-12-18_10-00.md").write_text(
        "# Планёрка\n"
        "\n"
        "Дата: 18.12.2026 10:00\n"
        "\n"
        "**[0:05] Аня:** обсудим бюджет на квартал\n"
        "\n"
        "**[1:20] Борис:** бюджет согласован\n",
        encoding="utf-8",
    )
    found = search(tmp_path, "бюджет")
    assert [(m.speaker, m.stamp, m.text) for m in found] == [
        ("Аня", "0:05", "обсудим бюджет на квартал"),
        ("Борис", "1:20", "бюджет согласован"),
    ]
    assert found[0].title == "Планёрка" and found[0].when == "18.12.2026 10:00" and found[0].line == 5


def test_search_reads_marks_notes_and_summary_lines(tmp_path: Path):
    (tmp_path / "2026-12-18_10-00.md").write_text(
        "# Созвон\nДата: 18.12.2026 10:00\n"
        "## Итоги\n- Договорились про релиз\n"
        "## Разговор\n"
        "**[0:05] ★ тут обсуждали релиз**\n"
        "_[0:09] пауза, потом релиз_\n",
        encoding="utf-8",
    )
    found = search(tmp_path, "релиз")
    assert [(m.stamp, m.speaker, m.text) for m in found] == [
        ("", "", "Договорились про релиз"),
        ("0:05", "", "тут обсуждали релиз"),
        ("0:09", "", "пауза, потом релиз"),
    ]


def test_newer_calls_come_first_and_the_limit_is_kept(tmp_path: Path):
    for day in ("17", "18"):
        (tmp_path / f"2026-12-{day}_10-00.md").write_text(
            f"# Созвон {day}\nДата: {day}.12.2026 10:00\n**[0:01] Аня:** важный разговор\n",
            encoding="utf-8",
        )
    found = search(tmp_path, "разговор", limit=1)
    assert len(found) == 1 and found[0].title == "Созвон 18"
    assert all(isinstance(m, Match) for m in search(tmp_path, "разговор"))


def test_empty_query_and_missing_folder_give_nothing(tmp_path: Path):
    assert search(tmp_path, "   ") == []
    assert search(tmp_path / "нет-такой-папки", "слово") == []


# ---------- открытие найденного созвона ----------

class _Listener:
    def __getattr__(self, name):
        return lambda *a, **k: None


class _Hotkeys:
    def set_chord(self, chord): ...
    def set_dictation_chord(self, chord): ...
    def start(self): ...
    def stop(self): ...


def test_open_call_opens_only_files_from_the_transcripts_folder(tmp_path: Path, monkeypatch):
    from govorilka import controller as controller_module
    from govorilka.config import Settings

    opened = []
    monkeypatch.setattr(controller_module, "open_path", opened.append)
    controller = controller_module.Controller(
        _Listener(), Settings(transcripts_dir=str(tmp_path)), hotkeys=_Hotkeys()
    )
    inside = tmp_path / "2026-12-18_10-00.md"
    inside.write_text("# Созвон\n", encoding="utf-8")
    assert controller.open_call(str(inside)) and opened == [inside.resolve()]

    outside = tmp_path.parent / "чужой_файл.md"
    outside.write_text("чужое", encoding="utf-8")
    try:
        assert not controller.open_call(str(outside))  # чужие файлы поиск не открывает
    finally:
        outside.unlink()
    assert len(opened) == 1


def test_relevant_lines_picks_those_with_more_words_in_common():
    lines = [
        "Рефакторинг затронет два файла, но код тестами прикрыт",
        "Дедлайн у нас в четверг, потом релиз",
        "Кода в рефакторинге чуть, зато тесты надёжнее",
    ]
    picked = relevant_lines("Когда закончим рефакторинг кода", lines, limit=2)
    assert picked[0].startswith("Кода")  # два слова темы против одного
    assert picked[1].startswith("Рефакторинг")
    assert "Дедлайн" not in "\n".join(picked)


def test_relevant_lines_respects_limit_and_prefers_recent_lines():
    lines = [f"Вопрос про проект номер {i}" for i in range(10)]
    picked = relevant_lines("проект", lines, limit=3)
    assert len(picked) == 3
    assert picked == list(reversed(lines[-3:]))  # все равны — важнее свежие, они идут первыми


def test_relevant_lines_with_nonpositive_limit_returns_nothing():
    # отрицательный limit резал список с конца («все, кроме последней»), а не отключал выдачу
    assert relevant_lines("проект", ["проект один", "проект два"], limit=0) == []
    assert relevant_lines("проект", ["проект один", "проект два"], limit=-1) == []


def test_relevant_lines_ignores_words_missing_from_lines():
    assert relevant_lines("отчёт", ["Тут ничего про это"], limit=5) == []
    assert relevant_lines("", ["Что угодно"], limit=5) == []


def test_filters_by_speaker_and_period(tmp_path: Path):
    from datetime import datetime

    (tmp_path / "2026-12-01_10-00.md").write_text(
        "# Старый созвон\nДата: 01.12.2026 10:00\n**[0:05] Аня:** обсудим бюджет на квартал\n",
        encoding="utf-8",
    )
    (tmp_path / "2026-12-18_12-00.md").write_text(
        "# Свежий созвон\nДата: 18.12.2026 12:00\n**[0:05] Аня:** бюджет готов\n\n**[1:00] Борис:** бюджет согласован\n",
        encoding="utf-8",
    )
    now = datetime(2026, 12, 18, 13, 0)
    assert [m.text for m in search(tmp_path, "бюджет", speaker="борис", now=now)] == ["бюджет согласован"]
    assert [m.when for m in search(tmp_path, "бюджет", days=1, now=now)] == ["18.12.2026 12:00"] * 2
    assert [m.text for m in search(tmp_path, "бюджет", days=1, speaker="аня", now=now)] == ["бюджет готов"]
    assert len(search(tmp_path, "бюджет", now=now)) == 3   # без фильтров — всё время, все люди
    assert [m.text for m in search(tmp_path, "бюджет", days=2, now=now)] == ["бюджет готов", "бюджет согласован"]

def test_quoted_phrase_is_searched_as_adjacent_words():
    assert line_matches('"по бюджету"', "обсудим вопрос по бюджету")
    assert line_matches('"встреча по бюджету"', "назначили встречу по бюджету")
    assert not line_matches('"бюджет по"', "обсудим вопрос по бюджету")  # слова фразы — только подряд
    assert not line_matches('"по бюджету"', "бюджет обсудили по дороге")  # не рядом — не фраза
    assert line_matches('встреча "по бюджету"', "встреча по бюджету перенесена")  # слово и фраза вместе


def test_minus_words_exclude_lines():
    assert not line_matches("бюджет -отмена", "бюджет на отмену мероприятия")
    assert line_matches("бюджет -отмена", "бюджет согласован")
    assert not line_matches("-отмена", "бюджет согласован")  # только исключения — пустой запрос
    assert line_matches('бюджет "по бюджету" -смета', "встреча по бюджету: бюджет согласован")


def test_search_query_with_phrases_and_exclusions(tmp_path: Path):
    (tmp_path / "2026-12-18_10-00.md").write_text(
        "# Созвон\nДата: 18.12.2026 10:00\n"
        "**[0:05] Аня:** вопрос по бюджету закрыт\n"
        "**[0:07] Борис:** бюджет по дороге обсуждали\n"
        "**[0:09] Витя:** бюджет на отмену мероприятия\n",
        encoding="utf-8",
    )
    found = search(tmp_path, '"по бюджету" -отмена')
    assert [m.text for m in found] == ["вопрос по бюджету закрыт"]


def test_phrases_work_with_typographic_quotes():
    # русская раскладка печатает «ёлочки», а не прямые кавычки — фраза должна работать и с ними
    assert line_matches('«по бюджету»', "обсудим по бюджету вопрос")
    assert not line_matches('«по бюджету»', "бюджету обсудим по")  # слова вразнобой — это не фраза
    assert not line_matches('"по бюджету"', "бюджету обсудим по")


def test_speaker_filter_is_applied_before_the_limit(tmp_path):
    # длинный файл: реплики других участников не должны съедать лимит раньше реплик искомого
    lines = [f"**[0:{i:02d}] Мария:** да, согласна" for i in range(30)]
    lines.append("**[1:00] Иван:** да, сделаю смету")
    (tmp_path / "2026-12-19_15-00_Созвон.md").write_text(
        "# Созвон\n\nДата: 19.12.2026 15:00\n\n## Разговор\n\n" + "\n\n".join(lines) + "\n",
        encoding="utf-8",
    )
    from datetime import datetime
    found = search(tmp_path, "да", speaker="Иван", limit=5, now=datetime(2026, 12, 19, 20, 0))
    assert [(m.speaker, m.text) for m in found] == [("Иван", "да, сделаю смету")]
    # и по регистру — как обещает докстринг
    found = search(tmp_path, "да", speaker="мария", limit=2, now=datetime(2026, 12, 19, 20, 0))
    assert len(found) == 2 and all(m.speaker == "Мария" for m in found)


def test_minus_before_a_quoted_phrase_excludes_it():
    # «- "смета в конце"» — исключить фразу, а не требовать её
    assert not line_matches('бюджет -"смета в конце"', "бюджет со сметой в конце месяца")
    assert line_matches('бюджет -"смета в конце"', "бюджет на следующий квартал")
    assert line_matches('бюджет -«смета в конце»', "бюджет на следующий квартал")  # ёлочки тоже
    # а фраза без минуса по-прежнему требуется
    assert line_matches('бюджет "смета в конце"', "бюджет со сметой в конце месяца")


def test_search_survives_none_query(tmp_path):
    # None вместо запроса — пустой результат, а не TypeError из разбора запроса
    assert search(tmp_path, None) == []


def test_relevant_lines_survives_garbage():
    # None вместо запроса/строк раньше ронял TypeError: пустой запрос — пусто, битые строки пропускаются
    assert relevant_lines(None, ["текст"]) == []
    assert relevant_lines("текст", None) == []
    assert relevant_lines("текст", [None, "текст про дело"]) == ["текст про дело"]


def test_search_entry_survives_garbage_inputs(tmp_path):
    # папка числом, спикер None, дни/лимит строками: поиск продолжается, а не TypeError посреди окна поиска
    from datetime import datetime

    (tmp_path / "2026-12-18_12-00.md").write_text(
        "# Созвон\nДата: 18.12.2026 12:00\n**[0:05] Аня:** привет мир\n", encoding="utf-8")
    now = datetime(2026, 12, 19, 12, 0)
    assert search(123, "привет", now=now) == []
    assert len(search(tmp_path, "привет", speaker=None, now=now)) == 1
    assert len(search(tmp_path, "привет", days="7", now=now)) == 1
    assert len(search(tmp_path, "привет", limit=None, now=now)) == 1
    assert len(search(tmp_path, "привет", limit="5", now=now)) == 1
    # момент мусором при фильтре по дням: поиск продолжается от сегодняшнего дня, а не AttributeError на replace
    assert isinstance(search(tmp_path, "привет", days=1, now=123), list)
    assert isinstance(search(tmp_path, "привет", days=7, now="x"), list)


def test_relevant_lines_and_parse_when_survive_garbage():
    # лимит мусором — умолчание; строки числом — пропуск; дата None — None, а не TypeError из strptime
    from govorilka.search import _parse_when

    assert relevant_lines("привет", ["привет мир"], limit=None)
    assert relevant_lines("привет", ["привет мир"], limit="8")
    assert relevant_lines("привет", 123) == []
    assert _parse_when(None) is None
    assert _parse_when(123) is None


def test_line_helpers_survive_garbage():
    from govorilka.search import norm, stem

    # запрос/строка мусором: просто «не совпало», а не TypeError из re
    assert line_matches(123, "текст") is False
    assert line_matches("текст", None) is False
    assert line_matches(None, None) is False
    assert words(123) == []
    assert words(None) == []
    assert stem(None) == ""
    assert stem(123) == ""
    assert norm([]) == ""


def test_search_finds_english_translation_and_attaches_it(tmp_path):
    # LT-1 шаг 6: строка > EN: — часть реплики: находится по-английски, спикер/время — от реплики, дублей нет
    from datetime import datetime

    from govorilka import search
    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0), "Созвон")
    t.add(Utterance("Я", 5.0, "бюджет принят", 7.0, "mic", translation="The budget was approved"))
    (tmp_path / "2026-12-19_10-00.md").write_text(t.to_markdown(), encoding="utf-8")

    found = search.search(tmp_path, "budget")
    assert len(found) == 1
    assert found[0].speaker == "Я" and found[0].stamp == "00:05"
    assert found[0].translation == "The budget was approved"
    # фильтр по говорящему работает и для английского совпадения
    assert search.search(tmp_path, "budget", speaker="Аня") == []
    assert len(search.search(tmp_path, "approved", speaker="я")) == 1


def test_search_reads_meeting_folders_and_flat_layout(tmp_path):
    # M1 шаг 3: поиск читает обе раскладки — плоскую (старые) и папки созвонов (новые); новые выше
    import os
    from datetime import datetime

    from govorilka import search
    from govorilka.transcript import Transcript, Utterance

    folder = tmp_path / "Бюджет_2026-12-19_10-00"
    folder.mkdir()
    fresh = Transcript(datetime(2026, 12, 19, 10, 0), "Финансы")  # заголовок без «бюджет»: матч только по реплике
    fresh.add(Utterance("Я", 5.0, "бюджет принят", 7.0, "mic"))
    (folder / "Бюджет_2026-12-19_10-00.md").write_text(fresh.to_markdown(), encoding="utf-8")

    flat = tmp_path / "2026-12-18_09-00.md"
    old = Transcript(datetime(2026, 12, 18, 9, 0), "Старый")
    old.add(Utterance("Аня", 3.0, "бюджет прошлого года", 4.0, "system"))
    flat.write_text(old.to_markdown(), encoding="utf-8")
    os.utime(flat, (1000.0, 1000.0))  # плоский файл заведомо старше папки

    found = search.search(tmp_path, "бюджет")
    assert len(found) == 2
    assert found[0].title == "Финансы" and found[1].title == "Старый"  # новые созвоны первыми, как раньше


def test_search_finds_russian_translation_and_attaches_it(tmp_path):
    # LT-2 шаг 3: строка > RU: — часть реплики, как > EN:: находится по-русски, дублей нет
    from datetime import datetime

    from govorilka import search
    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0), "Созвон")
    t.add(Utterance("Собеседник", 5.0, "the budget was approved", 7.0, "system", translation="бюджет принят", translation_lang="ru"))
    written = t.to_markdown()
    assert "> RU: бюджет принят" in written  # писатель LT-2 шага 2 уже так пишет; здесь — ридер поиска
    (tmp_path / "2026-12-19_10-00.md").write_text(written, encoding="utf-8")

    found = search.search(tmp_path, "бюджет")
    assert len(found) == 1
    assert found[0].speaker == "Собеседник" and found[0].stamp == "00:05"
    assert found[0].translation == "бюджет принят"
    assert search.search(tmp_path, "бюджет", speaker="Я") == []  # фильтр по говорящему работает и для RU совпадения
    # вариант без пробела (>RU:) читается так же
    (tmp_path / "2026-12-19_10-00.md").write_text(written.replace("> RU:", ">RU:"), encoding="utf-8")
    assert search.search(tmp_path, "бюджет")[0].translation == "бюджет принят"


# ─── смысловые фильтры и сущности (волна 3, Q4) ───


def test_classify_tags_decisions_deadlines_and_money():
    from govorilka.search import classify

    assert classify("Решили запускать в пятницу, бюджет 1,5 млн рублей") == ("decision", "deadline", "money")
    assert classify("договорились сдать до 12 мая") == ("decision", "deadline")
    assert classify("смета на 300 тыс.") == ("money",)
    assert classify("Простой разговор про отпуск и выходные") == ()
    assert classify("РЕШИЛИ и СОГЛАСОВАЛИ") == ("decision",)


def test_entities_find_dates_money_numbers_and_names():
    from govorilka.search import entities

    text = "Аня сказала: бюджет 1,5 млн рублей, сдаём до 12 мая, это 3 раза из 10, сказал Борис."
    found = {text[item["start"]:item["end"]]: item["kind"] for item in entities(text)}
    assert found["1,5 млн рублей"] == "money"
    assert found["12 мая"] == "date"
    assert found["3"] == "number" and found["10"] == "number"
    assert found["Борис"] == "name"
    assert "Аня" not in found  # имя в начале реплики — не сущность, а начало фразы


def test_classify_and_entities_survive_garbage():
    from govorilka.search import classify, entities

    for junk in (None, 123, ["текст"], object()):
        assert classify(junk) == ()
        assert entities(junk) == ()


def test_search_filters_by_kind_before_limit(tmp_path: Path):
    (tmp_path / "2026-12-18_10-00.md").write_text(
        "# Созвон\nДата: 18.12.2026 10:00\n"
        "**[0:05] Аня:** обсудили отпуск\n"
        "**[0:10] Аня:** решили отпуск продлить\n"
        "**[0:15] Борис:** отпуск стоит 200 тыс. рублей\n",
        encoding="utf-8",
    )
    assert [m.text for m in search(tmp_path, "отпуск", kind="decision")] == ["решили отпуск продлить"]
    assert [m.text for m in search(tmp_path, "отпуск", kind="money")] == ["отпуск стоит 200 тыс. рублей"]
    assert len(search(tmp_path, "отпуск", kind="deadline")) == 0
    assert len(search(tmp_path, "отпуск", kind="мусор")) == 3  # мусорный фильтр — без фильтра
    assert search(tmp_path, "отпуск", kind="money")[0].tags == ("money",)


def test_ranked_finds_lines_for_a_natural_question(tmp_path: Path):
    from govorilka.search import ranked

    (tmp_path / "2026-03-10_10-00.md").write_text(
        "# Созвон\nДата: 10.03.2026 10:00\n"
        "**[0:05] Аня:** обсудили отпуск и выходные\n"
        "**[1:00] Борис:** бюджет на март утвердили в объёме сто тысяч\n"
        "**[2:00] Борис:** ещё раз про бюджет: смету покажем в пятницу\n",
        encoding="utf-8",
    )
    found = ranked(tmp_path, "что мы решили про бюджет в марте?")
    assert [m.text for m in found][0] == "бюджет на март утвердили в объёме сто тысяч"  # два слова вопроса — выше
    assert "отпуск" not in " ".join(m.text for m in found)
    assert found[0].tags == ("decision",)  # «март» без числа и «сто тысяч» прописью тегами не считаются
    assert ranked(tmp_path, "что мы в про") == []  # одни служебные слова — искать нечего
    assert ranked(tmp_path, None) == [] and ranked(None, "бюджет") == []
    assert ranked(tmp_path, "бюджет", limit=0) == []
