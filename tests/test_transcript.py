from datetime import datetime

from govorilka.transcript import SOURCE_MARK, AutoSaver, Transcript, Utterance, format_offset, safe_filename


def make() -> Transcript:
    return Transcript(datetime(2026, 10, 23, 14, 5), "Планёрка QA")


def test_empty_speaker_still_formats_a_parseable_line():
    # пустой говорящий раньше давал «**[01:00] :** …»: поиск такую строку не понимал
    from govorilka.transcript import format_line

    assert format_line(Utterance("", 60.0, "бюджет принят", 65.0, "system"), True) == "**[01:00] —:** бюджет принят"


def test_utterances_sorted_by_start():
    t = make()
    t.add(Utterance("Собеседник", 5.0, "второе"))
    t.add(Utterance("Я", 1.0, "первое"))
    assert [u.text for u in t.utterances] == ["Первое", "Второе"]  # чистка начинает предложения с заглавной


def test_markdown_contains_title_date_and_lines():
    t = make()
    t.add(Utterance("Я", 65, "Привет"))
    md = t.to_markdown()
    assert md.startswith("# Планёрка QA")
    assert "23.10.2026 14:05" in md
    assert "**[01:05] Я:** Привет" in md


def test_format_offset_with_hours():
    assert format_offset(3725) == "1:02:05"
    assert format_offset(float("inf")) == "00:00"  # битое время — начало ленты, а не OverflowError
    assert format_offset(float("nan")) == "00:00"
    assert format_offset(-3) == "00:00"


def test_safe_filename_strips_forbidden_chars():
    assert safe_filename('Релиз 2.1: "баги"/фиксы?') == "Релиз_2.1_багификсы"


def test_default_filename():
    # M1 шаг 3: корень файла — [Название_]дата_время (папка созвона будет с тем же именем)
    assert make().default_filename() == "Планёрка_QA_2026-10-23_14-05.md"
    assert Transcript(datetime(2026, 1, 2, 3, 4)).default_filename() == "2026-01-02_03-04.md"


def test_autosaver_writes_file(tmp_path):
    t = make()
    saver = AutoSaver(t, tmp_path / "sub")
    t.add(Utterance("Я", 0, "тест"))
    path = saver.save()
    assert path is not None and path.read_text(encoding="utf-8") == t.to_markdown()


def test_aliases_follow_the_person_when_voices_are_recounted():
    # после пересчёта голосов номер мог смениться: имя должно уехать за человеком, а не за номером
    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон")
    transcript.add(Utterance("Собеседник 1", 1.0, "привет", 2.0, "system", "Собеседник 1"))
    transcript.add(Utterance("Собеседник 1", 5.0, "как дела", 6.0, "system", "Собеседник 1"))
    assert transcript.rename_voice("Собеседник 1", "Марина") == 2
    assert transcript.rename_voice("Собеседник 9", "Пётр") == 0  # голоса уже нет: чужое имя не заводим
    assert {u.speaker for u in transcript.utterances} == {"Марина"}
    moved = transcript.relabel("system", {1.0: "Собеседник 2", 5.0: "Собеседник 2"})
    assert moved == 2
    assert {u.speaker for u in transcript.utterances} == {"Марина"}  # имя перешло на новый номер


def test_two_records_in_the_same_minute_get_different_files(tmp_path):
    from govorilka.transcript import AutoSaver, Transcript

    moment = datetime(2026, 5, 1, 12, 0)
    first = AutoSaver(Transcript(moment, "Созвон"), tmp_path)
    first.save()
    second = AutoSaver(Transcript(moment, "Созвон"), tmp_path)
    second.save()
    assert first.path != second.path
    assert second.path.name.endswith("_2.md")
    assert len(list(tmp_path.rglob("*.md"))) == 2  # M1 шаг 3: каждый созвон — в своей папке


def test_save_reports_a_problem_once_and_then_recovery(tmp_path, monkeypatch):
    # диск переполнен: человек узнаёт об этом один раз, а не на каждой реплике
    from govorilka.transcript import AutoSaver, Transcript

    states = []
    saver = AutoSaver(Transcript(datetime(2026, 5, 1, 12, 0), "Созвон"), tmp_path, states.append)
    saver.transcript.add(Utterance("Я", 1.0, "фраза", 2.0, "mic", "Я"))
    import errno

    monkeypatch.setattr("govorilka.transcript.write_atomic",
                        lambda path, text: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space left on device")))
    assert saver.save() is None and states and states[-1] == "нет места на диске"
    assert saver.save() is None and len(states) == 1  # второй раз не повторяем

    def recovering_write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)  # как настоящий write_atomic: папка созвона может отсутствовать
        return path.write_text(text, encoding="utf-8")

    monkeypatch.setattr("govorilka.transcript.write_atomic", recovering_write)
    assert saver.save() == saver.path and states[-1] is None  # сохранение снова работает


def test_marks_move_to_the_same_words_after_tidy():
    # чистка правит соседа слева («Олга» → «Ольга») — подсветка остальных слов не должна пропадать
    from govorilka.confidence import Mark

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон", names=["Ольга"])
    text = "Олга смотрит фываолдж"
    mark = Mark(text.index("фываолдж"), text.index("фываолдж") + len("фываолдж"), 0.2, "словарь")
    transcript.add(Utterance("Собеседник 1", 0, text, 2, "system", "v1", marks=(mark,)))
    utterance = transcript.utterances[-1]
    assert utterance.text == "Ольга смотрит фываолдж"
    assert [utterance.text[m.start:m.end] for m in utterance.marks] == ["фываолдж"]


def test_mark_on_the_corrected_word_itself_is_dropped():
    from govorilka.confidence import Mark

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон", names=["Ольга"])
    transcript.add(Utterance("Собеседник 1", 0, "Олга пришла", 2, "system", "v1",
                             marks=(Mark(0, 4, 0.2, "модель"),)))
    assert transcript.utterances[-1].marks == ()  # позиции метки исправленного слова к новому тексту не годятся


def test_marks_are_written_into_the_file():
    from govorilka.transcript import Transcript

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон")
    transcript.add(Utterance("", 5.0, "важное место", 5.0, SOURCE_MARK))
    markdown = transcript.to_markdown()
    assert "★" in markdown and "важное место" in markdown.lower()


def test_text_with_a_line_break_stays_one_transcript_line(tmp_path):
    # перевод строки внутри фразы разрывал формат файла: вторая половина перестаёт быть репликой,
    # её не находит поиск и не видит правка
    from govorilka import search

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон")
    transcript.add(Utterance("Собеседник 1", 1.0, "первая половина\nвторая половина", 3.0, "system", "Собеседник 1"))
    markdown = transcript.to_markdown()
    lines = [line for line in markdown.splitlines() if "половина" in line]
    assert len(lines) == 1  # фраза не растянулась на две строки
    assert "\n" not in search._plain(lines[0])
    folder = tmp_path
    (folder / "2026-05-01_созвон.md").write_text(markdown, encoding="utf-8")
    hits = search.search(folder, "половина")
    assert len(hits) == 1 and "вторая половина" in hits[0].text  # поиск видит всю фразу


def test_speaker_name_with_a_colon_is_read_back(tmp_path):
    # человек подписывает голос как удобно — «Марина: менеджер»; двоеточие раньше ломало разбор строки
    from govorilka import search

    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон")
    transcript.add(Utterance("Марина: менеджер", 1.0, "обсудили бюджет", 2.0, "system", "Марина: менеджер"))
    (tmp_path / "2026-05-01_созвон.md").write_text(transcript.to_markdown(), encoding="utf-8")
    hits = search.search(tmp_path, "бюджет")
    assert hits and hits[0].speaker == "Марина: менеджер" and hits[0].stamp == "00:01"


def test_speaker_and_title_with_newlines_stay_one_line():
    # имя с переводом строки (подписали из буфера) разорвало бы строку реплики в файле,
    # а заголовок с переводом строки выглядел бы второй шапкой документа
    transcript = Transcript(datetime(2026, 5, 1, 12, 0), "Созвон\n# Подделка")
    transcript.add(Utterance("Зло\n**Подделка**", 1.0, "привет", 2.0, "system", "v1"))
    markdown = transcript.to_markdown()
    lines = markdown.splitlines()
    assert lines[0] == "# Созвон # Подделка"
    assert sum(1 for line in lines if "Подделка" in line and line.startswith("**")) == 1
    assert "**[00:01] Зло **Подделка**:** Привет" in markdown


def test_write_atomic_survives_lone_surrogates(tmp_path):
    # lone surrogate из JSON-модели («\ud800»): запись падала UnicodeEncodeError,
    # и автосохранение транскрипта умирало вместе с файлом
    from govorilka.transcript import write_atomic

    path = tmp_path / "файл.md"
    write_atomic(path, "текст с \ud800 суррогатом")
    saved = path.read_text(encoding="utf-8")  # файл читается обычным UTF-8
    assert saved.startswith("текст с ") and saved.endswith(" суррогатом")


def test_docx_write_survives_lone_surrogates(tmp_path):
    from govorilka import docx_export

    path = tmp_path / "итоги.docx"
    docx_export.write(path, "# Итоги\n\nтекст с \ud800 суррогатом")
    assert path.exists() and path.stat().st_size > 0


def test_format_line_survives_none_text_and_speaker():
    # None вместо текста/говорящего раньше ронял запись файла AttributeError-ом на split
    from govorilka.transcript import format_line

    no_text = Utterance("Я", 0, None, 2, "mic")
    assert format_line(no_text, False) == "[00:00] Я: "
    no_speaker = Utterance(None, 0, "текст", 2, "mic")
    assert format_line(no_speaker, False) == "[00:00] —: текст"


def test_docx_write_survives_none_text(tmp_path):
    # None вместо текста — пустой документ, а не AttributeError на encode
    from govorilka import docx_export

    path = tmp_path / "пустой.docx"
    docx_export.write(path, None)
    assert path.exists() and path.stat().st_size > 0


def test_safe_filename_survives_none_title():
    # None вместо названия — пустой суффикс, а не TypeError из re: имя файла соберётся из даты
    assert safe_filename(None) == ""
    assert Transcript(datetime(2026, 12, 19), None).default_filename().endswith(".md")


def test_restore_ignores_broken_snapshots():
    # битый снимок (откат уточнения после сбоя) — транскрипт остаётся как был, а не падение на распаковке
    tr = make()
    for bad in ((), (tr.utterances,), (None, {}, set(), {}), None):
        tr.restore(bad)
    assert len(tr.utterances) == 0
    state = Transcript(datetime(2026, 12, 19), "x").full_state()
    tr.restore(state)
    assert len(tr.utterances) == 0


def test_docx_write_survives_garbage_path(tmp_path):
    # путь строкой от вызывающего — нормальный случай; совсем мусор — русская ValueError, а не AttributeError
    from pathlib import Path

    import pytest

    from govorilka import docx_export

    target = str(tmp_path / "d.docx")
    docx_export.write(target, "# Итоги")
    assert Path(target).exists()
    with pytest.raises(ValueError, match="Не указан файл"):
        docx_export.write(None, "текст")
    with pytest.raises(ValueError, match="Не указан файл"):
        docx_export.write(123, "текст")


def test_apply_refined_and_remove_survive_garbage():
    # снимок мусором целиком: транскрипт не падает, а честно пустеет; remove мусором — no-op
    tr = Transcript(datetime(2026, 12, 19), "тест")
    tr.add(Utterance("A", 0, "текст", 2, "system"))
    tr.apply_refined(None, None, None, None)
    assert len(tr.utterances) == 0
    tr.add(Utterance("A", 0, "текст", 2, "system"))
    tr.remove(None)
    tr.remove(123)
    assert len(tr.utterances) == 1
    tr.remove([])
    assert len(tr.utterances) == 1


def test_ctor_names_add_and_edits_survive_garbage():
    # имена мусором: None/число — пусто, строка — одно имя, не-строки в списке отфильтрованы
    assert Transcript(datetime(2026, 12, 19), "тест", None).names == ()
    assert Transcript(datetime(2026, 12, 19), "тест", 123).names == ()
    assert Transcript(datetime(2026, 12, 19), "тест", "Аня").names == ("Аня",)
    assert Transcript(datetime(2026, 12, 19), "тест", ["Аня", 123, None, "Боря"]).names == ("Аня", "Боря")
    # добавить мусором — тихий пропуск, а не AttributeError на voice_id
    tr = Transcript(datetime(2026, 12, 19), "тест")
    tr.add(None)
    tr.add(object())
    tr.add("строка")
    assert len(tr.utterances) == 0
    # правка текста мусором: честный False, и текст реплики не испорчен
    tr.add(Utterance("A", 0, "текст", 2, "system"))
    live = tr.utterances[0]
    assert tr.edit_utterance(live, 123) is False
    assert tr.edit_utterance(live, None) is False
    assert tr.utterances[0].text == live.text
    # метка мусором: тоже False, текст прежний (None при этом легально удаляет)
    tr2 = Transcript(datetime(2026, 12, 19), "тест2")
    tr2.add(Utterance("", 1, "метка", 1, SOURCE_MARK))
    mark = tr2.utterances[0]
    assert tr2.edit_note(mark, 123) is False
    assert tr2.utterances[0].text == mark.text
    # переподпись мусором: не-dict — ноль, не-строковые метки пропускаются
    assert tr.relabel("system", "строка") == 0
    assert tr.relabel("system", None) == 0
    assert tr.relabel("system", {0.0: 123}) == 0
    assert tr.utterances[0].voice_id == live.voice_id


def test_voice_naming_and_replacement_survive_garbage():
    # подписи голосов мусором: не-словарь и не-строковые пары молча пропускаются
    tr = Transcript(datetime(2026, 12, 19), "тест")
    tr.add(Utterance("Собеседник 1", 0, "текст", 2, "system", voice_id="v1"))
    assert tr.name_voices(None) == []
    assert tr.name_voices("строка") == []
    assert tr.name_voices({"v1": 123}) == []
    assert tr.name_voices({123: "Имя"}) == []  # ярлык обязан быть строкой, иначе имя висит на мусоре
    assert tr.display_name([]) == ""
    assert tr.display_name(None) == ""
    assert tr.display_name(123) == ""
    assert tr.rename_voice("v1", None) == 0
    assert tr.rename_voice("v1", 123) == 0
    assert tr.rename_voice([], "Имя") == 0
    # заменить реплики мусором: не-список реплики не трогает, список с мусором фильтруется
    tr.replace_all(None)
    tr.replace_all("строка")
    assert len(tr.utterances) == 1
    tr.replace_all([None])
    assert len(tr.utterances) == 0
    # время начала мусором: транскрипт всё равно работает и называется файлом
    odd = Transcript("не-время", "тест")
    assert odd.default_filename().startswith("тест_") and odd.default_filename().endswith(".md")  # M1 шаг 3: название первым
    assert odd.to_markdown().startswith("# тест")
    # итоги мусором: экспорт не падает
    tr.summary = 123
    assert tr.to_markdown().startswith("# тест")


def test_autosaver_and_writers_survive_garbage(tmp_path):
    import pytest

    from govorilka.transcript import unique_path, write_atomic

    tr = Transcript(datetime(2026, 12, 19), "тест")
    # папка строкой — нормальный путь; числом — понятный TypeError, транскрипт обязан быть Transcript
    assert AutoSaver(tr, str(tmp_path)).path.parent == tmp_path / "тест_2026-12-19_00-00"  # M1 шаг 3: папка созвона
    with pytest.raises(TypeError):
        AutoSaver(tr, 123)
    with pytest.raises(TypeError):
        AutoSaver(None, tmp_path)
    # обработчик состояния мусором: сбой записи возвращает None, а не TypeError «не вызван»
    saver = AutoSaver(tr, tmp_path, on_state=123)
    blocker = tmp_path / "файл-блокиратор"  # файл вместо папки: запись под ним невозможна на любой ОС (в отличие от /proc на Windows)
    blocker.write_text("x", encoding="utf-8")
    saver.path = blocker / "файл.md"
    assert saver.save() is None
    # писатели файлов: путь строкой принимается, текст мусором — честный TypeError
    target = tmp_path / "запись.txt"
    write_atomic(str(target), "текст")
    assert target.read_text(encoding="utf-8") == "текст"
    with pytest.raises(TypeError):
        write_atomic(target, 123)
    assert unique_path(str(target)) == tmp_path / "запись_2.txt"  # файл занят — следующая свободная нумерация
    with pytest.raises(TypeError):
        unique_path(None)


def test_autosaver_writes_into_meeting_folder(tmp_path):
    # M1 шаг 3 (AC-7.1): с названием — папка «Название_дата_время», файл внутри с тем же корнем; без — по дате
    titled = AutoSaver(Transcript(datetime(2026, 12, 19, 10, 0), "Бюджет"), tmp_path)
    assert titled.save() is not None
    assert titled.path == tmp_path / "Бюджет_2026-12-19_10-00" / "Бюджет_2026-12-19_10-00.md"
    assert titled.path.exists()

    plain = AutoSaver(Transcript(datetime(2026, 12, 19, 11, 30)), tmp_path)
    plain.save()
    assert plain.path == tmp_path / "2026-12-19_11-30" / "2026-12-19_11-30.md"


def test_organize_transcripts_moves_flat_calls_into_folders(tmp_path):
    # M1 шаг 3 (AC-7.3/AC-7.4): свои плоские записи (md+спутники) переезжают в папки,
    # чужие файлы и даты-«не даты» не трогаем; повторный запуск — no-op
    from govorilka.transcript import organize_transcripts

    stem = "2026-12-19_10-00_Бюджет"  # старая раскладка: дата первой
    (tmp_path / f"{stem}.md").write_text("# Бюджет\n", encoding="utf-8")
    (tmp_path / f"{stem}.mp4").write_bytes(b"video")
    (tmp_path / f"{stem}.video.json").write_text("{}", encoding="utf-8")
    (tmp_path / "Бюджет_2026-12-19_12-00.md").write_text("# Новый формат\n", encoding="utf-8")
    (tmp_path / "заметки.md").write_text("моё", encoding="utf-8")
    (tmp_path / "2026-13-40_25-99_Фейк.md").write_text("не дата", encoding="utf-8")

    assert organize_transcripts(tmp_path) == 2
    folder = tmp_path / stem
    assert (folder / f"{stem}.md").exists() and (folder / f"{stem}.mp4").exists()
    assert (folder / f"{stem}.video.json").exists()
    assert (tmp_path / "Бюджет_2026-12-19_12-00" / "Бюджет_2026-12-19_12-00.md").exists()
    assert (tmp_path / "заметки.md").exists() and (tmp_path / "2026-13-40_25-99_Фейк.md").exists()
    assert organize_transcripts(tmp_path) == 0  # повторный запуск ничего не двигает


def test_organize_transcripts_finishes_interrupted_move(tmp_path):
    # M1 шаг 3 (AC-7.5): конвертация прервалась после md — спутник дозагружается, md не дублируется;
    # мусорный корень — честный 0, а не падение
    from govorilka.transcript import organize_transcripts

    stem = "2026-12-19_10-00_Бюджет"
    folder = tmp_path / stem
    folder.mkdir()
    (folder / f"{stem}.md").write_text("# Бюджет\n", encoding="utf-8")
    (tmp_path / f"{stem}.mp4").write_bytes(b"video")

    assert organize_transcripts(tmp_path) == 1
    assert (folder / f"{stem}.mp4").exists()
    assert organize_transcripts(tmp_path / "нет-такой-папки") == 0
    assert organize_transcripts(None) == 0
    assert organize_transcripts(123) == 0


def test_utterance_coerces_garbage_fields():
    # поля реплики мусором: числа и строки приведены к безопасным, а не TypeError при создании/сравнении
    from govorilka.transcript import Utterance, format_line

    u = Utterance(123, "x", None, None, 42, voice_id=99, marks="мусор")
    assert u.start == 0.0 and u.end == 0.0
    assert u.speaker == "" and u.text == "" and u.source == "" and u.voice_id == ""
    assert u.marks == ()
    assert isinstance(format_line(u, True), str)


def test_utterance_translation_field_and_garbage():
    # LT-1 шаг 1: перевод реплики — поле с жизнью (мусор → пусто), по умолчанию пусто
    from govorilka.transcript import Utterance

    u = Utterance("Я", 1.0, "бюджет принят", 2.0, "mic", translation="The budget was approved")
    assert u.translation == "The budget was approved"
    for junk in (123, None, ["x"], object()):
        assert Utterance("Я", 1.0, "текст", 2.0, "mic", translation=junk).translation == ""
    assert Utterance("Я", 1.0, "текст").translation == ""


def test_markdown_and_plain_include_en_translation_line():
    # LT-1: в .md перевод — строка-цитата > EN: под репликой (OQ-T1), обычная реплика её не получает
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0), "Созвон")
    t.add(Utterance("Я", 1.0, "бюджет принят", 2.0, "mic", translation="The budget was approved"))
    t.add(Utterance("Аня", 3.0, "без перевода", 4.0, "system"))
    md = t.to_markdown()
    assert "> EN: The budget was approved" in md
    assert md.count("> EN:") == 1
    assert "EN: The budget was approved" in t.to_plain_text()


def test_translation_not_rendered_for_marks_and_notes():
    # служебные строки не переводятся (FR-T2): даже подложенный перевод в файл не попадает
    from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, format_line

    mark = Utterance("", 1.0, "тут обсуждали баг", 1.0, SOURCE_MARK, translation="bug discussed")
    note = Utterance("", 1.0, "Пауза", 1.0, SOURCE_NOTE, translation="Pause")
    assert "bug discussed" not in format_line(mark, True)
    assert "Pause" not in format_line(note, False)


def test_set_translation_and_edit_clears_it():
    # привязка перевода к реплике потокобезопасно; ручная правка текста сбрасывает устаревший перевод
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0))
    t.add(Utterance("Я", 1.0, "бюджет принят", 2.0, "mic"))
    stored = t.utterances[0]
    updated = t.set_translation(stored, "The budget was approved")
    assert updated is not None and updated.translation == "The budget was approved"
    assert t.utterances[0].translation == "The budget was approved"
    assert t.set_translation(t.utterances[0], 123) is None  # мусором не пишем
    assert t.set_translation(Utterance("Я", 9.0, "нет такой"), "x") is None
    assert t.edit_utterance(t.utterances[0], "бюджет утверждён") is True
    assert t.utterances[0].translation == ""


def test_docx_includes_translation_as_italic(tmp_path):
    # AC-T6.1: docx получает перевод (курсивом, без маркера цитаты «>»)
    import zipfile
    from datetime import datetime

    from govorilka import docx_export
    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0), "Созвон")
    t.add(Utterance("Я", 1.0, "бюджет принят", 2.0, "mic", translation="The budget was approved"))
    target = tmp_path / "call.docx"
    docx_export.write(target, t.to_markdown())
    with zipfile.ZipFile(target) as archive:
        xml = archive.read("word/document.xml").decode("utf-8")
    assert "The budget was approved" in xml
    assert "> EN:" not in xml
    assert "<w:i/>" in xml


def test_add_returns_stored_utterance():
    # LT-1 шаг 3: очередь перевода берёт именно сохранённый объект (после чистки/алиасов), не исходный
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0))
    stored = t.add(Utterance("Я", 1.0, "бюджет принят", 2.0, "mic"))
    assert stored is not None and stored == t.utterances[0]
    assert t.add("мусор") is None  # мусор вместо реплики — по-прежнему тихий пропуск


def test_prune_old_videos_removes_only_expired_ours(tmp_path):
    # M1 шаг 7 (FR-8/AC-8.1): старше срока — mp4 и sidecar удалены, транскрипт остаётся; чужие не трогаем
    from datetime import date

    from govorilka.transcript import prune_old_videos

    today = date(2026, 12, 19)
    old_folder = tmp_path / "2025-01-01_10-00"
    old_folder.mkdir()
    (old_folder / "2025-01-01_10-00.mp4").write_bytes(b"video")
    (old_folder / "2025-01-01_10-00.video.json").write_text("{}", encoding="utf-8")
    (old_folder / "2025-01-01_10-00.md").write_text("# Старый", encoding="utf-8")
    fresh_folder = tmp_path / "2026-12-01_10-00"
    fresh_folder.mkdir()
    (fresh_folder / "2026-12-01_10-00.mp4").write_bytes(b"video")
    (fresh_folder / "2026-12-01_10-00.video.json").write_text("{}", encoding="utf-8")
    (tmp_path / "2025-01-01_10-00.mp4").write_bytes(b"video")  # старый плоский формат — тоже наш
    (tmp_path / "чужой.mp4").write_bytes(b"video")  # не наш корень — не трогаем
    (tmp_path / "2025-02-30_10-00.mp4").write_bytes(b"video")  # битая дата — не трогаем и не падаем

    removed = prune_old_videos(tmp_path, 365, today=today)
    assert removed == 2
    assert not (old_folder / "2025-01-01_10-00.mp4").exists()
    assert not (old_folder / "2025-01-01_10-00.video.json").exists()
    assert (old_folder / "2025-01-01_10-00.md").exists()  # транскрипт остаётся всегда
    assert (fresh_folder / "2026-12-01_10-00.mp4").exists()
    assert (tmp_path / "чужой.mp4").exists()
    assert (tmp_path / "2025-02-30_10-00.mp4").exists()


def test_prune_old_videos_never_and_garbage_keep_days(tmp_path):
    # «никогда» (0) отключает чистку; мусорный срок — умолчание 365 дней
    from datetime import date

    from govorilka.transcript import prune_old_videos

    (tmp_path / "2025-01-01_10-00.mp4").write_bytes(b"video")
    assert prune_old_videos(tmp_path, 0, today=date(2026, 12, 19)) == 0
    assert (tmp_path / "2025-01-01_10-00.mp4").exists()
    assert prune_old_videos(tmp_path, "мусор", today=date(2026, 12, 19)) == 1
    assert not (tmp_path / "2025-01-01_10-00.mp4").exists()


# ---------- LT-2 шаг 2: язык перевода ----------


def test_translation_lang_field_and_garbage():
    # LT-2: язык перевода реплики — «en»/«ru»; мусор и отсутствие — пусто (писатель берёт EN, как в LT-1)
    from govorilka.transcript import Utterance

    u = Utterance("Собеседник", 1.0, "the budget", 2.0, "system", translation="бюджет принят", translation_lang="ru")
    assert u.translation_lang == "ru"
    for junk in (123, "xx", "EN", None, ["ru"]):
        assert Utterance("Я", 1.0, "текст", 2.0, "mic", translation="текст", translation_lang=junk).translation_lang == ""
    assert Utterance("Я", 1.0, "текст").translation_lang == ""


def test_markdown_and_plain_include_ru_translation_line():
    # LT-2: русский перевод в файле — > RU: (md) и RU: (plain); EN-строк при этом нет
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0), "Созвон")
    t.add(Utterance("Собеседник", 1.0, "the budget was approved", 2.0, "system", translation="бюджет принят", translation_lang="ru"))
    md = t.to_markdown()
    assert "> RU: бюджет принят" in md and "> EN:" not in md
    assert "RU: бюджет принят" in t.to_plain_text()


def test_set_translation_stores_lang_and_edit_clears_both():
    # LT-2: set_translation принимает язык; правка текста сбрасывает и перевод, и его язык
    from datetime import datetime

    from govorilka.transcript import Transcript, Utterance

    t = Transcript(datetime(2026, 12, 19, 10, 0))
    t.add(Utterance("Собеседник", 1.0, "the budget", 2.0, "system"))
    updated = t.set_translation(t.utterances[0], "бюджет принят", "ru")
    assert updated is not None and updated.translation_lang == "ru"
    assert t.edit_utterance(t.utterances[0], "the budget is approved")
    assert t.utterances[0].translation == "" and t.utterances[0].translation_lang == ""
    updated = t.set_translation(t.utterances[0], "the budget", "xx")  # мусорный язык не пишем
    assert updated is not None and updated.translation_lang == ""


def test_markdown_and_plain_include_chapter_headings():
    # волна 3 (Q5): главы длинного файла — заголовки перед первой репликой раздела
    from govorilka.chapters import Chapter

    t = Transcript(datetime(2026, 1, 1, 10, 0), "Лекция")
    t.add(Utterance("Лектор", 0, "начинаем лекцию про вероятностей", 20, "file", "Лектор"))
    t.add(Utterance("Лектор", 600, "переходим к практике и задачам", 620, "file", "Лектор"))
    t.chapters = (Chapter("Теория вероятностей", 0.0), Chapter("Практика и задачи", 600.0))
    md = t.to_markdown()
    assert "## [00:00] Теория вероятностей" in md
    assert md.index("## [10:00] Практика и задачи") < md.index("Переходим к практике")
    assert "[10:00] Практика и задачи" in t.to_plain_text()


def test_safe_filename_reserved_name_with_extension():
    # аудит B-06: Windows резервирует имя устройства и с расширением («CON.md» тоже нельзя)
    assert safe_filename("CON.md") == "CON_.md"
    assert safe_filename("aux.txt") == "aux_.txt"
    assert safe_filename("COM1.log") == "COM1_.log"
    assert safe_filename("Обычная тема.md") == "Обычная_тема.md"
