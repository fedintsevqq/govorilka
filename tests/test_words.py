"""Словарь русского языка: правка осечек распознавания, нормальные формы, защита авто-словаря."""

from datetime import datetime

from govorilka import glossary, words
from govorilka.search import line_matches
from govorilka.transcript import Transcript, Utterance


def test_known_words_are_never_touched():
    assert words.correct("привет, Света, как дела") == "привет, Света, как дела"
    assert words.correct("он сел на стул") == "он сел на стул"
    assert words.known("света") and not words.known("марына")


def test_misspellings_are_fixed_including_names():
    assert words.correct("Марына сказала") == "Марина сказала"
    assert words.correct("передай Олга файл") == "передай Ольга файл"  # пропущен мягкий знак
    assert words.correct("марына пришла и олга сидела") == "марина пришла и ольга сидела"


def test_unknown_terms_are_left_alone():
    # «кубернетес» — не слово русского языка, но и не осечка: править не на что
    assert words.correct("в кубернетесе упал под") == "в кубернетесе упал под"


def test_normal_forms_come_from_the_dictionary():
    assert words.normal("встречами") == "встреча"
    assert words.normal("людей") == "человек"  # супплетивизм: словарь знает, что это одно слово


def test_search_matches_irregular_word_forms():
    assert line_matches("сколько людей", "Сколько человек пришло")  # людей ↔ человек — по словарю


def test_transcript_add_fixes_misspellings():
    t = Transcript(datetime(2026, 12, 19), "Созвон")
    t.add(Utterance("Я", 1, "Марына, смотри сюда", 2, "system"))
    assert t.snapshot()[0][0].text == "Марина, смотри сюда"


def test_suggest_does_not_touch_pairs_of_real_words():
    # «мира» и «мина» — настоящие слова в одной правке: это не ошибка распознавания
    lines = ["мира три", "мина два", "мира четыре", "мина пять", "мира шесть", "мина семь"]
    assert glossary.suggest(lines) == []


def test_suggest_catches_a_name_misspelling_quickly():
    # «марына» — не слово, «Марина» — имя: ловим и без долгих повторов
    assert glossary.suggest(["Марына сказала", "марына пришла", "Марина ушла"]) == [("марына", "Марина")]


def test_absurdly_long_token_does_not_hang_correction():
    # мусорное «слово» из тысяч букв: перебор правок строил миллионы строк и вешал чистку текста
    token = "а" * 5000
    assert words.correction(token) is None
    assert words.candidates(token) == []
    assert words.correct(token) == token


def test_unload_frees_the_dictionary_for_later():
    assert words.known("света")
    words.unload()          # модели выгружены — словарь отдыхает
    assert words.normal.cache_info().currsize == 0
    assert words.known("света")   # следующее обращение загрузило всё заново


def test_data_dir_extracts_the_archive_on_first_use(tmp_path, monkeypatch):
    import tarfile

    pkg, data = tmp_path / "pkg", tmp_path / "data"
    (pkg / "data").mkdir(parents=True)
    data.mkdir()
    file = tmp_path / "words.dawg"
    file.write_bytes(b"fake")
    with tarfile.open(pkg / "data" / "morph.tar.gz", "w:gz") as tar:
        tar.add(file, arcname="words.dawg")
    monkeypatch.setattr(words, "PACKAGE_DIR", pkg)
    monkeypatch.setattr(words, "DATA_DIR", data)
    monkeypatch.setattr(words, "ARCHIVE", pkg / "data" / "morph.tar.gz")
    folder = words._data_dir()
    assert folder == data / "morph" and (folder / "words.dawg").read_bytes() == b"fake"
    (folder / "words.dawg").write_bytes(b"already")   # второй раз не распаковываем заново
    assert words._data_dir() == folder


def test_hostile_archive_is_rejected(tmp_path, monkeypatch):
    import tarfile

    import pytest

    pkg, data = tmp_path / "pkg", tmp_path / "data"
    (pkg / "data").mkdir(parents=True)
    data.mkdir()
    evil = tmp_path / "evil"
    evil.write_bytes(b"x")
    with tarfile.open(pkg / "data" / "morph.tar.gz", "w:gz") as tar:
        tar.add(evil, arcname="../evil")
    monkeypatch.setattr(words, "PACKAGE_DIR", pkg)
    monkeypatch.setattr(words, "DATA_DIR", data)
    monkeypatch.setattr(words, "ARCHIVE", pkg / "data" / "morph.tar.gz")
    with pytest.raises(RuntimeError):
        words._data_dir()


def test_candidates_offers_near_words_with_names_and_sound_pairs_first():
    assert "Ольга" in words.candidates("Олга")  # звуковая пара ь/ъ — из правок слова
    assert "Марина" in words.candidates("Марына")
    assert words.candidates("микросервисы") == [] or all(words.known(c) for c in words.candidates("микросервисы"))
    assert words.candidates("человек") == []  # настоящие слова не предлагаем к замене


def test_address_abbreviations_next_to_numbers_stay_untouched():
    # «дом 5 корп» и «дом 5 корп. 2» — адрес, а не «карп»: цифра может быть и до, и после сокращения
    assert words.correct("дом 5 корп") == "дом 5 корп"
    assert words.correct("дом 5 корп. 2") == "дом 5 корп. 2"


def test_capitalized_unknown_words_are_not_falsified_by_sound_pairs():
    # «Сбере» — название, а не осечка: «звуковая пара» Сбире испортила бы имя компании
    assert words.correct("работа в Сбере") == "работа в Сбере"
    # а настоящие осечки имён по-прежнему чинятся
    assert words.correct("Марына сказала") == "Марина сказала"


def test_words_are_not_fixed_inside_links_and_addresses():
    # «марына@mail.ru» и «https://марына.рф» — настоящие адреса: правка сломала бы контакт и ссылку
    assert words.correct("пишите на марына@mail.ru") == "пишите на марына@mail.ru"
    assert words.correct("смотри https://марына.рф") == "смотри https://марына.рф"
    assert words.correct("марына пришла") == "марина пришла"  # обычное слово по-прежнему правится


def test_candidates_non_positive_limit_is_empty():
    # limit=-1 срезом [:limit] раньше отдавал почти весь список вместо пустого
    assert words.candidates("марына", 0) == []
    assert words.candidates("марына", -1) == []


def test_non_string_word_is_treated_as_empty():
    # None/число вместо слова раньше роняли коррекцию TypeError-ом посреди фразы
    assert words.correction(None) is None
    assert words.correction(123) is None
    assert words.known(None) is False
    assert words.known(123) is False
    assert words.normal(None) == ""
    assert words.normal(123) == ""
    assert words.candidates(None) == []
    assert words.candidates(123) == []


def test_correct_survives_none_text():
    # None вместо фразы: пустая строка, а не TypeError из re
    assert words.correct(None) == ""


def test_candidates_survive_garbage_limit():
    # лимит мусором: обычный (3), а не TypeError на сравнении/срезе
    assert isinstance(words.candidates("марына", limit="мусор"), list)
    assert isinstance(words.candidates("марына", limit=None), list)
    assert len(words.candidates("марына", limit=2.5)) <= 2
