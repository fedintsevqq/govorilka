"""Встреча из разговора: дата и время в репликах находятся, мусор — нет."""

from datetime import date

from govorilka.meetings import find_meeting, hint_from_line

TODAY = date(2026, 12, 19)


def test_date_and_time_in_one_line_make_a_hint():
    hint = hint_from_line("Давайте созвонимся 24 декабря в 15:00", TODAY)
    assert hint is not None
    assert hint.date == "24.12.2026"  # год впереди — текущий
    assert hint.time == "15:00"
    assert "24 декабря" in hint.text


def test_spoken_date_is_understood_too():
    hint = hint_from_line("Встречаемся в двадцать четвёртое декабря в 15:00", TODAY)
    assert hint is not None and hint.date == "24.12.2026"


def test_date_already_past_moves_to_next_year():
    hint = hint_from_line("Собираемся 5 января в 10:00", TODAY)  # 5 января после 19 декабря — в следующем году
    assert hint is not None and hint.date == "05.01.2027"


def test_explicit_year_in_line_wins():
    hint = hint_from_line("Созвон 3 марта 2027 года в 11:30", TODAY)
    assert hint is not None and hint.date == "03.03.2027" and hint.time == "11:30"


def test_numeric_date_and_hours_forms():
    assert hint_from_line("Созвон 24.12.2026 в 15:00", TODAY).date == "24.12.2026"
    assert hint_from_line("Созвон 24.12 в 15:00", TODAY).date == "24.12.2026"
    hint = hint_from_line("Созвон 24.12 в 15 часов", TODAY)
    assert hint is not None and hint.time == "15:00"
    hint = hint_from_line("Созвон 24.12 в 15.30", TODAY)
    assert hint is not None and hint.time == "15:30"


def test_time_is_not_taken_from_a_date():
    # «24.12.2026» не должен разобраться как время 12:20
    assert hint_from_line("Созвон 24.12.2026", TODAY) is None
    assert hint_from_line("Созвон 24.12", TODAY) is None  # дата есть, времени нет
    assert hint_from_line("Созвон в 15:00", TODAY) is None  # время есть, даты нет


def test_impossible_dates_and_times_are_ignored():
    assert hint_from_line("Созвон 31 февраля в 15:00", TODAY) is None
    assert hint_from_line("Созвон 24 декабря в 25:00", TODAY) is None


def test_find_meeting_takes_the_last_mention():
    lines = [
        "Сначала думали о встрече 20 декабря в 10:00",
        "Нет, лучше 24 декабря в 15:00",
        "Тогда переносим обед",
    ]
    hint = find_meeting(lines, TODAY)
    assert hint is not None and hint.date == "24.12.2026" and hint.time == "15:00"


def test_no_hint_without_both_parts():
    assert find_meeting(["Привет", "Как дела?", "До завтра"], TODAY) is None


def test_explicit_past_date_is_not_proposed():
    # «была 5 мая 2025» — встречу в прошлом создавать нечего: предложение только о будущем
    assert hint_from_line("Встреча была 5 мая 2025 в 15:00, всё уже прошло", TODAY) is None
    assert hint_from_line("Созванивались 24.11.2026 в 10:00", TODAY) is None
    assert hint_from_line("В этом году встреча уже прошла: 3 марта 2026 в 11:30", TODAY) is None


def test_invalid_time_does_not_hide_valid_one_later_in_line():
    hint = hint_from_line("24 декабря в 25:00, затем в 15:00", TODAY)
    assert hint is not None and hint.time == "15:00"
    hint = hint_from_line("Созвон 24 декабря в 12:60, в 15:00", TODAY)
    assert hint is not None and hint.time == "15:00"


def test_dot_time_at_sentence_start_is_not_a_date():
    hint = hint_from_line("В 15.05 подтвердим встречу 24 декабря", TODAY)
    assert hint is not None and hint.date == "24.12.2026" and hint.time == "15:05"
    hint = hint_from_line("В 3.05 подтвердим встречу 24.12", TODAY)
    assert hint is not None and hint.date == "24.12.2026" and hint.time == "03:05"


def test_hours_with_day_part():
    assert hint_from_line("24 декабря в 5 часов вечера", TODAY).time == "17:00"
    assert hint_from_line("24 декабря в 3 часа дня", TODAY).time == "15:00"
    assert hint_from_line("24 декабря в 9 часов утра", TODAY).time == "09:00"
    assert hint_from_line("24 декабря в 12 часов дня", TODAY).time == "12:00"


def test_relative_days():
    assert hint_from_line("Созвонимся завтра в 15:00", TODAY).date == "20.12.2026"
    assert hint_from_line("Послезавтра в 10:00 обсудим", TODAY).date == "21.12.2026"
    assert hint_from_line("Сегодня в 18:00 — планёрка", TODAY).date == "19.12.2026"


def test_past_date_in_line_does_not_hide_a_future_one():
    hint = hint_from_line("Сначала было 5 мая 2025 в 15:00, а потом решили собраться 24 декабря в 12:00", TODAY)
    assert hint is not None and hint.date == "24.12.2026" and hint.time == "12:00"


def test_hours_spoken_as_words():
    # «в пять часов вечера» произносят словами — раньше такие встречи не предлагались
    assert hint_from_line("24 декабря в пять часов вечера", TODAY).time == "17:00"
    assert hint_from_line("24 декабря в семь вечера", TODAY).time == "19:00"
    assert hint_from_line("24 декабря в девять утра", TODAY).time == "09:00"


def test_noon_midnight_and_hour_of_day():
    assert hint_from_line("24 декабря в полдень", TODAY).time == "12:00"
    assert hint_from_line("24 декабря в полночь", TODAY).time == "00:00"
    assert hint_from_line("24 декабря в час дня", TODAY).time == "13:00"
    assert hint_from_line("24 декабря в час ночи", TODAY).time == "01:00"
    assert hint_from_line("24 декабря без пятнадцати час", TODAY).time == "12:45"


def test_colon_time_with_a_daypart_and_minutes_words():
    # «3:15 дня» — это 15:15, а не 03:15; минуты словами после «часа» тоже часть времени
    assert hint_from_line("Встреча в пятницу в 3:15 дня", TODAY).time == "15:15"
    assert hint_from_line("Встреча в пятницу в 3 часа 15 минут дня", TODAY).time == "15:15"
    assert hint_from_line("Встреча во вторник без четверти час", TODAY).time == "12:45"


def test_half_past_the_hour_and_spoken_clock():
    # «пол-одиннадцатого» — 10:30, «в половине десятого» — 9:30, «в три пятнадцать» — 3:15
    assert hint_from_line("Встреча в среду в пол-одиннадцатого", TODAY).time == "10:30"
    assert hint_from_line("Встреча в четверг в половине десятого", TODAY).time == "09:30"
    assert hint_from_line("Встреча в пятницу в три пятнадцать", TODAY).time == "03:15"


def test_weekday_words_make_a_date():
    # TODAY — суббота 19.12.2026: ближайший названный день недели, сегодня — если назван сегодня
    assert hint_from_line("Созвон в понедельник в 10:00", TODAY).date == "21.12.2026"
    assert hint_from_line("Встреча в пятницу в 15:00", TODAY).date == "25.12.2026"
    assert hint_from_line("Встреча в субботу в 12:00", TODAY).date == "19.12.2026"
    assert hint_from_line("Созвон в среду в 10:00", TODAY).date == "23.12.2026"


def test_past_and_recurring_weekdays_are_not_one_future_meeting():
    assert hint_from_line("В прошлую пятницу в 15:00 была встреча", TODAY) is None
    assert hint_from_line("Созваниваемся каждую пятницу в 15:00", TODAY) is None


def test_numeric_ordinal_day_suffixes():
    # «5-го января»: порядковое числительное с суффиксом — та же дата, что «5 января»
    assert hint_from_line("Встреча 5-го января в 10:00", TODAY).date == "05.01.2027"
    assert hint_from_line("Встреча 31-го декабря в 18:00", TODAY).date == "31.12.2026"
    assert hint_from_line("Встреча 1-е января в 10:00", TODAY).date == "01.01.2027"


def test_dash_time_and_bare_before_hour():
    assert hint_from_line("Встреча завтра в 10-00", TODAY).time == "10:00"
    # «без пятнадцати десять» — 9:45, разговорная форма без слова «час»
    assert hint_from_line("Встреча завтра без пятнадцати десять", TODAY).time == "09:45"
    assert hint_from_line("Встреча завтра без двадцати пяти пять", TODAY).time == "04:35"


def test_daypart_before_minutes():
    # «в 9 вечера 30 минут» — 21:30: часть дня относится к часу, а минуты идут после неё
    assert hint_from_line("Встреча завтра в 9 вечера 30 минут", TODAY).time == "21:30"
    assert hint_from_line("Встреча завтра в 7 вечера 5 минут", TODAY).time == "19:05"
    assert hint_from_line("Встреча завтра в 9 утра 15 минут", TODAY).time == "09:15"


def test_bare_hour_at_and_by_deadline():
    # голый час у конца фразы: «в десять» — 10:00, «к десяти» — к 10:00, «к семи вечера» — к 19:00
    assert hint_from_line("Встреча завтра в десять", TODAY).time == "10:00"
    assert hint_from_line("Встреча завтра в 10", TODAY).time == "10:00"
    assert hint_from_line("Встреча завтра к десяти", TODAY).time == "10:00"
    assert hint_from_line("Встреча завтра к семи вечера", TODAY).time == "19:00"
    # «в 5 человек» — не время: голый час без конца фразы не должен срабатывать
    assert hint_from_line("Встреча в 5 человек завтра в десять", TODAY).time == "10:00"


def test_half_hour_respects_daypart():
    # «в половине первого дня» — 12:30: полчаса без части дня давали 00:30
    assert hint_from_line("Встреча завтра в половине первого дня", TODAY).time == "12:30"
    assert hint_from_line("Встреча завтра в пол-одиннадцатого вечера", TODAY).time == "22:30"
    assert hint_from_line("Встреча завтра в половине двенадцатого ночи", TODAY).time == "23:30"


def test_quarter_hour_ordinals():
    # «четверть одиннадцатого» — 10:15, с частью дня — 12:15; раньше времени не было вовсе
    assert hint_from_line("Встреча завтра в четверти одиннадцатого", TODAY).time == "10:15"
    assert hint_from_line("Встреча завтра в четверти первого дня", TODAY).time == "12:15"


def test_glued_half_hour_forms():
    # склеенные «полпервого» распознаватель слышит без дефиса
    assert hint_from_line("Встреча завтра в полпервого", TODAY).time == "00:30"
    assert hint_from_line("Встреча завтра в полвторого дня", TODAY).time == "13:30"


def test_before_quarter_bare_hour():
    # «без четверти десять» — та же идиома, что «без пятнадцати десять» (9:45)
    assert hint_from_line("Встреча завтра без четверти десять", TODAY).time == "09:45"


def test_single_digit_minutes():
    # «в 7:5» — 07:05: одна цифра минут тоже время
    assert hint_from_line("Встреча завтра в 7:5", TODAY).time == "07:05"


def test_spoken_zero_minutes():
    # «в семь ноль пять» — 07:05, а не 07:00: минуты «ноль пять» после часов — это :05
    assert hint_from_line("Встреча завтра в семь ноль пять", TODAY).time == "07:05"


def test_hints_survive_garbage_inputs():
    # реплика/сегодня мусором: подсказки нет (или она посчитана от сегодняшней даты), а не падения
    assert hint_from_line(None) is None
    assert hint_from_line(123) is None
    assert find_meeting(None) is None
    assert find_meeting(123) is None
    assert find_meeting([None, 123]) is None
    hint = hint_from_line("Встреча завтра в 7", today="строка")
    assert hint is not None and hint.time == "07:00"
