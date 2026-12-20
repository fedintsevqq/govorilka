"""Чистка текста: запинки, слова-паразиты, цифры, даты, заглавные."""

from govorilka import textclean


def test_fillers_and_hesitations_are_removed():
    assert textclean.remove_fillers("э-э, ну мы как бы запустим, короче, в марте") == "мы запустим, в марте"
    assert textclean.remove_fillers("м-м, давайте посмотрим") == "давайте посмотрим"
    assert textclean.remove_fillers("хм. интересно") == "интересно"


def test_meaningful_words_are_not_removed():
    assert textclean.remove_fillers("значит, это важно") == "значит, это важно"
    assert textclean.remove_fillers("вообще не работает") == "вообще не работает"
    assert textclean.remove_fillers("вот это работает") == "вот это работает"


def test_number_words_become_digits():
    assert textclean.numbers("сто двадцать три участника") == "123 участника"
    assert textclean.numbers("две тысячи двадцать шесть заявок") == "2026 заявок"
    assert textclean.numbers("пять процентов") == "5%"
    assert textclean.numbers("сорок два процента") == "42%"


def test_years_are_left_in_words():
    assert textclean.numbers("две тысячи двадцать шестой год") == "две тысячи двадцать шестой год"


def test_separate_numbers_are_counted_separately():
    assert textclean.numbers("двадцать, три") == "20, 3"


def test_fraction_phrases_become_one_number():
    assert textclean.numbers("два с половиной миллиона") == "2500000"
    assert textclean.numbers("два с половиной") == "2,5"
    assert textclean.numbers("три с половиной дня") == "3,5 дня"
    assert textclean.numbers("сто с половиной тысяч") == "100500"
    assert textclean.numbers("разделить с половиной") == "разделить с половиной"


def test_mixed_fractions_become_one_number():
    assert textclean.numbers("две целых пять десятых") == "2,5"
    assert textclean.numbers("две целых пять сотых") == "2,05"
    assert textclean.numbers("два целых стакана") == "2 целых стакана"


def test_dates_become_numeric():
    assert textclean.dates("встреча двадцать третье марта") == "встреча 23 марта"
    assert textclean.dates("созвон третье марта") == "созвон 3 марта"
    assert textclean.dates("дедлайн двадцать шестого марта") == "дедлайн 26 марта"
    assert textclean.dates("23 марта уже прошло") == "23 марта уже прошло"


def test_sentences_start_with_capital():
    assert textclean.caps("привет. как дела?") == "Привет. Как дела?"
    assert textclean.caps("уже хорошо") == "Уже хорошо"


def test_clean_runs_everything_in_order():
    assert textclean.clean("э-э, ну мы запустим в двадцать третье марта, там пять процентов") == \
        "Мы запустим в 23 марта, там 5%"

def test_letter_abbreviations_keep_their_form():
    assert textclean.clean("он, т.е. Иван, пришёл") == "Он, т.е. Иван, пришёл"
    assert textclean.clean("стулья, столы и т.д.") == "Стулья, столы и т.д."
    assert textclean.clean("т.к. сроки горят") == "Т.к. сроки горят"
    assert textclean.remove_fillers("ну это т.е. самое") == "это т.е. самое"


def test_initials_are_capitalized_but_not_abbreviations():
    assert textclean.clean("а. с. пушкин") == "А. С. Пушкин"
