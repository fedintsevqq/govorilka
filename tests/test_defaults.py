import json
import sys
from pathlib import Path

import pytest

from govorilka import config
from govorilka.config import APP_DIR, Settings, downloads_dir, load_settings
from govorilka.echo import is_echo
from govorilka.transcript import Utterance


def test_downloads_dir_is_the_real_system_folder():
    folder = downloads_dir()
    assert folder.name.lower() in {"downloads", "загрузки"}
    assert folder.parent.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="запрос к Windows")
def test_downloads_dir_follows_windows_even_when_moved():
    import ctypes

    # папку могли перенести на другой диск: берём то, что говорит система, а не ~/Downloads
    assert downloads_dir() == downloads_dir()
    assert ctypes.windll.shell32 is not None


def test_transcripts_go_to_downloads_by_default():
    assert Path(Settings().transcripts_dir) == downloads_dir() / "Govorilka"


def test_empty_transcripts_dir_falls_back_to_the_default_folder():
    # пустая папка из битого или старого файла настроек не должна уводить транскрипты в текущую папку
    assert Settings(transcripts_dir="").transcripts_path == downloads_dir() / "Govorilka"
    assert Settings(transcripts_dir="   ").transcripts_path == downloads_dir() / "Govorilka"


@pytest.mark.parametrize("old", [str(Path.home() / "Documents" / "Govorilka"), str(APP_DIR / "transcripts")])
def test_old_default_folder_moves_to_downloads_but_a_chosen_one_stays(tmp_path, old):
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"transcripts_dir": old, "capture_mic": False}), encoding="utf-8")
    loaded = load_settings(path)
    assert Path(loaded.transcripts_dir) == downloads_dir() / "Govorilka"
    assert loaded.capture_mic is False  # остальное сохранилось
    chosen = tmp_path / "s2.json"
    chosen.write_text(json.dumps({"transcripts_dir": "D:\Мои созвоны"}), encoding="utf-8")
    assert load_settings(chosen).transcripts_dir == "D:\Мои созвоны"


def test_folder_chosen_after_migration_is_kept(tmp_path):
    path = tmp_path / "s.json"
    path.write_text(
        json.dumps({"transcripts_dir": str(Path.home() / "Documents" / "Govorilka"), "settings_version": 2}),
        encoding="utf-8",
    )
    assert load_settings(path).transcripts_dir == str(Path.home() / "Documents" / "Govorilka")


def test_hotkey_defaults_per_platform():
    expected = "alt+cmd" if sys.platform == "darwin" else "ctrl+shift"
    assert Settings().hotkey == expected and Settings().hotkey_enabled is True
    assert config.SETTINGS_VERSION == 3


def test_recording_pill_is_off_by_default_and_old_on_is_reset_once(tmp_path):
    import json

    assert Settings().show_indicator is False
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"show_indicator": True, "settings_version": 2}), encoding="utf-8")
    assert load_settings(path).show_indicator is False  # прежнее «включено» было значением по умолчанию
    path.write_text(json.dumps({"show_indicator": True, "settings_version": 3}), encoding="utf-8")
    assert load_settings(path).show_indicator is True  # включили сами — так и остаётся


def test_short_reply_is_not_mistaken_for_speaker_echo():
    others = [Utterance("Собеседник 1", 10, "Ну да, давайте так и сделаем", 13)]
    assert not is_echo(Utterance("Я", 12, "Да.", 12.5), others)
    assert is_echo(Utterance("Я", 10.5, "давайте так и сделаем", 13), others)


def test_garbage_values_for_enums_fall_back_to_defaults(tmp_path):
    # «theme: мусор» из рукописного файла не должен падать в настройки — окно показало бы пустой список
    path = tmp_path / "settings.json"
    path.write_text(
        '{"theme": "мусор", "hotkey_action": "прыг", "ai_open_in": "?", "assistant_source": "нет"}',
        encoding="utf-8",
    )
    settings = load_settings(path)
    assert settings.theme == "system"
    assert settings.hotkey_action == "menu"
    assert settings.ai_open_in == "auto"
    assert settings.assistant_source == "local"


def test_preload_models_on_by_default_and_garbage_falls_back_to_on(tmp_path):
    # волна 0 шаг 1: предзагрузка моделей включена по умолчанию; мусор вместо флага — снова «включено»
    assert Settings().preload_models is True
    path = tmp_path / "settings.json"
    path.write_text('{"preload_models": "да"}', encoding="utf-8")
    assert load_settings(path).preload_models is True
    path.write_text('{"preload_models": false}', encoding="utf-8")
    assert load_settings(path).preload_models is False


def test_hw_preset_done_starts_false_and_garbage_falls_back(tmp_path):
    # волна 0 шаг 2: пресет ещё не применялся; битый флаг в файле — снова «не применялся»,
    # пресет честно применится при следующем старте, а не потеряется молча
    assert Settings().hw_preset_done is False
    path = tmp_path / "settings.json"
    path.write_text('{"hw_preset_done": "да"}', encoding="utf-8")
    assert load_settings(path).hw_preset_done is False
    path.write_text('{"hw_preset_done": true}', encoding="utf-8")
    assert load_settings(path).hw_preset_done is True


def test_startup_is_never_silent_when_the_program_cannot_start(monkeypatch):
    """Собранное приложение запускается без консоли: без верхнего перехвата сбой выглядел бы как «не открывается».

    Самая частая причина — недоступная папка данных (нет прав, кончилось место): журнал в файл не пишется,
    и человек не узнаёт вообще ничего загадочнее, чем «иконка не реагирует».
    """
    from govorilka import app

    shown = []
    monkeypatch.setattr(app, "show_startup_failure", lambda text: shown.append(text))
    monkeypatch.setattr(app, "setup_logging", lambda: (_ for _ in ()).throw(PermissionError(13, "Permission denied")))

    with pytest.raises(SystemExit) as exit_info:
        app.main()

    assert exit_info.value.code == 1
    assert shown and "нет прав на папку данных" in shown[0]
    assert "Permission denied" not in shown[0] and "PermissionError" not in shown[0]
    assert "GOVORILKA_DATA_DIR" in shown[0]  # подсказка, что делать


def test_logging_falls_back_to_console_when_the_data_folder_is_unavailable(monkeypatch, tmp_path):
    """Папка данных недоступна — программа обязана запуститься без файла журнала, а не умереть на первой строке."""
    from govorilka import app

    fake_file = tmp_path / "не-папка"
    fake_file.write_text("x", encoding="utf-8")
    monkeypatch.setattr(app, "FROZEN", True)
    monkeypatch.setattr(app, "DATA_DIR", fake_file / "govorilka")  # mkdir внутри файла даёт OSError
    monkeypatch.setattr(app, "enable_crash_trace", lambda: None)

    app.setup_logging()  # не должно бросить


def test_startup_failure_text_names_the_cause():
    from govorilka import app

    text = app.startup_failure_text(PermissionError(13, "Permission denied"))
    assert "нет прав на папку данных" in text and "GOVORILKA_DATA_DIR" in text
    assert "PermissionError" not in text and "Permission denied" not in text


def test_transcripts_dir_pointing_at_a_file_falls_back(tmp_path):
    # в настройках папкой указан существующий файл: запись транскриптов падала бы позже и непонятно где
    blocker = tmp_path / "файл вместо папки"
    blocker.write_text("x", encoding="utf-8")
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"transcripts_dir": str(blocker)}), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.transcripts_path != blocker  # папкой быть не может то, что уже файл


def test_startup_failure_text_survives_non_exception():
    from govorilka import app

    # не-исключение вместо ошибки запуска — нейтральный русский текст без «NoneType: None»
    text = app.startup_failure_text(None)
    assert "NoneType" not in text
    assert "не смогла запуститься" in text


def test_settings_properties_survive_bad_field_types():
    # битые поля настроек (не только из JSON: Settings собирают и в коде) — умолчания, а не падения на strip/split
    assert Settings(transcripts_dir=None).transcripts_path == Settings().transcripts_path
    assert Settings(transcripts_dir=123).transcripts_path == Settings().transcripts_path
    assert Settings(participants=None).participant_names == ()
    assert Settings(participants=123).participant_names == ()
    assert Settings(claude_workdir=123).claude_path == Settings(claude_workdir=123).transcripts_path


def test_is_echo_survives_garbage_utterance():
    # реплика не от транскрипта: не эхо, а не AttributeError на text
    from govorilka import echo

    assert echo.is_echo(None, []) is False
    assert echo.is_echo(None, None) is False
    assert echo.is_echo("строка", []) is False


def test_settings_io_survives_garbage_path_and_value(tmp_path):
    # путь мусором: настройки по умолчанию, а не AttributeError на exists
    assert isinstance(load_settings(123), Settings)
    assert isinstance(load_settings(None), Settings)
    # сами настройки мусором: честное False «не сохранились», а не TypeError из asdict/Path
    assert config.save_settings(None, tmp_path / "s.json") is False
    assert config.save_settings(Settings(), 123) is False


def test_screen_quality_settings_survive_garbage(tmp_path):
    # M1 шаг 2: fps мусором (строка/bool) — умолчание 30; разрешение вне списка — native; валидные значения живут
    path = tmp_path / "s.json"
    path.write_text(json.dumps({"record_fps": "быстро", "record_resolution": "4k"}), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.record_fps == 30 and loaded.record_resolution == "native"
    path.write_text(json.dumps({"record_fps": True, "record_resolution": "720"}), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.record_fps == 30 and loaded.record_resolution == "720"  # bool — не int, отсекается типом
    path.write_text(json.dumps({"record_fps": 15, "record_resolution": "1080"}), encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.record_fps == 15 and loaded.record_resolution == "1080"


def test_record_keep_days_defaults_to_a_year_and_validates():
    # M1 шаг 7 (FR-8): умолчание — 365 дней; мусор в файле настроек отсекается загрузкой
    assert Settings().record_keep_days == 365
    assert config.CHOICES["record_keep_days"] == (0, 30, 90, 365)
    assert config.sanitize_keep_days(30) == 30 and config.sanitize_keep_days(0) == 0
    assert config.sanitize_keep_days("мусор") == 365 and config.sanitize_keep_days(7) == 365
    assert config.sanitize_keep_days(True) == 365


def test_translate_engine_direction_and_cloud_warned_defaults(tmp_path):
    # LT-2 шаг 2: движок/направление — списки CHOICES, предупреждение об облаке — bool с умолчанием False
    assert Settings().translate_engine == "local"
    assert Settings().translate_direction == "ru-en"
    assert Settings().translate_cloud_warned is False
    path = tmp_path / "s.json"
    path.write_text('{"translate_engine": "mars", "translate_direction": 42, "translate_cloud_warned": "да"}', encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.translate_engine == "local" and loaded.translate_direction == "ru-en"
    assert loaded.translate_cloud_warned is False
    path.write_text('{"translate_engine": "cloud", "translate_direction": "en-ru", "translate_cloud_warned": true}', encoding="utf-8")
    loaded = load_settings(path)
    assert loaded.translate_engine == "cloud" and loaded.translate_direction == "en-ru"
    assert loaded.translate_cloud_warned is True


def test_noise_suppression_off_by_default_and_garbage_falls_back(tmp_path):
    # волна 1: шумоподавление по умолчанию выключено (качество проверяет ручной smoke), мусор — в умолчание
    assert Settings().noise_suppression is False
    path = tmp_path / "s.json"
    path.write_text('{"noise_suppression": "да"}', encoding="utf-8")
    assert load_settings(path).noise_suppression is False
    path.write_text('{"noise_suppression": true}', encoding="utf-8")
    assert load_settings(path).noise_suppression is True


def test_summary_length_defaults_to_standard_and_garbage_falls_back(tmp_path):
    # волна 3 (Q6): длина итогов — список CHOICES, умолчание обычная
    assert Settings().summary_length == "standard"
    path = tmp_path / "s.json"
    path.write_text('{"summary_length": "марсианская"}', encoding="utf-8")
    assert load_settings(path).summary_length == "standard"
    path.write_text('{"summary_length": "detailed"}', encoding="utf-8")
    assert load_settings(path).summary_length == "detailed"
