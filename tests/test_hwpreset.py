"""Авто-пресет железа (волна 0 шаг 2): слабый компьютер — лёгкая int8-модель."""

from govorilka.hwpreset import light_model_for, weak_machine

FULL = "gigaam-v3-e2e-rnnt"


def test_weak_machine_uses_screenrecording_thresholds():
    # та же граница, что у авто-пресета записи экрана (FR-5): ядер ≤ 4 или памяти < 8 ГБ
    assert weak_machine(2, 4.0) is True
    assert weak_machine(4, 32.0) is True
    assert weak_machine(16, 4.0) is True
    assert weak_machine(6, 8.0) is False  # средний — не слабый
    assert weak_machine(16, 32.0) is False


def test_weak_machine_unknown_hardware_is_not_weak():
    # не узнали — не понижаем молча: умолчание приложения как есть
    assert weak_machine(None, None) is False
    assert weak_machine(0, 0) is False
    assert weak_machine("мусор", "x") is False
    assert weak_machine([], {}) is False


def test_light_model_for_weak_machine_is_int8_of_current():
    assert light_model_for(2, 4.0, FULL) == FULL + "@int8"
    assert light_model_for(4, 32.0, "gigaam-v3-e2e-ctc") == "gigaam-v3-e2e-ctc@int8"


def test_light_model_not_offered_on_strong_or_unknown():
    assert light_model_for(16, 32.0, FULL) is None
    assert light_model_for(6, 8.0, FULL) is None  # средний пресет экрана — модель не режем
    assert light_model_for(None, None, FULL) is None


def test_light_model_never_touches_int8_or_custom_models():
    assert light_model_for(2, 4.0, FULL + "@int8") is None  # уже лёгкая
    assert light_model_for(2, 4.0, "hf:owner/repo") is None  # своя модель с HF — выбор человека
    assert light_model_for(2, 4.0, "hf:owner/repo@int8") is None
    assert light_model_for(2, 4.0, "dir:auto:C:/models/x") is None  # своя папка — не трогаем


def test_light_model_garbage_in_no_crash():
    assert light_model_for(2, 4.0, None) is None
    assert light_model_for(2, 4.0, "") is None
    assert light_model_for(2, 4.0, 123) is None
    assert light_model_for(None, "x", FULL) is None
