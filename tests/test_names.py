from datetime import datetime

import pytest

from govorilka import lexicon
from govorilka.names import known_name, suggest_names
from govorilka.transcript import SOURCE_MARK, SOURCE_NOTE, Transcript, Utterance


def line(voice, start, text, source="system"):
    return Utterance(voice, start, text, start + 2, source, voice)


def test_self_introduction_names_the_speaker():
    items = [line("Собеседник 1", 0, "Всем привет, меня зовут Аня, я тимлид."), line("Собеседник 2", 3, "Это Олег, на связи.")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 1": "Аня", "Собеседник 2": "Олег"}


def test_address_names_the_one_who_answers_only_when_confirmed():
    once = [line("Я", 0, "Ира, что скажешь?", "mic"), line("Собеседник 3", 3, "Думаю, успеем.")]
    assert suggest_names(once, {"system"}, {}) == {}  # одно обращение — ещё догадка
    twice = once + [line("Я", 10, "Ира, а по срокам?", "mic"), line("Собеседник 3", 13, "До пятницы.")]
    assert suggest_names(twice, {"system"}, {}) == {"Собеседник 3": "Ира"}


def test_thanks_names_the_previous_speaker():
    items = [
        line("Собеседник 2", 0, "Я посмотрю логи."),
        line("Собеседник 1", 3, "Спасибо, Дима."),
        line("Собеседник 2", 6, "Сделаю отчёт."),
        line("Собеседник 1", 9, "Хорошо, Дима!"),
    ]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 2": "Дима"}


def test_thanks_looks_past_a_note_to_the_previous_speaker():
    # служебная пометка между репликами — не голос: раньше «спасибо» уезжало голосовому ярлыку «»
    items = [
        line("Собеседник 2", 0, "Я посмотрю логи."),
        Utterance("", 3, "Пауза", 3, SOURCE_NOTE),
        line("Собеседник 1", 4, "Спасибо, Дима."),
        line("Собеседник 2", 7, "Сделаю отчёт."),
        line("Собеседник 1", 10, "Хорошо, Дима!"),
    ]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 2": "Дима"}


def test_ordinary_words_are_not_names():
    items = [line("Собеседник 1", 0, "Это плохо, меня зовут на другой созвон."), line("Собеседник 1", 4, "Я рад, это важно.")]
    assert suggest_names(items, {"system"}, {}) == {}
    assert known_name("Алёна") == "Алёна" and known_name("алена") == "Алёна" and known_name("стол") is None


def test_user_names_and_taken_names_are_kept():
    items = [line("Собеседник 1", 0, "Меня зовут Аня."), line("Собеседник 2", 3, "А меня зовут Аня тоже.")]
    assert suggest_names(items, {"system"}, {"Собеседник 1": "Анна Петровна"}) == {"Собеседник 2": "Аня"}
    assert suggest_names(items, {"system"}, {"Собеседник 3": "Аня"}) == {}


def test_names_from_speech_are_not_treated_as_given_by_the_user():
    transcript = Transcript(datetime(2026, 1, 1), "т")
    transcript.add(line("Собеседник 1", 0, "Меня зовут Аня."))
    assert transcript.name_voices({"Собеседник 1": "Аня"}) == ["Аня"]
    assert transcript.utterances[0].speaker == "Аня" and transcript.user_named == set()
    transcript.rename_voice("Собеседник 1", "Анна")
    assert transcript.name_voices({"Собеседник 1": "Аня"}) == []  # пользователь поправил — догадка его не перебьёт


# ─── Лексикон: имена, которые распознавание слышит неточно ───


def test_misspelled_name_is_fixed_in_text():
    assert lexicon.correct("передай Олга файл", ["Ольга"]) == "передай Ольга файл"
    assert lexicon.correct("передай Олге файл", ["Ольга"]) == "передай Ольге файл"  # окончание сохраняется
    assert lexicon.correct("олга сказала", ["Ольга"]) == "ольга сказала"  # регистр текста бережётся


def test_name_word_forms_are_not_touched():
    assert lexicon.correct("передай Ольге файл", ["Ольга"]) == "передай Ольге файл"
    assert lexicon.correct("скажи, Ань", ["Аня"]) == "скажи, Ань"
    assert lexicon.correct("передай Ане", ["Аня"]) == "передай Ане"


def test_similar_words_and_nicknames_are_not_touched():
    assert lexicon.correct("привет, Света", ["Светлана"]) == "привет, Света"  # прозвище — не опечатка
    assert lexicon.correct("передай Маше", ["Марина"]) == "передай Маше"
    assert lexicon.correct("просто текст", []) == "просто текст"


def test_names_from_alias_words_are_known():
    assert lexicon.correct("передай Олга файл", ["Ольга Петрова"]) == "передай Ольга файл"  # из полного имени
    assert lexicon.correct("передай Олга файл", ["Я"]) == "передай Олга файл"  # короткие слова не имена


def test_transcript_add_fixes_misspelled_known_names():
    t = Transcript(datetime(2026, 12, 19), "Созвон")
    t.add(Utterance("Собеседник 1", 1, "Это Марина говорит", 2, "system", "v1"))
    t.rename_voice("v1", "Марина")
    t.add(Utterance("Собеседник 1", 3, "Марына, смотри сюда", 4, "system", "v1"))
    assert t.snapshot()[0][-1].text == "Марина, смотри сюда"

def test_greeting_names_the_one_who_answers():
    once = [line("Я", 0, "Привет, Дима!", "mic"), line("Собеседник 4", 3, "Привет, слушаю.")]
    assert suggest_names(once, {"system"}, {}) == {}  # одно приветствие — ещё догадка
    twice = once + [line("Я", 10, "Здравствуйте, Дима, по срокам вопрос.", "mic"), line("Собеседник 4", 13, "Да, слушаю.")]
    assert suggest_names(twice, {"system"}, {}) == {"Собеседник 4": "Дима"}


def test_a_mark_between_address_and_answer_does_not_hide_the_name():
    # «Аня, привет!» — [отметка] — ответ Ани: имя всё равно узнаётся
    items = [
        line("Я", 0, "Ира, что скажешь?", "mic"),
        Utterance("", 1, "Отметка", 1, SOURCE_MARK),
        line("Собеседник 3", 3, "Думаю, успеем."),
        line("Я", 10, "Ира, а по срокам?", "mic"),
        line("Собеседник 3", 13, "До пятницы."),
    ]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 3": "Ира"}


def test_address_with_exclamation_or_question_mark():
    # к человеку обращаются не только через запятую: «Андрей!», «Ольга?»
    twice = [
        line("Собеседник 1", 0, "Андрей!"), line("Собеседник 2", 3, "Да"),
        line("Собеседник 1", 6, "Андрей?"), line("Собеседник 2", 9, "Слушаю"),
    ]
    assert suggest_names(twice, {"system"}, {}) == {"Собеседник 2": "Андрей"}


def test_greeting_with_vsem_addresses_the_one_who_answers():
    twice = [
        line("Собеседник 1", 0, "Всем привет, Пётр"), line("Собеседник 2", 3, "Привет"),
        line("Собеседник 1", 6, "Всем привет, Пётр"), line("Собеседник 2", 9, "Слушаю"),
    ]
    assert suggest_names(twice, {"system"}, {}) == {"Собеседник 2": "Пётр"}


@pytest.mark.parametrize("text", [
    "я Олег",
    "привет, я Олег",
    "добрый день, я Олег, из команды",
    "доброе утро, я Олег из поддержки",
    "всем привет, я Олег",
    "доброе утро, это Олег",
])
def test_self_introduction_without_final_punctuation(text):
    # модель не всегда ставит точку в конце фразы, а приветствия бывают разными
    assert suggest_names([line("Собеседник 1", 0, text)], {"system"}, {}) == {"Собеседник 1": "Олег"}


def test_self_introduction_with_my_name_is_and_instrumental_case():
    # «Моё имя — Дмитрий», «меня зовут Олегом» и «Олегом зовут» — те же представления
    items = [
        line("Собеседник 1", 0, "Моё имя — Дмитрий, я тимлид."),
        line("Собеседник 2", 3, "А меня, кстати, Олегом зовут."),
        line("Собеседник 3", 6, "Меня зовут Анной."),
    ]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 1": "Дмитрий", "Собеседник 2": "Олег", "Собеседник 3": "Анна"}
    assert known_name("Олегом") == "Олег" and known_name("Игорем") == "Игорь" and known_name("Анны") == "Анна"
    assert known_name("домом") is None and known_name("новой") is None


def test_known_name_understands_diminutive_accusative():
    # «Таню», «Аню» — винительный падеж уменьшительных имён из словаря: настоящее имя, а не осечка
    assert known_name("Таню") == "Таня" and known_name("Аню") == "Аня" and known_name("Олю") == "Оля"
    assert known_name("ана") is None  # а вот «Ана» именем не является: это осечка на «Анна»


def test_self_introduction_ya_dash_and_govoritz():
    # «Я — Анна», «Говорит Анна» и «Здравствуйте! Я Анна» — те же представления
    assert suggest_names([line("Собеседник 1", 0, "Я — Анна, менеджер.")], {"system"}, {}) == {"Собеседник 1": "Анна"}
    assert suggest_names([line("Собеседник 1", 0, "Говорит Анна.")], {"system"}, {}) == {"Собеседник 1": "Анна"}
    assert suggest_names([line("Собеседник 1", 0, "Здравствуйте! Я Анна.")], {"system"}, {}) == {"Собеседник 1": "Анна"}


def test_self_introduction_after_privetstvuyu():
    assert suggest_names([line("Собеседник 1", 0, "Приветствую всех, я Анна.")], {"system"}, {}) == {"Собеседник 1": "Анна"}


def test_self_introduction_in_reversed_word_order():
    # «На связи Дмитрий» и «Иван с вами» — те же представления, что «Дмитрий, на связи» и «с вами Иван»
    items = [
        line("Собеседник 1", 0, "На связи Дмитрий, слушаю вас."),
        line("Собеседник 2", 3, "Иван с вами, здравствуйте."),
    ]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 1": "Дмитрий", "Собеседник 2": "Иван"}


def test_self_introduction_eto_ya_and_name_comma_role():
    # «Это я, Анна» и «Анна, менеджер по продажам» — представления себя, а не обращение к чужому
    items = [line("Собеседник 1", 0, "Это я, Анна")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 1": "Анна"}
    items = [line("Собеседник 2", 0, "Анна, менеджер по продажам")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 2": "Анна"}


def test_self_introduction_na_provode_bespokoit_and_posle_voprosa():
    # «Анна на проводе» и «беспокоит Анна» — самопредставления; «это» после вопроса — начало фразы
    items = [line("Собеседник 1", 0, "Анна на проводе")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 1": "Анна"}
    items = [line("Собеседник 2", 0, "Вас беспокоит Анна")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 2": "Анна"}
    items = [line("Собеседник 3", 0, "Меня слышно? Это Анна")]
    assert suggest_names(items, {"system"}, {}) == {"Собеседник 3": "Анна"}


def test_known_name_survives_non_string():
    # None/число вместо слова — не имя, а не AttributeError на lower
    assert known_name(None) is None
    assert known_name(123) is None


def test_lexicon_survives_non_string_input():
    from govorilka import lexicon

    # None/число вместо слова или текста — как раньше у соседних модулей: тихо, без падений
    assert lexicon.distance_one(None, "а") is False
    assert lexicon.distance_one("а", 1) is False
    assert lexicon.correct(None, ["Анна"]) == ""


def test_assign_and_suggest_survive_garbage_inputs():
    # участники/голоса мусором: пустой результат, а не AttributeError посреди подписи реплик
    from govorilka import names

    assert names.assign_participants([], set(), None, []) == {}
    assert names.assign_participants(None, None, None, None) == {}
    assert names.assign_participants([], set(), {}, None) == {}
    assert names.assign_participants([], set(), {}, [123, "Аня"]) == {}
    assert names.assign_participants([object()], set(), {}, ["Аня"]) == {}
    assert names.suggest_names(None, None, None) == {}
    assert names.suggest_names([object()], None, None) == {}
