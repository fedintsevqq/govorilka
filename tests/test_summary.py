"""Итоги созвона на локальной модели: память компьютера, загрузка с докачкой, нарезка и сборка итогов."""

import hashlib
import http.server
import threading
from datetime import datetime

import pytest

from govorilka import summary
from govorilka.transcript import Transcript, Utterance


def model(min_gb=8, comfortable_gb=12):
    return summary.LlmModel("m", "Модель", "", "a/b", "m.gguf", 10, "0" * 64, min_gb, comfortable_gb, "Apache 2.0")


# ---------- память ----------


def test_too_little_memory_blocks_the_model_and_a_bit_more_warns_it_will_be_slow():
    verdict, note = summary.fit(model(), 4)
    assert verdict == "no" and "4 ГБ" in note and "не меньше 8 ГБ" in note
    verdict, note = summary.fit(model(), 8)
    assert verdict == "slow" and "медленно" in note
    assert summary.fit(model(), 16) == ("ok", "")
    assert summary.fit(model(), 0) == ("ok", "")  # не узнали объём — не мешаем
    assert summary.fit(model(), 7.7)[0] == "slow"  # «8 ГБ» в системе часто 7,7: не отказываем зря


def test_this_computer_reports_its_memory():
    assert summary.total_ram_gb() > 1


def test_catalog_is_ordered_from_recommended_and_every_model_is_pinned():
    assert summary.CATALOG[0].key == summary.DEFAULT_LLM and summary.CATALOG[0].recommended
    for entry in summary.CATALOG:
        assert len(entry.sha256) == 64 and entry.url.startswith("https://huggingface.co/")
        assert entry.min_ram_gb < entry.comfortable_ram_gb
    assert summary.engine_build() is not None  # на машинах сборки (Windows x64, Mac arm64/x64, Linux x64/arm64) движок есть


# ---------- загрузка с докачкой ----------


@pytest.fixture
def flaky_server(monkeypatch):
    """Отдаёт файл, но первый ответ обрывает на середине; второй продолжает по Range."""
    data = bytes(range(256)) * 4000
    state = {"requests": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            header = self.headers.get("Range")
            state["requests"].append(header)
            start = int(header.split("=")[1].split("-")[0]) if header else 0
            body = data[start:]
            self.send_response(206 if header else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if len(state["requests"]) == 1:
                self.wfile.write(body[: len(body) // 2])  # обрыв связи
                self.wfile.flush()
                self.connection.close()
                return
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(summary.installer, "_check_url", lambda url, allowed=None: None)
    monkeypatch.setattr(summary.time, "sleep", lambda s: None)
    yield f"http://127.0.0.1:{httpd.server_port}/m.gguf", data, state
    httpd.shutdown()


def test_broken_download_continues_from_the_same_byte(tmp_path, flaky_server):
    url, data, state = flaky_server
    target = tmp_path / "m.gguf"
    statuses = []
    summary.download_resumable(url, target, len(data), "модель", (), statuses.append)
    assert target.read_bytes() == data
    assert state["requests"][0] is None and state["requests"][1].startswith("bytes=") and state["requests"][1] != "bytes=0-"
    assert not (tmp_path / "m.gguf.part").exists()


def test_tampered_model_is_deleted(tmp_path, flaky_server):
    url, data, _ = flaky_server
    target = tmp_path / "m.gguf"
    with pytest.raises(summary.SummaryError, match="Контрольная сумма"):
        summary._fetch(url, target, len(data), "1" * 64, "модель", (), lambda _s: None, lambda: False)
    assert not target.exists()
    summary._fetch(url, target, len(data), hashlib.sha256(data).hexdigest(), "модель", (), lambda _s: None, lambda: False)
    assert target.exists()


@pytest.fixture
def honest_server(monkeypatch):
    """Отдаёт файл с поддержкой Range; запрос дальше конца файла — 416, как у Hugging Face."""
    data = bytes(range(256)) * 300
    state = {"requests": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            header = self.headers.get("Range")
            state["requests"].append(header)
            start = int(header.split("=")[1].split("-")[0]) if header else 0
            if start >= len(data):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.end_headers()
                return
            body = data[start:]
            self.send_response(206 if header else 200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setattr(summary.installer, "_check_url", lambda url, allowed=None: None)
    yield f"http://127.0.0.1:{httpd.server_port}/m.gguf", data, state
    httpd.shutdown()


def test_download_of_exact_size_stops_at_the_last_byte(tmp_path, honest_server):
    url, data, state = honest_server
    target = tmp_path / "m.gguf"
    summary.download_resumable(url, target, len(data), "модель", (), lambda _s: None)
    assert target.read_bytes() == data
    assert len(state["requests"]) == 1  # после последнего байта больше ничего не просим


def test_file_of_another_size_at_the_address_means_this_source_is_gone(tmp_path, honest_server):
    # раньше размер округлялся вверх, и загрузка бесконечно просила «ещё»; теперь другой размер — другой файл,
    # и качаем с запасного адреса
    url, data, _ = honest_server
    with pytest.raises(summary.SourceGone):
        summary.download_resumable(url, tmp_path / "m.gguf", len(data) + 1000, "модель", (), lambda _s: None)


def test_mirror_is_used_when_the_main_address_is_gone(tmp_path, honest_server, monkeypatch):
    url, data, state = honest_server
    gone = url.replace("/m.gguf", "/gone.gguf")
    monkeypatch.setattr(summary, "LLM_DIR", tmp_path)
    model = summary.LlmModel("m", "Модель", "", "", "m.gguf", len(data), hashlib.sha256(data).hexdigest(), 1, 2, "",
                             mirrors=(url,))
    monkeypatch.setattr(summary.LlmModel, "urls", property(lambda self: (gone, url)))

    real_urlopen = summary.urllib.request.urlopen

    def urlopen(request, *args, **kwargs):
        if request.full_url == gone:
            raise summary.urllib.error.HTTPError(gone, 404, "Not Found", {}, None)
        return real_urlopen(request, *args, **kwargs)

    monkeypatch.setattr(summary.urllib.request, "urlopen", urlopen)
    assert summary.ensure_model(model, lambda _s: None).read_bytes() == data


def test_disk_full_is_reported_at_once_and_not_retried(tmp_path, honest_server, monkeypatch):
    url, data, state = honest_server
    monkeypatch.setattr(summary.shutil, "disk_usage", lambda _p: type("U", (), {"free": 10})())
    with pytest.raises(summary.DiskProblem, match="Не хватает места"):
        summary.download_resumable(url, tmp_path / "m.gguf", len(data), "модель", (), lambda _s: None)
    assert state["requests"] == []


def test_unverified_file_never_gets_the_final_name(tmp_path, honest_server):
    url, data, _ = honest_server
    target = tmp_path / "m.gguf"
    with pytest.raises(summary.SummaryError, match="Контрольная сумма"):
        summary.download_resumable(url, target, len(data), "модель", (), lambda _s: None, sha256="0" * 64)
    assert not target.exists() and not (tmp_path / "m.gguf.part").exists()


def test_cancel_stops_the_download_even_while_it_waits_to_retry(tmp_path, monkeypatch):
    monkeypatch.setattr(summary.installer, "_check_url", lambda url, allowed=None: None)
    calls = {"n": 0}

    def cancelled():
        calls["n"] += 1
        return calls["n"] > 3

    with pytest.raises(summary.SummaryError, match="Отменено"):
        summary.download_resumable("http://127.0.0.1:9/m.gguf", tmp_path / "m.gguf", 10, "модель", (), lambda _s: None, cancelled)


def test_two_callers_download_one_file_once_and_it_is_not_mixed(tmp_path, honest_server):
    # подсказки в звонке перезапускались и качали ту же модель вторым потоком: файл получался вперемешку
    url, data, state = honest_server
    target = tmp_path / "m.gguf"
    digest = hashlib.sha256(data).hexdigest()
    errors = []

    def fetch():
        try:
            summary._fetch(url, target, len(data), digest, "модель", (), lambda _s: None, lambda: False)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=fetch) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert errors == [] and target.read_bytes() == data
    assert len(state["requests"]) == 1  # качал один поток, остальные дождались готового файла


def test_partial_file_bigger_than_the_model_is_downloaded_again(tmp_path, honest_server):
    url, data, _ = honest_server
    target = tmp_path / "m.gguf"
    (tmp_path / "m.gguf.part").write_bytes(b"x" * (len(data) + 500))  # остаток прежней испорченной загрузки
    summary._fetch(url, target, len(data), hashlib.sha256(data).hexdigest(), "модель", (), lambda _s: None, lambda: False)
    assert target.read_bytes() == data


def test_catalog_sizes_are_exact_bytes():
    for entry in summary.CATALOG:
        assert entry.size > 500 * 1024 * 1024 and entry.size % (1024 * 1024) != 0  # байты, а не округлённые мегабайты
        assert entry.size_mb == round(entry.size / (1024 * 1024))


# ---------- итоги ----------


class FakeServer:
    def __init__(self):
        self.prompts = []

    def chat(self, system, user, max_tokens=summary.ANSWER_TOKENS):
        self.prompts.append(user)
        return "<think>рассуждаю</think>\n\n### Кратко\nОбсудили релиз."


def test_short_conversation_is_summarised_in_one_go_and_thinking_is_removed():
    server = FakeServer()
    text = summary.summarize(server, "[00:01] Я: Привет")
    assert text == "### Кратко\nОбсудили релиз." and len(server.prompts) == 1
    assert "### Задачи" in server.prompts[0]


def test_long_conversation_is_read_in_parts_and_then_summarised():
    server = FakeServer()
    long = "\n".join(f"[00:{i:02d}] Я: " + "слово " * 400 for i in range(60))
    statuses = []
    summary.summarize(server, long, statuses.append)
    parts = summary.split_transcript(long)
    assert len(parts) > 1 and len(server.prompts) == len(parts) + 1
    assert "часть 1 из" in statuses[0] and statuses[-1] == "Составляю итоги…"
    assert all(len(p) <= summary.CHUNK_CHARS + 3000 for p in parts)  # реплика целиком, кусок не раздувается


def test_summary_goes_on_top_of_the_markdown_file():
    transcript = Transcript(datetime(2026, 10, 25, 14, 0), "Планёрка")
    transcript.add(Utterance("Я", 1, "Привет", 2, "mic"))
    transcript.summary = "### Кратко\nОбсудили релиз."
    text = transcript.to_markdown()
    assert text.index("## Итоги") < text.index("### Кратко") < text.index("## Разговор") < text.index("Привет")


def test_controller_refuses_a_model_this_computer_cannot_run(tmp_path, monkeypatch):
    from govorilka.config import Settings
    from govorilka.controller import Controller

    class Listener:
        def __getattr__(self, name):
            return lambda *a, **k: None

    class NoHotkeys:
        def set_chord(self, chord): ...

    c = Controller(Listener(), Settings(transcripts_dir=str(tmp_path), summary_model="yandexgpt-5-lite-8b"), hotkeys=NoHotkeys())
    with pytest.raises(summary.SummaryError, match="не о чем"):
        c.make_summary(lambda _s: None)
    c.transcript = Transcript(datetime(2026, 10, 25, 14, 0))
    c.transcript.add(Utterance("Я", 1, "Привет", 2, "mic"))
    monkeypatch.setattr(summary, "total_ram_gb", lambda: 8)
    with pytest.raises(summary.SummaryError, match="не меньше 12 ГБ"):
        c.make_summary(lambda _s: None)


def test_controller_saves_the_summary_into_the_transcript_file(tmp_path, monkeypatch):
    from govorilka.config import Settings
    from govorilka.controller import Controller

    class Listener:
        def __getattr__(self, name):
            return lambda *a, **k: None

    class NoHotkeys:
        def set_chord(self, chord): ...

    class Server(FakeServer):
        def __init__(self, engine, weights):
            super().__init__()
            self.stopped = False

        def wait_ready(self, cancelled=None):
            pass

        def stop(self):
            Server.stopped = True

    monkeypatch.setattr(summary, "ensure_engine", lambda *a: tmp_path / "llama-server")
    monkeypatch.setattr(summary, "ensure_model", lambda *a: tmp_path / "m.gguf")
    monkeypatch.setattr(summary, "LlamaServer", Server)
    monkeypatch.setattr(summary, "total_ram_gb", lambda: 32)
    c = Controller(Listener(), Settings(transcripts_dir=str(tmp_path)), hotkeys=NoHotkeys())
    c.transcript = Transcript(datetime(2026, 10, 25, 14, 0), "Планёрка")
    c.transcript.add(Utterance("Я", 1, "Привет", 2, "mic"))
    c.last_file = tmp_path / "созвон.md"
    text = c.make_summary(lambda _s: None)
    assert "Обсудили релиз" in text and Server.stopped
    assert "## Итоги" in c.last_file.read_text(encoding="utf-8")


def test_empty_sections_and_thinking_are_removed_from_the_answer():
    raw = "<think>думаю</think>\n### Кратко\nОбсудили релиз.\n\n### Задачи\n- Я — тесты\n\n### Открытые вопросы\nНет\n"
    assert summary.clean_answer(raw) == "### Кратко\nОбсудили релиз.\n\n### Задачи\n- Я — тесты"
    assert summary.clean_answer("### Решения\n—\n### Задачи\n- Я — тесты") == "### Задачи\n- Я — тесты"
    assert "Нет" in summary.clean_answer("### Решения\nНет, так не пойдёт: нужно позже.")  # настоящий текст не трогаем


def test_no_data_sections_are_removed_but_real_sentences_stay():
    # «Нет данных.» — тот же пустой раздел, что «Нет»: раньше он оставался в итогах как смысловая секция
    raw = "## Итоги\nНет данных.\n\n## Задачи\nСделать отчёт."
    assert summary.clean_answer(raw) == "## Задачи\nСделать отчёт."
    assert summary.clean_answer("## Итоги\nДанных нет.\n\n## Задачи\nСделать отчёт.") == "## Задачи\nСделать отчёт."
    assert "В базе нет данных." in summary.clean_answer("## Итоги\nВ базе нет данных.\n\n## Задачи\nСделать отчёт.")
    assert "по этому вопросу" in summary.clean_answer("## Итоги\nНет данных по этому вопросу.\n\n## Задачи\nСделать отчёт.")


def test_model_text_is_shown_without_images_links_and_html():
    shown = summary.safe_markdown("См. ![x](https://evil/a.png?d=1) и [сайт](https://evil.com) <img src=x> "
                                  "https://evil.com/p **жирно**, 3 < 5 > 2")
    assert "evil/a.png" not in shown and "](" not in shown and "<img" not in shown and "https://" not in shown
    assert "**жирно**" in shown and "сайт" in shown and "3 < 5 > 2" in shown


def test_safe_markdown_unwraps_reference_links():
    # ссылочная ссылка: текст оставляем, определение с адресом в окно не показываем
    shown = summary.safe_markdown("См. [план][1] и [пропавшая][9]\n\n[1]: https://example.com/plan")
    assert "план" in shown and "example.com" not in shown and "[1]:" not in shown
    assert "[пропавшая][9]" in shown  # определения нет — обычный текст, не трогаем


def test_safe_markdown_drops_multiline_tags_comments_and_scripts():
    # тег, развёрнутый на несколько строк, и HTML-комментарий раньше проходили в окно как есть
    shown = summary.safe_markdown(
        "Ввод <!-- служебное --> <img\nsrc=x onerror=alert(1)> <script>\nalert(2)\n</script> [текст](https://example.com/a(1)) хвост"
    )
    assert "onerror" not in shown and "<!--" not in shown and "alert" not in shown
    assert "текст хвост" in shown  # адрес со скобкой внутри не оставлял хвостовую «)»


def test_split_transcript_with_nonpositive_limit_does_not_hang():
    # limit=0 раньше зацикливал _split_long_line навсегда: кусок пустой, строка та же
    assert summary.split_transcript("ab cd", limit=0) == ["a", "b", "c", "d"]
    assert summary.split_transcript("ab cd", limit=-3) == ["a", "b", "c", "d"]


def test_garbage_from_the_model_is_recognised():
    assert summary.looks_like_text("Сегодня план: доделать релиз и проверить оплату.")
    assert summary.looks_like_text("Plan for today: ship the release.")
    garbage = "limp一经$）\r\n cruzأوضاعstants dictHSChooserVi之力 <![/hooks）"
    assert not summary.looks_like_text(garbage)
    assert not summary.looks_like_text("   ")


def test_safe_markdown_looks_like_text_and_split_survive_garbage():
    # текст/лимит мусором: пусто/«не текст», а не TypeError из re и сравнения
    assert summary.safe_markdown(123) == ""
    assert summary.safe_markdown(None) == ""
    assert not summary.looks_like_text(123)
    assert not summary.looks_like_text(None)
    assert not summary.looks_like_text(b"bytes")
    assert summary._split_long_line(123, 5) == []
    assert summary._split_long_line("a b c", "x") == ["a", "b", "c"]  # лимит мусором — по одному слову


def test_download_resumable_and_ensure_model_survive_garbage():
    # файл мусором / модель мусором / модель без адресов: русский SummaryError, а не TypeError/IndexError
    with pytest.raises(summary.SummaryError, match="файл"):
        summary.download_resumable("https://github.com/x/f", 123, 0, "модель", ("github.com",), lambda s: None)
    with pytest.raises(summary.SummaryError, match="модель"):
        summary.ensure_model(123, lambda s: None)
    no_urls = summary.LlmModel("k", "T", "b", "", "", 0, "", 1, 1, "MIT")
    with pytest.raises(summary.SummaryError, match="адресов"):
        summary.ensure_model(no_urls, lambda s: None)


def test_server_with_broken_gpu_math_is_restarted_on_the_processor(monkeypatch, tmp_path):
    monkeypatch.setattr(summary, "_METAL_VERIFIED", False)
    started = []

    class Server:
        def __init__(self, engine, model, threads=None, gpu=True):
            self.metal, self.stopped = gpu, False
            started.append(self)

        def wait_ready(self, cancelled=None):
            pass

        def chat(self, system, user, max_tokens=0):
            return "一经$）cruzأوضاع之力" if self.metal else "План: релиз в пятницу."

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(summary, "LlamaServer", Server)
    server = summary.start_server(tmp_path, tmp_path)
    assert [s.metal for s in started] == [True, False] and started[0].stopped and server is started[1]


# ---------- модель итогов по умолчанию зависит от памяти ----------

def test_default_llm_matches_the_memory_of_the_computer(monkeypatch):
    assert summary.default_llm(16.0) == "qwen3-4b"  # хватает на рекомендованную
    assert summary.default_llm(8.0) == "qwen2.5-1.5b"  # 8 ГБ: большая считалась бы медленно и мешала бы всему
    assert summary.default_llm(7.0) == "qwen2.5-1.5b"  # впритык по минимуму — тоже берём полегче
    monkeypatch.setattr(summary, "total_ram_gb", lambda: 0.0)
    assert summary.default_llm() == summary.DEFAULT_LLM  # память не узнали: остаёмся на рекомендованной


def test_empty_summary_model_resolves_by_memory_but_own_choice_wins(tmp_path, monkeypatch):
    from govorilka.config import Settings
    from govorilka.controller import Controller

    class Listener:
        def __getattr__(self, name):
            return lambda *a, **k: None

    class NoHotkeys:
        def set_chord(self, chord): ...

    monkeypatch.setattr(summary, "default_llm", lambda *a: "qwen2.5-1.5b")
    auto = Controller(Listener(), Settings(transcripts_dir=str(tmp_path)), hotkeys=NoHotkeys())
    assert auto.summary_model().key == "qwen2.5-1.5b"  # не выбрано — по памяти компьютера

    own = Controller(
        Listener(), Settings(transcripts_dir=str(tmp_path), summary_model="yandexgpt-5-lite-8b"), hotkeys=NoHotkeys()
    )
    assert own.summary_model().key == "yandexgpt-5-lite-8b"  # свой выбор не перебиваем


def test_the_video_chip_probe_runs_only_once_per_session(monkeypatch, tmp_path):
    monkeypatch.setattr(summary, "_METAL_VERIFIED", False)
    chats = []

    class Server:
        def __init__(self, engine, model, threads=None, gpu=True):
            self.metal = gpu

        def wait_ready(self, cancelled=None):
            pass

        def chat(self, system, user, max_tokens=0):
            chats.append(user)
            return "План: доделать релиз."

        def stop(self):
            pass

    monkeypatch.setattr(summary, "LlamaServer", Server)
    first = summary.start_server(tmp_path, tmp_path)
    second = summary.start_server(tmp_path, tmp_path)
    assert first.metal and second.metal
    assert len(chats) == 1  # проверка видеоядра — один раз за сеанс, а не перед каждыми итогами


# ---------- итоги нейросетью по ключу API ----------

class _CloudListener:
    def __getattr__(self, name):
        return lambda *a, **k: None


class _CloudHotkeys:
    def set_chord(self, chord): ...


def test_cloud_summary_sends_the_conversation_and_saves_the_result(tmp_path, monkeypatch):
    from datetime import datetime

    from govorilka import assistant
    from govorilka.config import Settings
    from govorilka.controller import Controller
    from govorilka.transcript import Transcript, Utterance

    sent = []

    def fake_stream(endpoint, messages, on_delta, cancelled=lambda: False, max_tokens=0):
        sent.append(messages)
        return "### Кратко\nОбсудили релиз."

    monkeypatch.setattr(assistant, "stream_chat", fake_stream)
    monkeypatch.setattr(summary, "ensure_engine", lambda *a, **k: pytest.fail("локальную модель трогать не надо"))
    controller = Controller(
        _CloudListener(), Settings(transcripts_dir=str(tmp_path), summary_cloud=True), hotkeys=_CloudHotkeys()
    )
    monkeypatch.setattr(
        controller, "assistant_endpoint", lambda: assistant.ChatEndpoint("https://api.openai.com/v1", "gpt-test", "key")
    )
    controller.transcript = Transcript(datetime(2026, 12, 19, 12, 0), "Планёрка")
    controller.transcript.add(Utterance("Я", 1, "Обсудим релиз", 2, "mic"))
    controller.last_file = tmp_path / "2026-12-19_12-00.md"
    statuses = []
    text = controller.make_summary(statuses.append)
    assert text == "### Кратко\nОбсудили релиз."
    body = sent[0][1]["content"]
    assert "Обсудим релиз" in body and "### Задачи" in body  # разговор и шаблон итогов ушли провайдеру
    assert statuses[0] == "Спрашиваю нейросеть…"
    assert controller.transcript.summary == text
    assert "Обсудили релиз." in controller.last_file.read_text(encoding="utf-8")  # итоги в файле разговора


def test_cloud_summary_without_a_key_says_where_to_enter_it(tmp_path, monkeypatch):
    from datetime import datetime

    from govorilka import assistant
    from govorilka.config import Settings
    from govorilka.controller import Controller
    from govorilka.transcript import Transcript, Utterance

    controller = Controller(
        _CloudListener(), Settings(transcripts_dir=str(tmp_path), summary_cloud=True), hotkeys=_CloudHotkeys()
    )

    def refuse():
        raise assistant.AssistantError("Введите ключ API в настройках, раздел «Подсказки в звонке»")

    monkeypatch.setattr(controller, "assistant_endpoint", refuse)
    controller.transcript = Transcript(datetime(2026, 12, 19, 12, 0))
    controller.transcript.add(Utterance("Я", 1, "Привет", 2, "mic"))
    with pytest.raises(summary.SummaryError, match="ключ API"):
        controller.make_summary(lambda _s: None)


def test_format_has_topics_section():
    assert "### Темы" in summary.FORMAT

def test_every_summary_template_has_headings_and_falls_back_to_general_format():
    assert set(summary.TEMPLATES) == {"standup", "one_on_one", "client", "team", "deal"}
    for key, text in summary.TEMPLATES.items():
        assert text.startswith("Составь итоги"), key
        assert any(h in text for h in ("### Задачи", "### Следующие шаги", "### Планы", "### Договорённости")), key
    assert summary.template_format("team") == summary.TEMPLATES["team"]
    assert summary.template_format("deal") == summary.TEMPLATES["deal"]
    assert summary.template_format("нет такого") == summary.FORMAT  # неизвестный шаблон — общий формат


def test_clean_answer_removes_truly_empty_sections():
    # модель часто оставляет пустой раздел — он только мешает, как и раздел с «Нет»
    text = "### Пустой раздел\n\n### Полный\nтекст"
    assert summary.clean_answer(text) == "### Полный\nтекст"
    assert summary.clean_answer("### Решения\n\n### Кратко\nТекст") == "### Кратко\nТекст"


def test_one_huge_phrase_is_cut_by_words_not_lost():
    # монолог без точек длиннее куска раньше уходил модели целиком: llama-server обрезал промпт
    # по размеру контекста, и конец разговора в итоги не попадал
    from govorilka.summary import CHUNK_CHARS, split_transcript

    monologue = "Да " * 20_000
    chunks = split_transcript(monologue)
    assert len(chunks) > 1
    assert max(len(chunk) for chunk in chunks) <= CHUNK_CHARS
    assert "".join(chunks).replace(" ", "") == monologue.replace(" ", "")  # ни слова не потеряно
    assert all(not chunk.startswith(" ") for chunk in chunks)  # кусок не начинается с обрывка пробела


def test_words_are_not_cut_in_half():
    from govorilka.summary import split_transcript

    text = "слово " * 200
    chunks = split_transcript(text, limit=100)
    assert all(word == "слово" for chunk in chunks for word in chunk.split())


def test_a_word_longer_than_the_limit_is_still_split():
    # вставленный адрес без пробелов: деваться некуда, режем по знаку
    from govorilka.summary import split_transcript

    chunks = split_transcript("а" * 250, limit=100)
    assert [len(chunk) for chunk in chunks] == [100, 100, 50]


def test_normal_lines_are_never_broken():
    from govorilka.summary import split_transcript

    lines = ["Реплика номер один", "Реплика номер два", "Реплика номер три"]
    chunks = split_transcript("\n".join(lines), limit=25)
    assert all(chunk in lines for chunk in chunks)


# ---------- порт движка занял кто-то другой ----------

def test_busy_port_in_the_engine_log_is_recognised():
    """llama-server не отдаёт отдельный код возврата: «порт занят» видно только по строке журнала."""
    assert summary.log_says_port_busy('error: couldn\'t bind HTTP server socket, port 43210')
    assert summary.log_says_port_busy("E addr in use: Address already in use")
    assert not summary.log_says_port_busy("error: failed to load model from disk")


def test_wait_ready_says_port_is_busy_not_engine_is_broken(tmp_path):
    """Занятый порт — это не «движок итогов не запустился» с английской строкой, а повод взять другой порт."""
    log = tmp_path / "llama-server.log"
    log.write_text("main: error: couldn't bind HTTP server socket, port 43210\n", encoding="utf-8")

    class Dead:
        returncode = 1

        @staticmethod
        def poll():
            return 1

    server = summary.LlamaServer.__new__(summary.LlamaServer)
    server._port = 43210
    server._process = Dead()
    server._log_path = log
    with pytest.raises(summary.PortBusyError, match="занял кто-то другой"):
        server.wait_ready(timeout=1)


def _chat_server(monkeypatch, payload, error=None):
    """LlamaServer без процесса: chat() ходит в подменённый opener."""
    import io
    import json as _json

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _Opener:
        def open(self, request, timeout=None):  # noqa: ARG002
            if error is not None:
                raise error
            return _Resp(_json.dumps(payload).encode("utf-8"))

    server = summary.LlamaServer.__new__(summary.LlamaServer)
    server._url = "http://127.0.0.1:9999"
    server.api_key = "key"
    monkeypatch.setattr(summary.net, "local_opener", lambda: _Opener())
    return server


def test_chat_malformed_answer_is_a_summary_error_not_a_crash(monkeypatch):
    # движок ответил JSON не той формы: раньше из chat() вылетал TypeError мимо SummaryError
    for payload in ({"choices": "строка"}, {"choices": [{"message": {"content": None}}]},
                    [1, 2], {"error": "boom"}):
        server = _chat_server(monkeypatch, payload)
        with pytest.raises(summary.SummaryError):
            server.chat("система", "пользователь")


def test_chat_null_content_is_not_the_word_none(monkeypatch):
    # content=None раньше превращался в текст «None» в итогах созвона
    server = _chat_server(monkeypatch, {"choices": [{"message": {"content": None}}]})
    with pytest.raises(summary.SummaryError, match="пустой ответ"):
        server.chat("система", "пользователь")


def test_chat_outage_is_explained_without_english(monkeypatch):
    import errno

    server = _chat_server(monkeypatch, None, error=OSError(errno.ECONNREFUSED, "Connection refused"))
    with pytest.raises(summary.SummaryError) as caught:
        server.chat("система", "пользователь")
    assert "Connection refused" not in str(caught.value)


def test_start_server_takes_another_port_when_the_free_one_was_seized(monkeypatch, tmp_path):
    """Между выбором свободного порта и запуском движка порт может занять любая программа.

    Раньше это заканчивалось сообщением «движок итогов не запустился» с английской строкой вместо итогов,
    хотя рядом был свободный порт: теперь запуск просто повторяется.
    """
    started = []

    class Server:
        def __init__(self, engine, model, threads=None, gpu=True):
            self.number = len(started)
            self.stopped = False
            started.append(self)

        def wait_ready(self, cancelled=None):
            if self.number == 0:  # первый порт заняли
                raise summary.PortBusyError(f"Порт {43210 + self.number} занял кто-то другой")

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(summary, "LlamaServer", Server)
    server = summary.start_server(tmp_path, tmp_path)

    assert len(started) == 2 and started[0].stopped and server is started[1]


def test_start_server_gives_up_clearly_when_every_port_is_seized(monkeypatch, tmp_path):
    class Server:
        def __init__(self, engine, model, threads=None, gpu=True):
            pass

        def wait_ready(self, cancelled=None):
            raise summary.PortBusyError("занят")

        def stop(self):
            pass

    monkeypatch.setattr(summary, "LlamaServer", Server)
    with pytest.raises(summary.SummaryError, match="свободный порт"):
        summary.start_server(tmp_path, tmp_path)


def test_default_llm_survives_none_ram():
    # неизвестная память (None) — модель по умолчанию, а не TypeError
    assert summary.default_llm(None) in {model.key for model in summary.CATALOG}


def test_fit_survives_garbage_ram():
    # нечисловая/бесконечная память раньше роняла TypeError/OverflowError: неизвестно — значит, не блокируем
    model = summary.CATALOG[0]
    assert summary.fit(model, "16")[0] == "ok"
    assert summary.fit(model, None)[0] == "ok"
    assert summary.fit(model, float("inf"))[0] == "ok"
    assert summary.fit(model, float("nan"))[0] == "ok"


def test_log_says_port_busy_survives_garbage():
    # нестрока из журнала движка — не «порт занят», а не AttributeError на lower
    assert summary.log_says_port_busy(None) is False
    assert summary.log_says_port_busy(123) is False


def test_fit_and_is_downloaded_survive_none_model():
    # модель не выбрана (None в каталоге) — не блокируем и не падаем на атрибутах
    assert summary.fit(None, 8) == ("ok", "")
    assert summary.is_downloaded(None) is False
    assert summary.is_downloaded(123) is False


def test_download_resumable_accepts_string_target(tmp_path):
    # путь строкой — нормализуем в Path до .part; дальше отмена срабатывает раньше сети
    target = str(tmp_path / "m.bin")
    with pytest.raises(summary.SummaryError, match="Отменено"):
        summary.download_resumable("https://huggingface.co/x", target, 0, "l", ("huggingface.co",),
                                   lambda _s: None, cancelled=lambda: True)


def test_fit_and_model_accessors_survive_garbage():
    from dataclasses import replace
    from types import SimpleNamespace

    # модель мусором: не блокируем запуск и не падаем на чужих полях
    assert summary.fit(object(), 8) == ("ok", "")
    assert summary.is_downloaded(SimpleNamespace(path="строка", size=1)) is False
    # поля модели мусором: размер 0, имя файла строкой, «зеркало» строкой не рассыпается в буквы
    odd = replace(summary.CATALOG[0], size="мусор", file=123, mirrors="зеркало")
    assert odd.size_mb == 0
    assert odd.path.name == "123"
    assert odd.urls == (odd.url,)


def test_summarize_and_template_format_survive_garbage():
    # сервер/текст/колбэки мусором: русский SummaryError или общий формат, а не сырые AttributeError/TypeError
    with pytest.raises(summary.SummaryError):
        summary.summarize(123, "текст", lambda s: None, lambda: False)
    with pytest.raises(summary.SummaryError):
        summary.summarize(None, None, 123, "x")
    assert summary.template_format([]) == summary.FORMAT
    assert summary.template_format(123) == summary.FORMAT
    assert summary.template_format(None) == summary.FORMAT


def test_split_transcript_and_clean_answer_survive_garbage():
    # текст/лимит мусором: пустой разговор и умолчание, а не AttributeError/TypeError
    assert summary.split_transcript(None) == []
    assert summary.split_transcript(123) == []
    assert summary.split_transcript("а\nб", limit="x") == ["а\nб"]
    assert summary.split_transcript("а\nб", limit=None) == ["а\nб"]
    assert summary.clean_answer(None) == ""
    assert summary.clean_answer(123) == ""
    assert summary.clean_answer([]) == ""


def test_llama_server_ctor_rejects_garbage_paths(tmp_path, monkeypatch):
    # пути движка мусором/отсутствуют: русский SummaryError, а не AttributeError/FileNotFoundError
    monkeypatch.setattr(summary, "LLM_DIR", tmp_path)
    with pytest.raises(summary.SummaryError):
        summary.LlamaServer(123, 456)
    with pytest.raises(summary.SummaryError):
        summary.LlamaServer(tmp_path / "нет-движка", tmp_path / "нет-модели")


# ---------- волна 3 (Q6): длина итогов ----------


def test_length_instruction_variants_and_garbage():
    # коротко/подробно — инструкции промпту; обычная длина и мусор — без инструкции
    assert summary.length_instruction("standard") == ""
    assert "очень коротко" in summary.length_instruction("short")
    assert "подробно" in summary.length_instruction("detailed")
    for junk in (None, 123, [], "марсианская"):
        assert summary.length_instruction(junk) == ""


def test_summarize_short_length_goes_to_the_prompt():
    server = FakeServer()
    summary.summarize(server, "[00:01] Я: Привет", length="short")
    assert "очень коротко" in server.prompts[0]


def test_summarize_default_length_adds_nothing():
    server = FakeServer()
    summary.summarize(server, "[00:01] Я: Привет")
    assert "очень коротко" not in server.prompts[0] and "подробно" not in server.prompts[0]


def test_long_summary_length_instruction_only_in_final_prompt():
    # волна 3: в пошаговом чтении инструкция длины заметкам не мешает; она — в финальной сборке
    server = FakeServer()
    long_text = "\n".join(f"[{i:02d}:00] Я: строка номер {i} с обсуждением релиза и сроков" for i in range(2000))
    assert len(summary.split_transcript(long_text)) > 1
    summary.summarize(server, long_text, length="detailed")
    assert len(server.prompts) > 2
    assert all("подробно" not in prompt for prompt in server.prompts[:-1])  # заметки по частям — без длины
    assert "подробно" in server.prompts[-1]


def test_cloud_summary_honours_short_length_setting(tmp_path, monkeypatch):
    # волна 3 (Q6): настройка длины итогов уходит в промпт и облачного пути
    from govorilka import assistant
    from govorilka.config import Settings
    from govorilka.controller import Controller

    sent = []

    def fake_stream(endpoint, messages, on_delta, cancelled=lambda: False, max_tokens=0):
        sent.append(messages)
        return "### Кратко\nОбсудили релиз."

    monkeypatch.setattr(assistant, "stream_chat", fake_stream)
    controller = Controller(
        _CloudListener(), Settings(transcripts_dir=str(tmp_path), summary_cloud=True, summary_length="short"),
        hotkeys=_CloudHotkeys(),
    )
    monkeypatch.setattr(
        controller, "assistant_endpoint", lambda: assistant.ChatEndpoint("https://api.openai.com/v1", "gpt-test", "key")
    )
    controller.transcript = Transcript(datetime(2026, 12, 19, 12, 0), "Планёрка")
    controller.transcript.add(Utterance("Я", 1, "Обсудим релиз", 2, "mic"))
    controller.last_file = tmp_path / "2026-12-19_12-00.md"
    controller.make_summary(lambda _s: None)
    assert "очень коротко" in sent[0][1]["content"]
