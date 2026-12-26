"""Этап 3: проектный глоссарий — фонетическая автокоррекция ASR по терминам проекта."""
from __future__ import annotations

from govorilka import project_glossary

TERMS = ["Говорилка", "YouTrack", "Р7-Офис", "TestIT", "GigaAM", "Kubernetes"]


def test_parse_terms_separators_and_dedup():
    terms = project_glossary.parse_terms("Р7-Офис, TestIT\nYouTrack; Говорилка ,TestIT,")
    assert terms == ["Р7-Офис", "TestIT", "YouTrack", "Говорилка"]


def test_parse_terms_garbage():
    assert project_glossary.parse_terms(None) == []
    assert project_glossary.parse_terms("") == []
    assert project_glossary.parse_terms(42) == []


def test_fuzzy_phonetic_correction():
    text = "горилка не видит ютрек и кубернетес"
    assert project_glossary.correct(text, TERMS) == "Говорилка не видит YouTrack и Kubernetes"


def test_translit_latins():
    assert project_glossary.correct("поставь задачу в ютрэк", TERMS) == "поставь задачу в YouTrack"
    out = project_glossary.correct("сборка в гигаам упала", TERMS)
    assert "GigaAM" in out


def test_hyphenated_term_token():
    out = project_glossary.correct("открой р7офис", TERMS)
    assert "Р7-Офис" in out  # токен без дефиса близок к термину с дефисом


def test_case_restored():
    assert project_glossary.correct("Горилка запустилась", TERMS) == "Говорилка запустилась"
    assert project_glossary.correct("Ютрек завис", TERMS) == "YouTrack завис"


def test_exact_term_untouched():
    text = "YouTrack и Говорилка на месте"
    assert project_glossary.correct(text, TERMS) == text


def test_substring_inside_word_not_touched():
    text = "подгорилка и переговорка на месте"
    assert project_glossary.correct(text, TERMS) == text


def test_url_and_email_tokens_not_touched():
    text = "адрес govorilka.ru, почта ютрек@mail.com"
    out = project_glossary.correct(text, TERMS)
    assert "govorilka.ru" in out and "ютрек@mail.com" in out


def test_no_recursion_single_pass():
    terms = ["ТестДок", "Тестдокер"]
    out = project_glossary.correct("тестдок готов", terms)
    assert out == "ТестДок готов"  # замена не пересканируется в «Тестдокер»


def test_short_tokens_not_fuzzed():
    out = project_glossary.correct("кот и код на месте", ["Кодекс"])
    assert out == "кот и код на месте"  # короткие слова исправляются только точно


def test_no_terms_no_change():
    assert project_glossary.correct("горилка ютрек", []) == "горилка ютрек"
    assert project_glossary.correct("горилка ютрек", None) == "горилка ютрек"
    assert project_glossary.correct(None, TERMS) is None


def test_tidy_integration():
    from govorilka import textclean

    out = textclean.tidy("горилка и ютрек", (), TERMS)
    assert "Говорилка" in out and "YouTrack" in out
