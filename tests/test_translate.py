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


def test_parse_catalog_validates_entry():
    # LT-1 шаг 4: запись каталога модели перевода — только https с GitHub и честный SHA-256
    from govorilka.translate import parse_catalog

    good = {"urls": ["https://github.com/x/y/releases/download/v1/b.zip"], "sha256": "a" * 64}
    assert parse_catalog(good) == good
    assert parse_catalog(None) is None
    assert parse_catalog({}) is None
    assert parse_catalog("мусор") is None
    assert parse_catalog({"urls": [], "sha256": "a" * 64}) is None
    assert parse_catalog({"urls": ["http://insecure/x.zip"], "sha256": "a" * 64}) is None
    assert parse_catalog({"urls": ["https://example.com/x.zip"], "sha256": "a" * 64}) is None
    assert parse_catalog({"urls": ["https://github.com/x/y.zip"], "sha256": "zz"}) is None


def _bundle_zip(tmp_path, files):
    import zipfile

    src = tmp_path / "src"
    src.mkdir(exist_ok=True)
    for name, data in files.items():
        (src / name).write_bytes(data)
    archive = tmp_path / "bundle.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        for name in files:
            zf.write(src / name, name)
    return archive


def test_install_bundle_roundtrip_and_sha_guard(tmp_path):
    # LT-1 шаг 4: бандл распаковывается в каталог моделей; неверный SHA — отказ, файлы не трогаем
    import hashlib

    from govorilka.translate import install_bundle

    archive = _bundle_zip(tmp_path, {"model.onnx": b"onnx-bytes", "tokenizer.model": b"spiece"})
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    dest = tmp_path / "translation-ru-en"
    assert install_bundle(archive, dest, sha) == dest
    assert (dest / "model.onnx").read_bytes() == b"onnx-bytes"
    LocalTranslator(dest)  # бандл на месте: конструктор не ругается

    with pytest.raises(TranslateError, match="контрольн"):
        install_bundle(archive, tmp_path / "другой", "0" * 64)
    assert not (tmp_path / "другой" / "model.onnx").exists()


def test_install_bundle_rejects_traversal(tmp_path):
    # архив с выходом наружу (../) отклоняется целиком: ни одного файла вне места назначения
    import hashlib
    import zipfile

    from govorilka.translate import install_bundle

    archive = tmp_path / "evil.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("../evil.txt", "x")
        zf.writestr("translation-ru-en/model.onnx", b"x")
        zf.writestr("translation-ru-en/tokenizer.model", b"y")
    sha = hashlib.sha256(archive.read_bytes()).hexdigest()
    with pytest.raises(TranslateError):
        install_bundle(archive, tmp_path / "dest", sha)
    assert not (tmp_path / "evil.txt").exists()


# ---------- LT-2 шаг 1: облачный движок перевода ----------


class _RecordingChat:
    """Фейковый чат провайдера: запоминает запрос, отвечает заготовленным текстом (или падает)."""

    def __init__(self, reply="the budget was approved", error=None):
        self.reply, self.error, self.calls = reply, error, []

    def __call__(self, system, user, max_tokens=0):
        self.calls.append((system, user, max_tokens))
        if self.error is not None:
            raise self.error
        return self.reply


def _cloud(chat=None, **kwargs):
    from govorilka.translate import CloudTranslator

    return CloudTranslator(chat=chat if chat is not None else _RecordingChat(), **kwargs)


def test_cloud_translator_ru_en_prompt_and_result():
    chat = _RecordingChat()
    translator = _cloud(chat)
    assert translator.translate("бюджет принят") == "the budget was approved"
    assert translator.lang == "en"  # язык перевода — для хранения в реплике
    system, user, _max_tokens = chat.calls[0]
    assert "into English" in system and user == "бюджет принят"  # промпт — по направлению, текст — как есть


def test_cloud_translator_en_ru_direction_and_lang():
    chat = _RecordingChat(reply="бюджет принят")
    translator = _cloud(chat, direction="en-ru")
    assert translator.translate("the budget was approved") == "бюджет принят"
    assert translator.lang == "ru"
    assert "into Russian" in chat.calls[0][0]


def test_cloud_translator_unknown_direction_falls_back_to_ru_en():
    chat = _RecordingChat()
    translator = _cloud(chat, direction="xx")
    assert translator.lang == "en"
    translator.translate("бюджет принят")
    assert "into English" in chat.calls[0][0]


def test_cloud_translator_unwraps_wrapping_quotes():
    assert _cloud(_RecordingChat(reply='"the budget was approved"')).translate("бюджет принят") == "the budget was approved"
    assert _cloud(_RecordingChat(reply="«the budget was approved»")).translate("бюджет принят") == "the budget was approved"
    assert _cloud(_RecordingChat(reply="  the budget was approved  ")).translate("бюджет принят") == "the budget was approved"


def test_cloud_translator_empty_reply_is_a_russian_error():
    with pytest.raises(TranslateError, match="пустой"):
        _cloud(_RecordingChat(reply="   ")).translate("бюджет принят")


def test_cloud_translator_provider_error_becomes_translate_error():
    from govorilka.assistant import AssistantError

    with pytest.raises(TranslateError, match="ключ"):
        _cloud(_RecordingChat(error=AssistantError("Введите ключ API в настройках"))).translate("бюджет принят")


def test_cloud_translator_without_chat_or_endpoint_says_not_configured():
    from govorilka.translate import CloudTranslator

    with pytest.raises(TranslateError, match="не настроен"):
        CloudTranslator().translate("бюджет принят")
    with pytest.raises(TranslateError, match="не настроен"):
        CloudTranslator(endpoint="мусор").translate("бюджет принят")


def test_cloud_translator_guards_garbage_and_skips_network():
    chat = _RecordingChat()
    translator = _cloud(chat)
    assert translator.translate(123) == "" and translator.translate("") == "" and translator.translate(None) == ""
    assert chat.calls == []  # мусор на входе в сеть не уходит


def test_cloud_translator_applies_glossary_fix_like_local():
    chat = _RecordingChat(reply="we talked about кубернетес")
    translator = _cloud(chat, pairs=[("кубернетес", "Kubernetes")])
    assert translator.translate("мы про кубернетес") == "we talked about Kubernetes"


def test_translators_expose_their_language():
    assert LocalTranslator.lang == "en"  # локальная модель — только RU→EN (LT-1)
    assert FakeTranslator().lang == "en"
    assert FakeTranslator(lang="ru").lang == "ru"
    assert FakeTranslator(lang="xx").lang == "en"  # мусор — английский по умолчанию, как в LT-1
