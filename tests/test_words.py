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
