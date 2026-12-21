"""Разговор с нейросетью по ключу API: понятные ошибки провайдера, размышления и обрыв связи.

Провайдер подменяется открывалкой urllib — сервер не нужен, проверяются только правила разбора ответа.
"""

import urllib.error

import pytest

from govorilka import assistant


class _Response:
    def __init__(self, lines, break_after=None):
        self._lines = lines
        self._break_after = break_after

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def __iter__(self):
        for number, line in enumerate(self._lines):
            if self._break_after is not None and number >= self._break_after:
                raise OSError("соединение оборвалось")  # сервер закрыл поток на середине ответа
            yield line
        if self._break_after is not None and self._break_after >= len(self._lines):
            raise OSError("соединение оборвалось")


class _Opener:
    def __init__(self, response=None, error=None):
        self._response = response
        self._error = error
        self.request = None

    def open(self, request, timeout=None):  # noqa: ARG002
        self.request = request
        if self._error:
            raise self._error
        return self._response


@pytest.fixture()
def opener(monkeypatch):
    holder = {}

    def patch(opener_instance):
        holder["opener"] = opener_instance
        monkeypatch.setattr(assistant.net, "api_opener", lambda context: opener_instance)
        monkeypatch.setattr(assistant.net, "local_opener", lambda: opener_instance)
        return opener_instance

    return patch


def lines(*pieces):
    return [f"data: {{\"choices\": [{{\"delta\": {{\"content\": \"{piece}\"}}}}]}}\n".encode() for piece in pieces]


def endpoint(**kwargs):
    return assistant.ChatEndpoint("https://api.example.com/v1", "gpt", **kwargs)


def http_error(code, detail=b""):
    return _HTTPError(code, detail)


class _HTTPError(urllib.error.HTTPError):
    def __init__(self, code, detail):
        super().__init__("https://api.example.com/v1", code, "ошибка", {}, None)
        self._detail = detail

    def read(self):
        return self._detail


def test_answer_is_collected_and_reported_piece_by_piece(opener):
    patch = opener
    patch(_Opener(_Response(lines("Срок ", "— пятница.") + [b"data: [DONE]\n"])))
    seen = []
    text = assistant.stream_chat(endpoint(api_key="sk-1"), [{"role": "user", "content": "?"}], seen.append)
    assert text == "Срок — пятница."
    assert seen == ["Срок ", "Срок — пятница."]


def test_key_is_sent_to_the_provider(opener):
    instance = opener(_Opener(_Response(lines("ок"))))
    assistant.stream_chat(endpoint(api_key="sk-1"), [{"role": "user", "content": "?"}], lambda _t: None)
    headers = {key.lower(): value for key, value in instance.request.header_items()}
    assert headers["authorization"] == "Bearer sk-1"


def test_wrong_key_is_explained(opener):
    opener(_Opener(error=http_error(401, b'{"error":"bad key"}')))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(api_key="sk-1"), [], lambda _t: None)
    assert "Ключ API не подошёл" in str(caught.value)


def test_unknown_model_is_explained(opener):
    opener(_Opener(error=http_error(404)))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "не найдены" in str(caught.value)


def test_limits_and_money_are_explained(opener):
    opener(_Opener(error=http_error(429)))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "ограничил запросы" in str(caught.value)


def test_redirect_is_refused_with_a_hint(opener):
    # ключ не должен уходить на другой адрес: просим указать точный адрес API
    opener(_Opener(error=http_error(307)))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "перенаправляет" in str(caught.value)


def test_other_errors_show_the_provider_detail(opener):
    opener(_Opener(error=http_error(500, b"internal error")))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "500" in str(caught.value) and "internal error" in str(caught.value)


def test_broken_connection_keeps_the_ready_answer(opener):
    # ответ уже начал приходить: обрыв не должен стирать готовые фразы
    opener(_Opener(_Response(lines("Срок "), break_after=5)))
    text = assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert text == "Срок"  # готовые слова на месте, хвостовой пробел снимает strip_thinking


def test_broken_connection_without_an_answer_is_an_error(opener):
    opener(_Opener(error=OSError("нет сети")))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "Нет связи" in str(caught.value)


def test_local_model_error_mentions_the_model(opener):
    opener(_Opener(error=OSError("нет сети")))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(assistant.ChatEndpoint("http://127.0.0.1:8080/v1", "m"), [], lambda _t: None)
    assert "моделью" in str(caught.value)


def test_plain_http_with_key_is_refused():
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(assistant.ChatEndpoint("http://example.com/v1", "m", "sk-1"), [], lambda _t: None)
    assert "https" in str(caught.value)


def test_cancel_stops_reading(opener):
    opener(_Opener(_Response(lines("а", "б"))))
    seen = []
    text = assistant.stream_chat(endpoint(), [], seen.append, cancelled=lambda: True)
    assert text == "" and seen == []  # ответ не читаем вовсе


def test_thinking_is_removed_from_the_answer():
    assert assistant.strip_thinking("<think>долго думаю</think>Ответ") == "Ответ"
    # тег мог не закрыться: ответ оборвали на середине размышлений
    assert assistant.strip_thinking("Ответ <think>недописанное") == "Ответ"


def test_broken_stream_lines_are_skipped(opener):
    opener(_Opener(_Response([b"data: not-json\n", b": keepalive\n"] + lines("ок"))))
    assert assistant.stream_chat(endpoint(), [], lambda _t: None) == "ок"


def test_malformed_frames_do_not_kill_the_stream(opener):
    # провайдер прислал JSON не той формы: choices[0] — строка, delta — строка, content — список.
    # Раньше поток подсказок умирал TypeError/AttributeError, а окно оставалось «думает» навсегда
    junk = [
        'data: {"choices": ["не объект"]}\n'.encode(),
        'data: {"choices": [{"delta": "не объект"}]}\n'.encode(),
        b'data: {"choices": [{"delta": {"content": ["a"]}}]}\n',
        b'data: {"choices": [{"delta": {"content": {"x": 1}}}]}\n',
        b'data: [1, 2, 3]\n',
        b'data: {"choices": 42}\n',
    ]
    opener(_Opener(_Response(junk + lines("готово"))))
    assert assistant.stream_chat(endpoint(), [], lambda _t: None) == "готово"


def test_connection_failure_english_is_not_shown_to_the_user(opener):
    # "[Errno 111] Connection refused" в подсказках человек не поймёт: причина — по-русски
    opener(_Opener(error=ConnectionRefusedError("Connection refused")))
    with pytest.raises(assistant.AssistantError) as caught:
        assistant.stream_chat(endpoint(), [], lambda _t: None)
    assert "Connection refused" not in str(caught.value)
    assert "Нет связи" in str(caught.value)
