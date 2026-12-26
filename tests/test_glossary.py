"""Словарь правильных написаний: встроенный, личный, авто-обучение."""

from datetime import datetime

import pytest

from govorilka import glossary
from govorilka.transcript import Transcript, Utterance


@pytest.fixture(autouse=True)
def _isolated_personal_dictionary(tmp_path, monkeypatch):
    """Личный словарь и счётчик правок — во временные файлы: тесты не читают и не пишут настоящий словарь человека.

    Тесты ниже патчат пути сами под свои tmp_path; фикстура нужна тем, кто этого не делает
    (suggest/correct): без неё они видели бы пары из личного glossary.txt на машине разработчика.
    """
    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")
    glossary._invalidate()  # кэш таблицы мог остаться от чужого файла с тем же mtime


# ─── встроенный словарь ───


def test_variants_become_canonical_including_word_forms():
    assert glossary.correct("встретились в кубернетесе и джирой") == "встретились в Kubernetes и Jira"
    assert glossary.correct("пуш в гитхабом") == "пуш в GitHub"
    assert glossary.correct("открой гитхаб") == "открой GitHub"


def test_phrases_and_definitive_russian_spelling():
    assert glossary.correct("во первых, сделай пул реквест") == "во-первых, сделай Pull request"
    assert glossary.correct("бекенд и фронт енд") == "бэкенд и фронтенд"


def test_ordinary_words_are_not_touched():
    assert glossary.correct("он сел на стул и открыл дверь") == "он сел на стул и открыл дверь"


def test_terms_lists_canonical_spelling():
    assert glossary.terms("кубер упал, джира молчит") == ["Kubernetes", "Jira"]


# ─── личный словарь ───


def test_personal_pairs_win_over_builtin(tmp_path, monkeypatch):
    personal = tmp_path / "glossary.txt"
    personal.write_text("Кубер\tкубернетес\n", encoding="utf-8")
    monkeypatch.setattr(glossary, "PERSONAL_FILE", personal)
    assert glossary.correct("в кубернетесе упал под") == "в Кубер упал под"


# ─── авто-обучение ───


def test_suggest_finds_misspellings_with_a_clear_winner():
    # «Олга» даже чаще «Ольги» — но настоящее имя главнее частоты
    lines = ["Олга пришла", "ольга ушла", "Олга сидит", "Ольга сказала"]
    assert glossary.suggest(lines) == [("олга", "Ольга")]


def test_suggest_prefers_a_real_name_when_counts_are_equal():
    lines = ["Марына сказала", "Марина пришла", "Марина ушла", "марына опоздала"]
    assert glossary.suggest(lines) == [("марына", "Марина")]


def test_suggest_finds_a_short_name_misspelling_next_to_the_real_name():
    # «Ана» — всего три буквы и раньше пропускалась: рядом с настоящим именем это осечка, а не слово
    lines = ["Ана пришла", "Анна ушла", "Ана сказала", "Анна пришла"]
    assert glossary.suggest(lines) == [("ана", "Анна")]


def test_suggest_ignores_word_forms_and_rare_pairs():
    # «теста»/«тесте» — формы одного слова, стеммер их не трогает
    assert glossary.suggest(["теста было два", "тесте сказали", "тесты упали", "теста хватит"]) == []
    assert glossary.suggest(["Аня пришла", "Ане хватит"]) == []  # слишком мало повторов


def test_learn_appends_to_personal_file(tmp_path, monkeypatch):
    personal = tmp_path / "glossary.txt"
    monkeypatch.setattr(glossary, "PERSONAL_FILE", personal)
    learned = glossary.learn(["Олга пришла", "ольга ушла", "Олга сидит", "Ольга сказала"])
    assert learned == [("олга", "Ольга")]
    assert personal.read_text(encoding="utf-8") == "Ольга\tолга\n"
    assert glossary.learn(["Олга опять"]) == []  # уже запомнили


# ─── интеграция с транскриптом ───


def test_transcript_add_cleans_text_and_fixes_spellings():
    t = Transcript(datetime(2026, 12, 19), "Созвон")
    t.add(Utterance("Я", 1, "э-э, ну мы как бы запустим кубер в джире", 2, "system"))
    assert t.snapshot()[0][0].text == "Мы запустим Kubernetes в Jira"


def test_personal_pairs_can_be_added_and_removed(tmp_path, monkeypatch):
    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    assert glossary.add_pair("Кубер", "Kubernetes")
    assert glossary.personal_pairs() == [("кубер", "Kubernetes")]
    assert glossary.correct("Соберём кубер кластер") == "Соберём Kubernetes кластер"
    assert glossary.add_pair("кубер", "Kubernetes")   # такую же пару не дублируем
    assert glossary.personal_pairs() == [("кубер", "Kubernetes")]
    assert glossary.add_pair("кубер", "K8s")          # существующую переписываем
    assert glossary.personal_pairs() == [("кубер", "K8s")]
    assert glossary.remove_pair("Кубер")
    assert glossary.personal_pairs() == []
    assert glossary.correct("Соберём кубер кластер") == "Соберём Kubernetes кластер"   # встроенная пара осталась
    assert glossary.add_pair("штукас", "Штукенция")
    assert glossary.correct("Возьми штукас") == "Возьми Штукенция"
    assert glossary.remove_pair("штукас")
    assert glossary.correct("Возьми штукас") == "Возьми штукас"   # личную пару убрали — больше не правим
    assert not glossary.add_pair("", "Kubernetes")     # пустую пару не пишем


def test_lexicon_survives_non_string_names():
    from govorilka import lexicon

    assert lexicon.correct("марина сказала", [None, 42, "Марина"]) == "марина сказала"


def test_lexicon_does_not_rewrite_another_real_name():
    # «Маша» в одну правку от «Миши»: чужое настоящее имя не должно превращаться в имя из списка
    from govorilka import lexicon

    assert lexicon.correct("маша и миша пришли", ["Миша"]) == "маша и миша пришли"
    assert lexicon.correct("Таня позвонила", ["Тоня"]) == "Таня позвонила"
    # а настоящую осечку рядом с именем правим по-прежнему, сохраняя регистр
    assert lexicon.correct("олга сказала", ["Ольга"]) == "ольга сказала"
    assert lexicon.correct("Олга сказала", ["Ольга"]) == "Ольга сказала"


def test_lexicon_fixes_short_broken_names():
    # «Ана» — осечка на «Анна»: короткое слово раньше не правилось, потому что основа получалась такой же длины
    from govorilka import lexicon

    assert lexicon.correct("Ана пришла, Олга ушла", ["Анна", "Ольга"]) == "Анна пришла, Ольга ушла"
    assert lexicon.correct("марина и ана пошли к ольге", ["Марина", "Анна", "Ольга"]) == "марина и анна пошли к ольге"
    # прозвища и формы настоящих имён не трогаем: «Аня» и «Аню» — не осечки
    assert lexicon.correct("Аня пришла", ["Анна"]) == "Аня пришла"
    assert lexicon.correct("передай Аню файл", ["Анна"]) == "передай Аню файл"
    assert lexicon.correct("она пришла", ["Анна"]) == "она пришла"


def test_lexicon_and_tidy_survive_none_names():
    # вызывающие места вправе не знать имён: None вместо списка — как пустой список, а не TypeError
    from govorilka import lexicon, textclean

    assert lexicon.correct("Привет, Олга", None) == "Привет, Олга"  # type: ignore[arg-type]  # без списка имён не правим, но и не падаем
    assert textclean.tidy("Привет, Олга", None) == "Привет, Ольга"  # type: ignore[arg-type]  # словарь слов осечку всё равно поправит


def test_links_and_emails_are_not_corrected():
    # в ссылке правильное написание задано автором: «https://slack.com/слак» ломать нельзя
    assert glossary.correct("https://slack.com/слак") == "https://slack.com/слак"
    assert glossary.correct("пишите на слак@mail.ru") == "пишите на слак@mail.ru"
    assert glossary.correct("смотри https://x.ru/слак и слак") == "смотри https://x.ru/слак и Slack"
    assert glossary.terms("ссылка https://slack.com/слак и слак") == ["Slack"]


def test_lexicon_does_not_touch_links():
    from govorilka import lexicon

    assert lexicon.correct("https://марына.рф и Марына", ["Марина"]) == "https://марына.рф и Марина"


def test_personal_glossary_with_bom_keeps_the_first_pair(tmp_path, monkeypatch):
    # BOM в начале файла (Блокнот): первая пара раньше записывалась как «\ufeffКанон» и не срабатывала
    personal = tmp_path / "glossary.txt"
    personal.write_bytes(b"\xef\xbb\xbf\xd0\x9a\xd1\x83\xd0\xb1\xd0\xb5\xd1\x80\t\xd0\xba\xd1\x83\xd0\xb1\xd0\xb5\xd1\x80\xd0\xbd\xd0\xb5\xd1\x82\xd0\xb5\xd1\x81\n")
    monkeypatch.setattr(glossary, "PERSONAL_FILE", personal)
    assert glossary.correct("в кубернетесе упал") == "в Кубер упал"


def test_correct_survives_none_text():
    # None вместо текста: пустая строка, а не AttributeError
    assert glossary.correct(None) == ""


def test_suggest_survives_garbage_lines():
    # None вместо строк/внутри — пустой список подсказок, а не TypeError
    assert glossary.suggest(None) == []
    assert glossary.suggest([None, 123, "текст"]) == []


def test_known_forms_survives_garbage_names():
    # имена числом/None: пустая основа, а не TypeError на переборе
    from govorilka import lexicon

    assert lexicon.known_forms(None) == {}
    assert lexicon.known_forms(123) == {}
    assert lexicon.known_forms([None, "Аня"]) == {"ан": "Аня"}


def test_terms_and_pairs_survive_garbage():
    # текст/строки мусором: пустой результат, а не AttributeError на replace/strip
    assert glossary.terms(None) == []
    assert glossary.terms(123) == []
    assert glossary.suggest(123) == []
    assert glossary.learn(123) == []
    assert glossary.add_pair(None, "x") is False
    assert glossary.add_pair("x", None) is False
    assert glossary.remove_pair(123) is False


def test_read_pairs_survives_garbage_path(tmp_path):
    # путь мусором: пустой список; строковый путь читается как Path
    from govorilka.glossary import _read_pairs

    assert _read_pairs(None) == []
    assert _read_pairs(123) == []
    path = tmp_path / "g.tsv"
    path.write_text("канон\tвариант\n", encoding="utf-8")
    pairs = _read_pairs(str(path))
    assert len(pairs) == 1 and pairs[0][0] == "канон"


# ─── обучение на правках человека (волна 3, Q6) ───


def _fixes_files(tmp_path, monkeypatch):
    monkeypatch.setattr(glossary, "PERSONAL_FILE", tmp_path / "glossary.txt")
    monkeypatch.setattr(glossary, "FIXES_FILE", tmp_path / "word_fixes.json")


def test_remember_fix_learns_on_second_identical_fix(tmp_path, monkeypatch):
    _fixes_files(tmp_path, monkeypatch)
    assert glossary.remember_fix("кубернетис", "Kubernetes") is False  # впервые — только счётчик
    assert glossary.personal_pairs() == []
    assert glossary.remember_fix("кубернетис", "Kubernetes") is True  # второй раз — пара в словаре
    assert glossary.personal_pairs() == [("кубернетис", "Kubernetes")]
    assert glossary.fix_suggestion("кубернетис") == "Kubernetes"  # теперь уже из словаря


def test_remember_fix_changed_mind_resets_count(tmp_path, monkeypatch):
    _fixes_files(tmp_path, monkeypatch)
    glossary.remember_fix("кубернетис", "Kubernetes")
    assert glossary.remember_fix("кубернетис", "Kubernetis") is False  # другой вариант — счёт с нуля
    assert glossary.remember_fix("кубернетис", "Kubernetis") is True
    assert glossary.personal_pairs() == [("кубернетис", "Kubernetis")]


def test_remember_fix_survives_garbage(tmp_path, monkeypatch):
    _fixes_files(tmp_path, monkeypatch)
    for heard, fixed in [(None, "x"), ("x", None), (123, "y"), ("", "x"), ("слово", "слово"), ("СЛОВО", "слово")]:
        assert glossary.remember_fix(heard, fixed) is False
    assert glossary.personal_pairs() == []
    (tmp_path / "word_fixes.json").write_text("{битый json", encoding="utf-8")
    assert glossary.remember_fix("кубернетис", "Kubernetes") is False  # битый счётчик — заново с единицы
    assert glossary.fix_suggestion(None) is None


def test_fix_suggestion_uses_remembered_fix_before_learning(tmp_path, monkeypatch):
    _fixes_files(tmp_path, monkeypatch)
    glossary.remember_fix("кубернетис", "Kubernetes")  # один раз — ещё не словарь
    assert glossary.fix_suggestion("Кубернетис") == "Kubernetes"  # вход с заглавной — ключ тот же (norm)
    assert glossary.fix_suggestion("незнакомоеслово") is None


def test_fix_pairs_extracts_replacements_only():
    assert glossary.fix_pairs("Олга придёт в понедельник", "Ольга придёт в понедельник") == [("Олга", "Ольга")]
    assert glossary.fix_pairs("кубернетис и джира", "Kubernetes и Jira") == [("кубернетис", "Kubernetes"), ("джира", "Jira")]
    assert glossary.fix_pairs("раз два", "раз два три") == []  # вставка без пары не учит
    assert glossary.fix_pairs("раз два три", "раз два") == []  # удаление — тоже
    assert glossary.fix_pairs("текст тот же", "текст тот же") == []
    assert glossary.fix_pairs(None, "текст") == [] and glossary.fix_pairs(123, None) == []
