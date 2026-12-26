"""Подсказки в звонке: поиск вопросов, потоковый ответ, свежий вопрос важнее старого."""

import http.server
import json
import threading
import time

import pytest

from govorilka import assistant


@pytest.mark.parametrize("text,expected", [
    ("Как вы оцениваете сроки по релизу?", True),
    ("Расскажите про ваш опыт с Kubernetes.", True),
    ("Почему вы ушли с прошлой работы", True),
    ("Привет всем, начинаем.", False),
    ("Как бы то ни было, переходим дальше.", False),
    ("Как бы то ни было, переходим дальше", False),
    ("Что?", False),
    # вопрос без знака в конце и с точкой вместо него — замечаем оба
    ("Когда дедлайн", True),
    ("Когда дедлайн.", True),
    ("Сколько стоит", True),
    # просьба и разёрнутый вопрос в середине фразы — тоже вопрос
    ("По поводу сметы подскажите, пожалуйста, итог", True),
    ("Хочу узнать, когда дедлайн.", True),
    ("Который час", True),
    ("Можно ли перенести встречу", True),
    ("Нельзя ли перенести встречу", True),
    ("Возможно ли это сделать сегодня", True),
    ("Следует ли нам торопиться", True),
    ("Стоит ли брать этот проект", True),
    ("А если мы перенесём на пятницу", True),
    ("Давай обсудим сроки", True),
    ("Приветствую всех, который час", True),
    ("Вы не могли бы уточнить сроки", True),
    ("Что значит ретеншн", True),
    # обычные фразы вопросом не считаем
    ("Как классно прошло.", False),
    ("Мы решили, когда закончим.", False),
    ("Не знаю, что он имел в виду", False),
    ("Спасибо большое", False),
    ("Мы обсудили это в понедельник", False),
])
def test_questions_are_recognised_without_false_alarms(text, expected):
    assert assistant.is_question(text) is expected


@pytest.fixture
def sse_server():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            Handler.last = body
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in ["Срок ", "— пятница."]:
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]})}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", Handler
    httpd.shutdown()


def test_answer_streams_piece_by_piece(sse_server):
    url, handler = sse_server
    seen = []
    text = assistant.stream_chat(assistant.ChatEndpoint(url, "m"), [{"role": "user", "content": "?"}], seen.append)
    assert text == "Срок — пятница." and seen == ["Срок ", "Срок — пятница."]
    assert handler.last["stream"] is True and handler.last["model"] == "m"


def test_api_key_is_never_sent_over_plain_http():
    with pytest.raises(assistant.AssistantError, match="https"):
        assistant.stream_chat(assistant.ChatEndpoint("http://example.com/v1", "m", "secret"), [], lambda _t: None)


def test_assistant_answers_questions_from_the_other_side_only(sse_server):
    url, _ = sse_server
    events = []
    helper = assistant.CallAssistant(lambda _cancelled: assistant.ChatEndpoint(url, "m"), "Я тимлид",
                                     lambda kind, text: events.append((kind, text)))
    helper.start()
    helper.feed("Я", "Как дела у команды?", from_other=False)  # мой вопрос — не подсказываем
    helper.feed("Собеседник 1", "Когда релиз?", from_other=True)
    end = time.monotonic() + 5
    while time.monotonic() < end and not any(k == "done" for k, _ in events):
        time.sleep(0.02)
    helper.stop()
    assert ("question", "Когда релиз?") in events and ("done", "Срок — пятница.") in events
    assert not any(k == "question" and t == "Как дела у команды?" for k, t in events)


def test_retract_removes_a_line_from_the_context():
    # реплика-эхо сначала попала в контекст как своя, потом её убрали из транскрипта —
    # из разговора подсказок она тоже должна исчезнуть
    helper = assistant.CallAssistant(lambda _cancelled: assistant.ChatEndpoint("http://127.0.0.1:1/v1", "m"), "",
                                     lambda _kind, _text: None)
    helper.feed("Я", "Когда релиз?", from_other=False)
    helper.feed("Собеседник 1", "В пятницу.", from_other=True)
    helper.retract("Я", "Когда релиз?")
    assert list(helper._context) == ["Собеседник 1: В пятницу."]


def test_profile_and_context_reach_the_model():
    messages = assistant.build_messages("Когда релиз?", ["Собеседник 1: Привет"], "Я тимлид")
    assert "Я тимлид" in messages[1]["content"] and "Собеседник 1: Привет" in messages[1]["content"]


def test_the_question_goes_first_so_the_model_answers_it_and_not_the_context():
    # маленькая модель после сорока реплик отвечала про разговор, а не про вопрос
    messages = assistant.build_messages("Когда релиз?", ["Собеседник 1: Привет", "Я: Завтра"], "")
    content = messages[1]["content"]
    assert content.startswith("Вопрос собеседника: Когда релиз?")
    assert content.index("Когда релиз?") < content.index("Собеседник 1: Привет")


# ---------- подключение к записи и настройкам ----------


class Listener:
    def __init__(self):
        self.texts, self.assistant = [], []

    def __getattr__(self, name):
        return lambda *a, **k: None

    def on_text(self, event):
        self.texts.append(event)

    def on_assistant(self, kind, text):
        self.assistant.append((kind, text))


class NoHotkeys:
    def set_chord(self, chord): ...


@pytest.fixture
def controller(tmp_path, monkeypatch):
    from govorilka import controller as controller_module
    from govorilka.config import Settings

    monkeypatch.setattr(controller_module, "save_settings", lambda s: True)
    listener = Listener()
    c = controller_module.Controller(listener, Settings(transcripts_dir=str(tmp_path)), hotkeys=NoHotkeys())
    return c, listener, controller_module


def test_finished_phrases_reach_the_assistant_with_who_said_them(controller):
    from govorilka.pipeline import TextEvent

    c, listener, _ = controller
    fed = []

    class Helper:
        def feed(self, speaker, text, from_other):
            fed.append((speaker, text, from_other))

    c._assistant = Helper()
    c._on_session_text(TextEvent("system", "Собеседник 1", "partial", "Когда рел", 0, 1))  # черновик не нужен
    c._on_session_text(TextEvent("system", "Собеседник 1", "final", "Когда релиз?", 0, 1))
    c._on_session_text(TextEvent("mic", "Я", "final", "В пятницу.", 1, 2))
    assert fed == [("Собеседник 1", "Когда релиз?", True), ("Я", "В пятницу.", False)]
    assert len(listener.texts) == 3  # лента получает всё, как раньше


def test_api_endpoint_needs_a_key_and_an_address(controller, monkeypatch):
    from dataclasses import replace

    c, _, module = controller
    monkeypatch.setattr(module.secrets_store, "get_secret", lambda name: "")
    with pytest.raises(assistant.AssistantError, match="ключ"):
        c.assistant_endpoint()
    monkeypatch.setattr(module.secrets_store, "get_secret", lambda name: "sk-test")
    endpoint = c.assistant_endpoint()
    assert endpoint.base_url == "https://api.openai.com/v1" and endpoint.model == "gpt-4o-mini" and endpoint.api_key == "sk-test"
    c.settings = replace(c.settings, assistant_api_preset="custom", assistant_api_url="")
    with pytest.raises(assistant.AssistantError, match="адрес"):
        c.assistant_endpoint()
    c.settings = replace(c.settings, assistant_api_url="https://llm.example/v1", assistant_api_model="my-model")
    assert c.assistant_endpoint() == assistant.ChatEndpoint("https://llm.example/v1", "my-model", "sk-test")


def test_switching_hints_on_during_a_call_starts_them_and_off_stops_them(controller, monkeypatch):
    from dataclasses import replace

    c, listener, module = controller
    started, stopped = [], []
    monkeypatch.setattr(c, "_start_assistant", lambda: started.append(1))

    class Helper:
        def stop(self):
            stopped.append(1)

    c.session = object()
    c.state = module.AppState.RECORDING
    c.update_settings(replace(c.settings, assistant_enabled=True))
    assert started == [1]
    c._assistant = Helper()
    c.update_settings(replace(c.settings, assistant_enabled=False))
    assert stopped == [1] and ("off", "") in listener.assistant and started == [1]


def test_stopping_the_recording_stops_the_hints(controller):
    c, listener, module = controller
    stopped = []

    class Helper:
        def stop(self):
            stopped.append(1)

    class Session:
        def stop(self):
            return None

        transcript = None

    c._assistant = Helper()
    c.session = Session()
    c.state = module.AppState.RECORDING
    c._after_recording = lambda session: None
    c.stop_recording()
    assert stopped == [1] and ("off", "") in listener.assistant


def test_capture_guard_reports_failure_instead_of_crashing():
    from govorilka.qt import capture_guard

    assert capture_guard.protect(0) == ""  # нет такого окна: «не получилось», без исключения


def test_api_chat_sends_system_and_question_with_the_token_limit(monkeypatch):
    seen = {}

    def fake_stream(endpoint, messages, on_delta, cancelled=lambda: False, max_tokens=0):
        seen["messages"], seen["max_tokens"] = messages, max_tokens
        return "Ответ"

    monkeypatch.setattr(assistant, "stream_chat", fake_stream)
    chat = assistant.ApiChat(assistant.ChatEndpoint("https://api.openai.com/v1", "gpt-test", "key"))
    assert chat.chat("система", "вопрос", max_tokens=500) == "Ответ"  # тот же интерфейс, что у llama-server итогов
    assert seen["messages"] == [{"role": "system", "content": "система"}, {"role": "user", "content": "вопрос"}]
    assert seen["max_tokens"] == 500


def test_build_messages_picks_topic_lines_from_earlier_conversation():
    context = [f"Строка {i}" for i in range(30)]
    context[3] = "Рефакторинг модуля затронет два файла"
    context[7] = "Рефакторинг начнём в среду"
    content = assistant.build_messages("Когда закончим рефакторинг", context, "")[1]["content"]
    assert "Рефакторинг модуля затронет два файла" in content  # реплики из начала разговора найдены по теме
    assert "Рефакторинг начнём в среду" in content
    assert "Строка 5" not in content  # посторонние реплики в подборку не попадают
    assert content.count("Из разговора по теме вопроса:") == 1
    assert content.index("Вопрос собеседника") < content.index("Из разговора")  # вопрос по-прежнему первым


def test_build_messages_skips_topic_section_when_nothing_relevant():
    context = [f"Строка {i}" for i in range(30)]
    content = assistant.build_messages("Что с бюджетом", context, "")[1]["content"]
    assert "Из разговора по теме вопроса:" not in content
    assert "Строка 29" in content  # последние реплики на месте


def test_build_messages_tells_the_model_how_to_spell_terms():
    content = assistant.build_messages("Когда починим кубер", ["Собеседник 1: кубер упал в джире"], "")[1]["content"]
    assert "Так правильно писать термины: Kubernetes, Jira" in content


def test_request_and_leading_words_are_recognized_as_questions():
    from govorilka.assistant import is_question

    # «Подскажите» — самая частая форма вежливого вопроса
    assert is_question("Подскажите, пожалуйста, по документам")
    # вступление не маскирует вопрос
    assert is_question("А сколько стоит доставка")
    assert is_question("Ну скажи, сколько это займёт")
    assert is_question("Добрый день! Подскажите, пожалуйста, по документам")
    assert is_question("Привет, подскажите по смете")
    # а болтовня с вступлением вопросом не становится
    assert not is_question("А я согласен")
    assert not is_question("Ну всё, тогда до пятницы")
    assert not is_question("Как бы то ни было, продолжаем.")
    assert not is_question("Давай до пятницы")


def test_question_and_thinking_survive_non_string():
    # None/число вместо реплики — «не вопрос» и пустой текст, а не AttributeError/TypeError на strip/re
    assert assistant.is_question(None) is False
    assert assistant.is_question(123) is False
    assert assistant.strip_thinking(None) == ""
    assert assistant.strip_thinking(123) == ""


def test_build_messages_survives_garbage_context():
    # контекст=None, None внутри и профиль=None — сообщения всё равно собираются, а не падают
    messages = assistant.build_messages("вопрос", None, None)
    assert messages[1]["role"] == "user"
    messages = assistant.build_messages("вопрос", [None, "реплика"], "")
    assert "реплика" in messages[1]["content"]


def test_assistant_queue_bounded_and_stop_never_hangs_when_worker_dead():
    # поток умер на подключении: вопросы не копятся без предела, а stop() не висит на полной очереди
    def dead_connect(_cancelled):
        raise assistant.AssistantError("нет ключа")

    helper = assistant.CallAssistant(dead_connect, "", lambda _kind, _text: None)
    helper.start()
    helper._worker.join(timeout=5)  # поток умер от ошибки подключения
    for i in range(50):
        helper.feed("Собеседник 1", f"Вопрос номер {i}?", from_other=True)
    assert helper._questions.qsize() <= 8

    stopped = threading.Event()

    def do_stop():
        helper.stop()
        stopped.set()

    t = threading.Thread(target=do_stop, daemon=True)
    t.start()
    assert stopped.wait(timeout=5)


def test_call_assistant_feed_and_retract_survive_garbage():
    # фраза не строкой: реплику пропускаем, а не падаем на strip() посреди созвона
    assistant_obj = assistant.CallAssistant(lambda cancelled: assistant.ChatEndpoint("http://127.0.0.1:9/v1", "m"),
                                            "", lambda *a: None)
    assistant_obj.feed(None, None, False)
    assistant_obj.feed("Гость", None, True)
    assistant_obj.feed("Гость", 123, True)
    assistant_obj.retract(None, None)
    assistant_obj.retract("Гость", None)
    assistant_obj.feed("Гость", "как дела?", True)
    assert assistant_obj.answer_last() is True
    assistant_obj.stop()


def test_build_messages_and_ctor_survive_garbage():
    # контекст мусором: пустой, а не TypeError на переборе; профиль мусором — просто без него
    messages = assistant.build_messages("Когда дедлайн?", 123, None)
    assert [m["role"] for m in messages] == ["system", "user"]
    # помощник с мусором в настройках: профиль пуст, обработчик событий — тихий, а не падение в рабочем потоке
    helper = assistant.CallAssistant(connect=123, profile=123, on_event=123)
    assert helper._profile == ""
    helper._on_event("status", "текст")  # не вызывает «123» как функцию


def test_api_chat_rejects_garbage_endpoint():
    # адрес мусором: русский AssistantError сразу, а не AttributeError на is_local
    with pytest.raises(assistant.AssistantError):
        assistant.ApiChat(123).chat("s", "u")
    with pytest.raises(assistant.AssistantError):
        assistant.ApiChat(None).chat(None, None)
    # адрес строкового типа, но само значение мусором: тот же отказ, а не AttributeError на startswith
    with pytest.raises(assistant.AssistantError):
        assistant.ApiChat(assistant.ChatEndpoint(123, "m")).chat("s", "u")
    with pytest.raises(assistant.AssistantError):
        assistant.ApiChat(assistant.ChatEndpoint(None, None)).chat("s", "u")
