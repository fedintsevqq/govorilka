"""Главы длинных файлов (волна 3, Q5): нарезка расшифровки на разделы по темам."""

from govorilka.chapters import boundaries
from govorilka.transcript import Utterance


def _utt(start: float, text: str) -> Utterance:
    return Utterance("Лектор", start, text, start + 20, "file", "Лектор")


def _segment(start: float, topic: str, count: int = 10, step: float = 30.0) -> list[Utterance]:
    lines = [
        f"{topic} начинается с базовой идеи номер один и примера",
        f"продолжаем про {topic}: второй пример и важные детали",
        f"ещё деталь про {topic} и связь с первым примером",
        f"разбираем {topic} глубже, отвечаем на вопросы слушателей",
    ]
    return [_utt(start + i * step, lines[i % len(lines)]) for i in range(count)]


def _long_two_topics() -> list[Utterance]:
    out: list[Utterance] = []
    out += _segment(0, "квантовые компьютеры и кубиты")
    out += _segment(300, "фотосинтез растения и хлорофилл")
    out += _segment(600, "приготовление супа и овощи для бульона")
    out += _segment(900, "история мореплавания и парусные корабли")
    out += _segment(1200, "воспитание щенка и первые команды")
    return out


def test_short_recording_has_no_chapters():
    assert boundaries(_segment(0, "короткая тема", count=10)) == ()  # 300 секунд — не длинный файл


def test_long_recording_splits_on_topic_shifts():
    chapters = boundaries(_long_two_topics())
    assert [chapter.start for chapter in chapters] == [0.0, 300.0, 600.0, 900.0, 1200.0]
    assert "квантовые" in chapters[0].title.lower()
    assert "фотосинтез" in chapters[1].title.lower()
    assert "супа" in chapters[2].title.lower()


def test_silence_gap_starts_a_chapter():
    out: list[Utterance] = []
    # одна тема с самого начала до конца, но после 240-й секунды — пауза в полторы минуты
    for i in range(9):  # 0..240 каждые 30 секунд
        out.append(_utt(i * 30.0, "разбираем одну и ту же тему подробно и с примерами"))
    for i in range(30):  # с 330 до 1200 — та же тема после паузы
        out.append(_utt(330.0 + i * 30.0, "продолжаем ту же самую тему с новыми примерами"))
    chapters = boundaries(out)
    assert chapters[0].start == 0.0
    assert chapters[1].start == 330.0


def test_very_long_chapter_is_split_anyway():
    # тема не меняется вовсе, но главу длиннее MAX не держим: принудительная нарезка по времени
    out = [_utt(i * 30.0, "одна и та же тема повторяется снова и снова с примерами") for i in range(52)]
    chapters = boundaries(out)
    assert [chapter.start for chapter in chapters] == [0.0, 780.0]


def test_chapter_title_comes_from_first_substantial_line():
    out = [_utt(0.0, "Ну,")]
    out += [_utt(30.0 + i * 30.0, "введение в теорию вероятностей и случайные величины") for i in range(3)]
    out += _segment(400, "фотосинтез растения и хлорофилл")
    out += _segment(700, "приготовление супа и овощи для бульона")
    out += _segment(1000, "история мореплавания и парусные корабли")
    chapters = boundaries(out)
    assert chapters[0].title.startswith("Введение в теорию вероятностей")


def test_boundaries_survive_garbage():
    assert boundaries(None) == ()
    assert boundaries("текст вместо списка") == ()
    assert boundaries([None, 123, object(), {"start": 5}]) == ()
    assert boundaries([]) == ()
