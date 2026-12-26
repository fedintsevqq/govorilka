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


def test_repeating_thirds_are_rounded_not_printed_as_float():
    assert textclean.numbers("два с третью литра") == "2,333 литра"
    assert textclean.numbers("один с третью") == "1,333"
    assert textclean.numbers("два с двумя третями") == "2,667"
    assert textclean.numbers("двадцать три с третью процента") == "23,333%"


def test_mixed_fractions_become_one_number():
    assert textclean.numbers("две целых пять десятых") == "2,5"
    assert textclean.numbers("две целых пять сотых") == "2,05"
    assert textclean.numbers("два целых стакана") == "2 целых стакана"


def test_standalone_fractions_and_oblique_number_cases_become_digits():
    assert textclean.numbers("пять десятых") == "0,5"
    assert textclean.numbers("три сотых") == "0,03"
    assert textclean.numbers("от двух до пяти") == "от 2 до 5"
    assert textclean.numbers("к двум часам") == "к 2 часам"
    assert textclean.numbers("полутора часов") == "1,5 часов"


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


def test_one_word_abbreviations_do_not_capitalize_the_next_word():
    # «см. приложение» — продолжение предложения, а не новое: заглавная тут ошибка
    assert textclean.clean("см. приложение") == "См. приложение"
    assert textclean.clean("рис. 3 и табл. 2 в конце") == "Рис. 3 и табл. 2 в конце"
    assert textclean.clean("закончили рано. домой") == "Закончили рано. Домой"  # настоящая точка — конец предложения


def test_billions_are_converted_like_millions():
    assert textclean.numbers("миллиард") == "1000000000"
    assert textclean.numbers("три миллиарда рублей") == "3000000000 рублей"
    assert textclean.numbers("полтора миллиарда") == "1500000000"


def test_single_letter_abbreviations_are_not_sentence_ends():
    # «т.», «д.», «н.» — сокращения, после их точек предложения не начинается
    assert textclean.caps("и т. д. потом") == "И т. д. потом"
    assert textclean.caps("до н. э.") == "До н. э."
    assert textclean.caps("см. рис. 2") == "См. рис. 2"  # прежние сокращения тоже целы


def test_noise_sounds_inside_abbreviations_stay():
    # «э» — запинка, но в «н. э.» это часть сокращения: удалять её нельзя
    assert textclean.clean("до н. э.") == "До н. э."
    assert textclean.remove_fillers("э-э, давай") == "давай"  # настоящие запинки уходят


def test_abbreviations_after_numbers_and_address_abbreviations():
    # «г.», «ч.», «т.» после цифры — единицы измерения и годы, а не концы предложений
    assert textclean.clean("в 1999 г. родился") == "В 1999 г. родился"
    assert textclean.clean("1 ч. назад") == "1 ч. назад"
    assert textclean.clean("5 т. угля") == "5 т. угля"
    # адресные сокращения не начинают предложение
    assert textclean.clean("жил на пер. толстого") == "Жил на пер. толстого"
    assert textclean.clean("сокр. говоря") == "Сокр. говоря"
    assert textclean.clean("20 коп. тогда") == "20 коп. тогда"
    # «кв. м» — квадратный метр: «м» не запинка и не пропадает
    assert textclean.clean("кв. м площадью") == "Кв. м площадью"
    # инициалы по-прежнему требуют заглавной после точек
    assert textclean.clean("а. г. пушкин") == "А. Г. Пушкин"


def test_spoken_time_is_not_added_up():
    # «пятнадцать тридцать» — это названное время 15:30, а не 45
    assert textclean.numbers("в пятнадцать тридцать") == "в 15 30"
    assert textclean.numbers("пять тридцать") == "5 30"
    assert textclean.numbers("десять двадцать") == "10 20"


def test_cardinal_before_ordinal_like_word_still_counts():
    # «тридцать», «пять» — количественные, хотя начинаются как порядковые «тридцатый», «пятый»
    assert textclean.numbers("двадцать пять") == "25"
    assert textclean.numbers("сто двадцать три") == "123"
    assert textclean.numbers("двадцать шестой год") == "двадцать шестой год"  # год остаётся словами


def test_numbers_keep_leading_and_repeated_zeros():
    # «ноль пять» — код 05, а не число 5: ведущие и повторные нули не теряются
    assert textclean.numbers("ноль пять") == "0 5"
    assert textclean.numbers("ноль ноль") == "0 0"
    assert textclean.numbers("десять ноль ноль") == "10 0 0"
    assert textclean.numbers("один ноль") == "1 0"


def test_numbers_million_of_millions_multiplies():
    # «один миллион миллионов» — 10^12, а не 2 000 000 (миллионы перемножаются)
    assert textclean.numbers("один миллион миллионов") == "1000000000000"


def test_caps_after_opening_quote_and_dash():
    # начало реплики после ««» и «—» — заглавная: ««привет» мир», «— привет, сказал он»
    assert textclean.caps("«привет» мир") == "«Привет» мир"
    assert textclean.caps("— привет, сказал он") == "— Привет, сказал он"
    assert textclean.clean("— привет, сказал он") == "— Привет, сказал он"


def test_clean_tidy_numbers_dates_survive_none():
    # None вместо текста раньше ронял чистку TypeError-ом в глубине (Transcript.add падал на пустой реплике)
    assert textclean.clean(None) == ""
    assert textclean.tidy(None) == ""
    assert textclean.numbers(None) == ""
    assert textclean.dates(None) == ""
    assert textclean.remove_fillers(None) == ""
    assert textclean.caps(123) == ""
