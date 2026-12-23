"""Живой перевод LT-1: пост-обработка терминов, движки, ошибки по-русски."""

import pytest

from govorilka.translate import FakeTranslator, LocalTranslator, TranslateError, fix_terms


def test_fix_terms_replaces_copied_term_with_wanted():
    # движок скопировал русский термин как есть — заменяем на нужный английский вариант
    pairs = [("кубернетес", "Kubernetes")]
    assert fix_terms("мы про кубернетес говорили", "we talked about кубернетес", pairs) == "we talked about Kubernetes"
    # уже правильный перевод не трогаем
    assert fix_terms("кубернетес", "Kubernetes update", pairs) == "Kubernetes update"
    # термина в исходнике нет — перевод не трогаем
    assert fix_terms("другой разговор", "кубернетес", pairs) == "кубернетес"


def test_fix_terms_preserves_latin_brand_terms():
    # канонические латинские написания из глоссария должны дожить до перевода как есть
    pairs = [("Kubernetes", "Kubernetes")]
    assert fix_terms("деплой в Kubernetes сегодня", "deploy to Kubernetes today", pairs) == "deploy to Kubernetes today"
    assert fix_terms("деплой в Kubernetes сегодня", "deploy to кубернетес today", pairs) == "deploy to кубернетес today"


def test_fix_terms_survives_garbage():
    assert fix_terms(None, "текст", [("a", "b")]) == "текст"
    assert fix_terms("исходник", None, [("a", "b")]) == ""
    assert fix_terms("a", "b", None) == "b"
    assert fix_terms("a", "b", [("a",), "мусор", (1, "x"), ("", "y"), None]) == "b"


def test_fake_translator_maps_guards_and_applies_terms():
    fake = FakeTranslator({"бюджет принят": "the budget was approved"})
    assert fake.translate("бюджет принят") == "the budget was approved"
    assert fake.translate("неизвестное") == "неизвестное"
    assert fake.translate(123) == ""
    assert fake.translate("") == ""
    termed = FakeTranslator({"мы про кубернетес": "we talked about кубернетес"}, pairs=[("кубернетес", "Kubernetes")])
    assert termed.translate("мы про кубернетес") == "we talked about Kubernetes"


def test_fake_translator_failure_is_russian_error():
    with pytest.raises(TranslateError, match="перевод"):
        FakeTranslator(fail=True).translate("текст")


def test_local_translator_without_bundle_is_russian_error(tmp_path):
    with pytest.raises(TranslateError, match="модел"):
        LocalTranslator(tmp_path / "нет-такой-папки")


def test_local_translator_rejects_garbage_bundle_path():
    with pytest.raises(TranslateError, match="модел"):
        LocalTranslator(123)


def test_default_pairs_come_from_glossary_canonicals():
    from govorilka.translate import default_pairs

    pairs = default_pairs()
    assert pairs
    assert all(isinstance(a, str) and a == b for a, b in pairs)  # needle == wanted: латинские бренды как есть
    assert any(a == "Kubernetes" for a, _ in pairs)
