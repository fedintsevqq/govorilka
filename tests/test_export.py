"""Волна 3 (Q6): экспорт Obsidian/Notion — markdown с frontmatter и [[wikilinks]]."""

from datetime import datetime

from govorilka import export
from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, Transcript, Utterance


def _meeting() -> Transcript:
    t = Transcript(datetime(2026, 12, 19, 12, 30), "Планёрка: релиз")
    t.add(Utterance("Я", 65, "Начинаем.", 66, "mic", "Я"))
    t.add(Utterance("Анна", 70, "Бюджет утверждён.", 75, "system", "Анна"))
    t.add(Utterance("Анна", 80, "Сроки сдвигаем.", 85, "system", "Анна",
                    translation="We are shifting the deadlines.", translation_lang="en"))
    t.summary = "### Кратко\nОбсудили релиз."
    return t


def test_obsidian_frontmatter_has_title_date_participants_and_source():
    md = export.obsidian_markdown(_meeting())
    assert md.startswith("---\n")
    assert 'title: "Планёрка: релиз"' in md  # двоеточие в теме — кавычки спасают YAML
    assert "date: 2026-12-19" in md
    assert "created: 2026-12-19 12:30" in md
    assert '  - "[[Я]]"' in md and '  - "[[Анна]]"' in md  # участники — wikilinks, в кавычках (иначе YAML видит список)
    assert "source: Говорилка" in md
    assert "\n---\n" in md  # frontmatter закрыт


def test_obsidian_speakers_are_wikilinks_and_participants_deduplicated():
    md = export.obsidian_markdown(_meeting())
    assert "**[01:05] [[Я]]:** Начинаем." in md
    assert "**[01:10] [[Анна]]:** Бюджет утверждён." in md
    assert "**[01:10] Анна:**" not in md  # обычный ярлык не должен остаться
    assert md.count('"[[Анна]]"') == 1  # Анна сказала дважды — в участниках один раз


def test_obsidian_keeps_summary_translations_and_service_lines_plain():
    t = _meeting()
    t.add(Utterance("", 90, "пауза 5 сек", 91, SOURCE_NOTE))
    t.add(Utterance("", 95, "тут обсуждали баг", 96, SOURCE_MARK))
    md = export.obsidian_markdown(t)
    assert "## Итоги\n\n### Кратко\nОбсудили релиз." in md
    assert "> EN: We are shifting the deadlines." in md  # перевод реплики сохраняется как в обычном .md
    assert "_[01:30] Пауза 5 сек_" in md  # первую букву поднимает Transcript.add  # служебные строки — без wikilinks, как в format_line
    assert "**[01:35] ★ Тут обсуждали баг**" in md


def test_obsidian_without_summary_and_without_speakers():
    t = Transcript(datetime(2026, 1, 2, 9, 0), "")
    t.add(Utterance("", 1, "кто-то говорил без имени", 2, "mic"))
    md = export.obsidian_markdown(t)
    assert 'title: "Созвон"' in md  # пустая тема — «Созвон», как в обычном markdown
    assert "## Итоги" not in md and "participants:" not in md  # пустой список участников не пишем
    assert "**[00:01] —:** Кто-то говорил без имени" in md  # без имени — тире, а не пустая ссылка


def test_obsidian_sanitises_names_that_would_break_wikilinks_and_yaml():
    t = Transcript(datetime(2026, 1, 2, 9, 0), 'Тема "с кавычками\nи второй строкой"')
    t.add(Utterance("Анна ] тест [[", 1, "привет", 2, "mic"))
    md = export.obsidian_markdown(t)
    assert 'title: "Тема \\"с кавычками и второй строкой\\""' in md  # одна строка, кавычки экранированы
    assert "[[Анна тест]]" in md  # скобки из имени убраны — ссылка цела


def test_obsidian_survives_garbage():
    assert export.obsidian_markdown(None) == ""
    assert export.obsidian_markdown(123) == ""
    assert export.obsidian_markdown(object()) == ""
    broken = _meeting()
    broken.title = 123  # тема мусором — «Созвон», а не падение
    assert 'title: "Созвон"' in export.obsidian_markdown(broken)


# ---------- волна 3 (Q5): пакет созвона (.zip) ----------


def _package_video(tmp_path):
    video = tmp_path / "2026-12-19_12-30.mp4"
    video.write_bytes(b"\x00\x00\x00\x18ftypmp42fake-video")
    return video


def test_package_contains_markdown_docx_and_video(tmp_path):
    import io
    import zipfile
    from xml.etree import ElementTree

    transcript = _meeting()
    video = _package_video(tmp_path)
    target = tmp_path / "пакет.zip"
    export.write_package(target, transcript, video)
    stem = transcript.default_filename()[:-3]  # без .md
    with zipfile.ZipFile(target) as archive:
        names = archive.namelist()
        assert f"{stem}.md" in names and f"{stem}.docx" in names and video.name in names
        markdown = archive.read(f"{stem}.md").decode("utf-8")
        assert "## Итоги" in markdown and "Бюджет утверждён." in markdown  # итоги внутри пакета — в .md
        docx_root = ElementTree.fromstring(zipfile.ZipFile(io.BytesIO(archive.read(f"{stem}.docx"))).read("word/document.xml"))
        assert "Планёрка" in "".join(docx_root.itertext())
        assert archive.read(video.name) == video.read_bytes()
        assert archive.getinfo(video.name).compress_type == zipfile.ZIP_STORED  # видео уже сжато — без пережатия


def test_package_without_video_and_with_missing_video(tmp_path):
    import zipfile

    transcript = _meeting()
    for label, video in (("none", None), ("missing", tmp_path / "нет-такого.mp4"), ("garbage", 123)):
        target = tmp_path / f"пакет-{label}.zip"
        export.write_package(target, transcript, video)  # нет видео — пакет просто без него, не падение
        with zipfile.ZipFile(target) as archive:
            assert all(not name.endswith(".mp4") for name in archive.namelist())
            assert len(archive.namelist()) == 2


def test_package_survives_garbage():
    import pytest

    transcript = _meeting()
    with pytest.raises(ValueError):
        export.write_package(None, transcript)  # цели нет — русская ошибка, а не TypeError
    with pytest.raises(ValueError):
        export.write_package("куда-то.zip", None)  # разговора нет — собирать нечего
    with pytest.raises(ValueError):
        export.write_package("куда-то.zip", object())
