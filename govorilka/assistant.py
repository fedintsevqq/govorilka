"""Подсказки в звонке: нейросеть слушает вопросы собеседника и сразу предлагает ответ.

Отдельная функция, выключена по умолчанию. Включается в настройках, раздел «Подсказки в звонке».

Откуда ответ:
- локальная модель (llama.cpp, та же, что пишет итоги): разговор не покидает компьютер;
- API по вашему ключу: OpenAI, DeepSeek, OpenRouter, Claude или свой адрес, совместимый с OpenAI. Быстрее и умнее,
  но вопрос и последние реплики уходят провайдеру.

И llama-server, и эти провайдеры понимают один и тот же запрос /v1/chat/completions, поэтому клиент один.
Ответ приходит по кусочкам (stream): первые слова видны через секунду-две, не дожидаясь конца.

Вопрос узнаём по знаку «?», по просьбе в любой части фразы («по поводу сметы подскажите…») и по вопросительным
словам — не только в начале («хочу узнать, когда дедлайн»). Если вопрос не распознался, кнопка «Ответить» в окне
подсказок отвечает на последнюю фразу собеседника.
"""

from __future__ import annotations

import json
import logging
import queue
import re
import threading
import urllib.request
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from govorilka import glossary, net, search

log = logging.getLogger(__name__)

CONTEXT_LINES = 24  # сколько последних реплик видит модель: хватает на ход разговора, а лишние реплики только отвлекают
RELEVANT_LINES = 8  # сколько реплик из всего разговора подбирать по теме вопроса
MAX_CONTEXT_LINES = 400  # весь разговор помним для подбора реплик по теме (последние 400 реплик — минут 40)
ANSWER_TOKENS = 260
TIMEOUT_S = 120
SECRET_NAME = "assistant-api-key"  # noqa: S105 — это имя записи в связке ключей, а не секрет

QUESTION_WORDS = (
    "как", "какой", "какая", "какое", "какие", "каким", "какую", "почему", "зачем", "когда", "где", "куда", "откуда",
    "сколько", "что", "чем", "кто", "кому", "кого", "чей", "чья", "который", "которая", "которое", "которые",
    "которого", "которой", "которым", "которыми", "которых", "можете", "можешь", "могли", "расскажите",
    "расскажи", "объясните", "объясни", "опишите", "назовите", "приведите", "подскажите", "подскажи",
    "есть ли", "был ли", "была ли",
    "правда ли", "а если", "а вы", "а ты", "вы когда-нибудь", "давай обсудим", "давайте обсудим",
)
REQUEST_WORDS = ("расскажите", "расскажи", "расскажете", "объясните", "объясни", "опишите", "назовите", "назови",
                 "приведите", "поделитесь", "подскажите", "подскажи", "подскажете", "скажите", "скажи", "скажете",
                 "можете рассказать", "можете объяснить", "можете сказать",
                 "напомни", "напомните", "уточни", "уточните", "уточнить", "повтори", "повторите")
# развёрнутые вопросы: по ним узнаём вопрос без знака в конце и не в начале фразы («не могли бы уточнить сроки»)
QUESTION_PHRASES = (
    "что такое", "что значит", "что означает", "что если", "а что если",
    "не могли бы", "не могла бы", "не могли б", "могли бы", "можете ли", "можешь ли", "будете ли",
    "правда ли", "не правда ли", "как насчёт", "как насчет", "почему бы", "а если",
    "можно ли", "нельзя ли", "возможно ли", "следует ли", "стоит ли", "нужно ли", "надо ли", "есть ли",
)
# вопросительное слово не в начале фразы: «хочу узнать, когда дедлайн». «что» и «как» сюда не входят —
# в середине фразы они обычно просто связывают слова («не знаю, что делать» — это не вопрос)
STRONG_WORDS = frozenset({
    "когда", "почему", "зачем", "где", "куда", "откуда", "сколько",
    "какой", "какая", "какое", "какие", "каким", "какую", "каком", "чей", "чья", "чьи",
})
# после этих слов вопросительное слово — условие или воспоминание, а не вопрос: «мы решили, когда закончим»
_STATEMENT_BEFORE = frozenset({
    "знаю", "знаем", "решили", "решил", "решила", "помню", "понял", "поняла", "думаю", "думает",
    "сказал", "сказала", "уверен", "уверена", "спросил", "спросила", "жду", "ждем", "ждём",
})
_SOFT_OPEN, _SOFT_AFTER = frozenset({"как", "что"}), frozenset({"бы", "всегда", "будто", "то"})
_EXCLAIM = frozenset({"как", "что"})  # с точкой в конце «Как классно прошло.» — восклицание, а не вопрос
_WORD = re.compile(r"[а-яёa-z\-]+", re.IGNORECASE)
# приветствие и частицы в начале фразы: «Добрый день! Подскажите…», «А сколько…», «Ну скажи…»
_INTRO_PREFIX = re.compile(
    r"^(?:(?:приветствую(?:\s+(?:всех|вас))?|привет|здравствуй|здравствуйте|добрый\s+день|доброе\s+утро|добрый\s+вечер|доброго\s+времени|хай|салют)"
    r"\s*[,!.…-]?\s*|(?:(?:а|и|ну|так|вот|э)\s+)+|(?:скажи(?:те)?)\s*,\s*)+",
    re.IGNORECASE,
)
# просьба или развёрнутый вопрос — где бы они ни стояли во фразе; между словами — любые пробелы и запятые
_REQUEST_RE = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in REQUEST_WORDS) + r")\b", re.IGNORECASE)
_PHRASE_RE = re.compile(
    r"\b(?:" + "|".join(r"\s+".join(re.escape(word) for word in p.split()) for p in QUESTION_PHRASES) + r")\b",
    re.IGNORECASE,
)  # каждое слово экранируем отдельно: re.escape всей фразы ставит `\` перед пробелом, и замена давала `\\s` — литеральный бэкслеш


def is_question(text: str) -> bool:
    """Похоже ли на вопрос: знак «?», просьба или вопросительное слово — где бы оно ни стояло.

    Расспрос без знака в конце («Когда дедлайн») и просьба в середине фразы («по поводу сметы подскажите…») —
    это вопрос; «Как классно прошло.» и «мы решили, когда закончим» — нет.
    """
    if not isinstance(text, str):
        return False
    clean = text.strip()
    if len(clean) < 6:
        return False
    if clean.rstrip("»\"').").endswith("?"):
        return True
    if _REQUEST_RE.search(clean) or _PHRASE_RE.search(clean):
        return True
    words = [w.lower() for w in _WORD.findall(clean)]
    # «Ага, давай», «Ну расскажи» — короткое согласие послушать: это приглашение говорить, а не болтовня;
    # одних «да» и «ага» недостаточно (молчим), и «Давай до пятницы» — про срок, а не про рассказ
    if 2 <= len(words) <= 3 and words[0] in {"ага", "да", "ну", "угу", "окей", "давай", "давайте"} and words[-1] in {
        "давай", "давайте", "рассказывай", "расскажи", "расскажите", "объясняй", "объясни", "объясните",
    }:
        return True
    # вступление не должно маскировать вопрос: «А сколько стоит доставка», «Добрый день! Подскажите…»
    spoken = _INTRO_PREFIX.sub("", clean).strip()
    head_words = [w.lower() for w in _WORD.findall(spoken)]
    if not head_words:
        return False
    # «как бы то ни было», «что бы там ни было» — не вопрос, даже без знака в конце
    soft_open = head_words[0] in _SOFT_OPEN and len(head_words) > 1 and head_words[1] in _SOFT_AFTER
    head = " ".join(head_words[:3])
    # Модель ставит «?» сама; без знака вопрос — по вопросительному слову в начале фразы. С точкой в конце
    # «как …» и «что …» — восклицание («Как классно прошло.»), их вопросом считаем только без точки.
    trailing = clean.rstrip("»\"')")
    if not soft_open and any(head == w or head.startswith(w + " ") for w in QUESTION_WORDS):
        if not (trailing.endswith((".", "!")) and head_words[0] in _EXCLAIM):
            return True
    # слово не в начале, а рядом с ним: «хочу узнать, когда дедлайн» — тоже вопрос
    for index, word in enumerate(head_words[1:4], start=1):
        if word in STRONG_WORDS and head_words[index - 1] not in _STATEMENT_BEFORE:
            return True
    return False


# ---------- провайдеры ----------


@dataclass(frozen=True)
class ApiPreset:
    key: str
    title: str
    base_url: str
    model: str  # модель по умолчанию; можно поменять в настройках
    hint: str


API_PRESETS = [
    ApiPreset("openai", "OpenAI (ChatGPT)", "https://api.openai.com/v1", "gpt-4o-mini", "Ключ: platform.openai.com → API keys"),
    ApiPreset("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", "Ключ: platform.deepseek.com → API keys"),
    ApiPreset("openrouter", "OpenRouter (сотни моделей)", "https://openrouter.ai/api/v1", "openai/gpt-4o-mini",
              "Ключ: openrouter.ai → Keys. Модель — любая из их каталога"),
    ApiPreset("anthropic", "Claude (Anthropic)", "https://api.anthropic.com/v1", "claude-haiku-5-5",
              "Ключ: console.anthropic.com → API keys. Через совместимый с OpenAI адрес"),
    ApiPreset("custom", "Свой адрес", "", "", "Любой сервис, совместимый с OpenAI: адрес вида https://…/v1"),
]
PRESETS_BY_KEY = {preset.key: preset for preset in API_PRESETS}


class AssistantError(RuntimeError):
    """Ответ не получился: текст показываем человеку."""


@dataclass(frozen=True)
class ChatEndpoint:
    base_url: str  # …/v1
    model: str
    api_key: str = ""

    @property
    def is_local(self) -> bool:
        return net.is_loopback(self.base_url)


class ApiChat:
    """Разговор с провайдером по ключу API одним запросом: тот же интерфейс chat(), что у llama-server итогов.

    Так итоги можно считать через summary.summarize, подменив только источник ответов: на слабом компьютере
    нейросеть по ключу отвечает за секунды и точнее маленькой локальной модели.
    """

    def __init__(self, endpoint: ChatEndpoint, cancelled: Callable[[], bool] = lambda: False) -> None:
        self._endpoint = endpoint
        self._cancelled = cancelled

    def chat(self, system: str, user: str, max_tokens: int = ANSWER_TOKENS) -> str:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        return stream_chat(self._endpoint, messages, lambda _partial: None, self._cancelled, max_tokens=max_tokens)


def stream_chat(
    endpoint: ChatEndpoint,
    messages: list[dict[str, str]],
    on_delta: Callable[[str], None],
    cancelled: Callable[[], bool] = lambda: False,
    max_tokens: int = ANSWER_TOKENS,
) -> str:
    """Запрос /chat/completions с stream=true. Каждый кусочек текста — в on_delta. Возвращает весь ответ."""
    if not isinstance(endpoint, ChatEndpoint):
        raise AssistantError("Не настроен адрес нейросети: ответы помощника недоступны")  # адрес мусором, а не AttributeError на is_local
    if not isinstance(endpoint.base_url, str):
        raise AssistantError("Не настроен адрес нейросети: ответы помощника недоступны")  # значение адреса мусором — тот же отказ, а не AttributeError на startswith
    on_delta = on_delta if callable(on_delta) else (lambda _p: None)
    cancelled = cancelled if callable(cancelled) else (lambda: False)
    if not endpoint.is_local and not endpoint.base_url.startswith("https://"):
        raise AssistantError("Адрес API должен начинаться с https://: ключ нельзя отправлять открытым текстом")
    body = {"messages": messages, "stream": True, "temperature": 0.3, "max_tokens": max_tokens}
    if endpoint.model:
        body["model"] = endpoint.model
    headers = {"Content-Type": "application/json", "Accept": "text/event-stream", "User-Agent": "Govorilka"}
    if endpoint.api_key:
        headers["Authorization"] = f"Bearer {endpoint.api_key}"
        headers["x-api-key"] = endpoint.api_key  # Anthropic в режиме совместимости принимает и так
    request = urllib.request.Request(endpoint.base_url.rstrip("/") + "/chat/completions",
                                     data=json.dumps(body).encode("utf-8"), headers=headers)
    parts: list[str] = []
    try:
        opener = net.local_opener() if endpoint.is_local else net.api_opener(net.ssl_context())
        with opener.open(request, timeout=TIMEOUT_S) as response:
            for raw in response:
                if cancelled():
                    break
                line = raw.decode("utf-8", "replace").strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    choice = json.loads(data)["choices"][0]
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    continue  # провайдер прислал не тот JSON — кадр пропускаем, а не умираем
                if not isinstance(choice, dict):
                    continue  # choices[0] пришёл не объектом (строка/список): .get на нём ронял поток подсказок
                raw_delta = choice.get("delta")
                delta = (raw_delta.get("content") if isinstance(raw_delta, dict) else None) or ""
                if not isinstance(delta, str):
                    continue  # content пришёл не строкой (список/объект): склейка упала бы на типах
                if delta:
                    parts.append(delta)
                    on_delta("".join(parts))
    except urllib.error.HTTPError as exc:
        try:
            detail = exc.read()   # у пустой ошибки разные Python подкладывают и bytes, и str
            detail = detail.decode("utf-8", "replace") if isinstance(detail, bytes) else str(detail)
            detail = detail[:300]
        except OSError:  # сервер оборвал соединение, не дослав пояснение: обойдёмся кодом ответа
            detail = ""
        if exc.code in (401, 403):
            raise AssistantError("Ключ API не подошёл: проверьте его в настройках") from exc
        if exc.code == 404:
            raise AssistantError(f"Модель или адрес не найдены: {endpoint.model or endpoint.base_url}") from exc
        if exc.code == 429:
            raise AssistantError("Провайдер ограничил запросы или закончились деньги на счёте") from exc
        if 300 <= exc.code < 400:
            raise AssistantError("Сервис перенаправляет запрос на другой адрес, а ключ туда не отправляется. "
                                 "Укажите в настройках точный адрес API") from exc
        raise AssistantError(f"Провайдер ответил ошибкой {exc.code}: {detail}") from exc
    except OSError as exc:
        if parts:  # ответ уже начал приходить: обрыв связи не должен стирать готовые фразы
            return strip_thinking("".join(parts))
        log.info("Нет связи с провайдером подсказок: %s", exc)  # английский текст ОС — только в журнал
        raise AssistantError(f"Нет связи с {'моделью' if endpoint.is_local else 'провайдером'}: "
                             "проверьте интернет и адрес в настройках") from exc
    return strip_thinking("".join(parts))


def strip_thinking(text: str) -> str:
    if not isinstance(text, str):
        return ""
    # закрывающий тег может не прийти (ответ оборвали на середине размышлений) — вырезаем и недописанное
    return re.sub(r"<think>.*?(?:</think>|$)", "", text, flags=re.DOTALL).strip()


# ---------- запрос ----------

SYSTEM = (
    "Ты подсказываешь человеку прямо во время созвона. Собеседник задал вопрос, и человеку нужен ответ сейчас. "
    "Отвечай строго на этот вопрос, а не на предыдущие темы разговора. "
    "Напиши ответ, который можно сказать вслух: от первого лица, по-русски, сразу с главного, 2–4 предложения "
    "или до 4 коротких пунктов, без вступлений вроде «Конечно!». "
    "Опираться только на разговор и сведения из запроса: если ответ уже прозвучал — повтори его теми же фактами; "
    "если в разговоре этого не обсуждали — честно скажи, что данных нет, и предложи уточнить вопрос. "
    "Не выдумывай цифры, имена и даты."
)


def build_messages(question: str, context: list[str], profile: str) -> list[dict[str, str]]:
    """Вопрос — первым, разговор — справкой после: маленькая модель иначе отвечает про контекст, а не про вопрос.

    В контекст попадают и реплики по теме вопроса из всего разговора (а не только последние): собеседник
    спрашивает про то, что обсуждали в начале, — модель должна это видеть.
    """
    profile = profile if isinstance(profile, str) else ""
    context = [line for line in context if isinstance(line, str)] if isinstance(context, (list, tuple)) else []
    about = f"Сведения о человеке и теме:\n{profile.strip()}\n\n" if profile.strip() else ""
    history = "\n".join(context[-CONTEXT_LINES:])
    earlier = context[: -CONTEXT_LINES] if len(context) > CONTEXT_LINES else []
    picked = "\n".join(search.relevant_lines(question, earlier, limit=RELEVANT_LINES))
    topic = f"Из разговора по теме вопроса:\n{picked}\n\n" if picked else ""
    terms = glossary.terms(f"{question}\n{history}\n{picked}")
    spelling = f"Так правильно писать термины: {', '.join(terms[:8])}.\n\n" if terms else ""
    return [
        {"role": "system", "content": SYSTEM},
        {"role": "user", "content": f"Вопрос собеседника: {question}\n\n{about}{spelling}{topic}Разговор (последние реплики, для справки):\n{history}"},
    ]


# ---------- помощник на время записи ----------


Event = Callable[[str, str], None]  # (вид, текст): ready / question / answer / done / error / status


class CallAssistant:
    """Живёт, пока идёт запись. Принимает готовые фразы, на вопросы собеседника отвечает по одному, свежий важнее."""

    def __init__(self, connect: Callable[[Callable[[], bool]], ChatEndpoint], profile: str, on_event: Event,
                 auto: bool = True, stop_server: Callable[[], None] = lambda: None) -> None:
        self._connect = connect  # получает «остановлены ли подсказки»: долгую загрузку модели можно прервать
        self._profile = profile if isinstance(profile, str) else ""
        self._on_event = on_event if callable(on_event) else lambda _kind, _text: None
        self._auto = auto
        self._stop_server = stop_server
        self._endpoint: ChatEndpoint | None = None
        self._context: deque[str] = deque(maxlen=MAX_CONTEXT_LINES)  # помним весь разговор: реплики подбираются по теме
        self._last_other = ""
        # вопрос и его контекст — одна запись: контекст одного вопроса («Вокс, что решили?»)
        # не прилипает к следующему, когда воркер берёт самый свежий из очереди
        self._questions: queue.Queue[tuple[str, list[str] | None] | None] = queue.Queue(maxsize=8)
        self._generation = 0  # номер текущего вопроса: новый вопрос обрывает ответ на старый
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._worker = threading.Thread(target=self._run, name="call-assistant", daemon=True)

    def start(self) -> None:
        self._worker.start()

    def feed(self, speaker: str, text: str, from_other: bool) -> None:
        """Готовая фраза из записи. from_other — сказал собеседник (а не вы)."""
        if not isinstance(text, str) or not text.strip():
            return  # фраза не строкой: пропускаем, подсказки не должны падать на мусоре
        with self._lock:
            self._context.append(f"{speaker}: {text.strip()}")
            if from_other:
                self._last_other = text.strip()
        if from_other and self._auto and is_question(text):
            self._ask(text.strip())

    def retract(self, speaker: str, text: str) -> None:
        """Убирает уже показанную реплику из контекста (например, эхо, опознанное задним числом)."""
        if not isinstance(text, str):
            return
        line = f"{speaker}: {text.strip()}".casefold()
        with self._lock:
            for index in range(len(self._context) - 1, -1, -1):
                if self._context[index].casefold() == line:
                    del self._context[index]
                    break
            if self._last_other.casefold() == text.strip().casefold():
                self._last_other = ""

    def answer_last(self) -> bool:
        """Кнопка «Ответить»: ответ на последнюю фразу собеседника, даже если она не похожа на вопрос."""
        with self._lock:
            last = self._last_other
        if not last:
            return False
        self._ask(last)
        return True

    def ask_context(self, question: str, context: list[str]) -> None:
        """Вопрос по заданному контексту (этап 1: «Вокс, что решили?» — последние две минуты).

        Контекст разговора целиком не нужен: контроллер сам нарезал последние реплики.
        Берётся только на этот вопрос; следующий пойдёт по обычному контексту звонка.
        """
        pending = [line for line in context if isinstance(line, str)] if isinstance(context, (list, tuple)) else []
        self._ask(question if isinstance(question, str) else "", pending or None)

    def _ask(self, question: str, context: list[str] | None = None) -> None:
        item = (question, context)
        with self._lock:
            self._generation += 1
        try:
            self._questions.put_nowait(item)
        except queue.Full:  # свежий вопрос важнее старых в очереди: самый старый вытесняется
            try:
                self._questions.get_nowait()
            except queue.Empty:
                pass
            try:
                self._questions.put_nowait(item)
            except queue.Full:
                pass  # очередь разобрали быстрее, чем успели положить: вопрос потерян, не падаем

    def stop(self) -> None:
        self._closed.set()
        try:  # очередь может быть полной (поток умер): сначала очищаем, потом кладём None — иначе stop() повиснет
            while True:
                self._questions.get_nowait()
        except queue.Empty:
            pass
        try:
            self._questions.put_nowait(None)
        except queue.Full:
            pass
        with self._lock:
            self._generation += 1  # обрывает текущий ответ

    def _run(self) -> None:
        try:
            self._on_event("status", "Подключаю нейросеть…")
            self._endpoint = self._connect(self._closed.is_set)
            if self._closed.is_set():
                return
            self._on_event("ready", "")
            while not self._closed.is_set():
                item = self._questions.get()
                if item is None:
                    break
                question, context = item
                while not self._questions.empty():  # пока отвечали, пришли новые: берём самый свежий
                    newer = self._questions.get_nowait()
                    if newer is None:
                        return
                    question, context = newer
                self._answer(question, context)
        except Exception as exc:  # noqa: BLE001 — модель не запустилась, нет ключа: человек должен узнать
            if self._closed.is_set():  # подсказки выключили, пока модель готовилась: это не ошибка
                return
            log.exception("Подсказки не запустились")
            self._on_event("error", str(exc))
        finally:
            self._stop_server()

    def _answer(self, question: str, context: list[str] | None = None) -> None:
        with self._lock:
            generation = self._generation
            lines = list(context) if context is not None else list(self._context)
        stale = lambda: self._generation != generation or self._closed.is_set()  # noqa: E731
        self._on_event("question", question)
        try:
            text = stream_chat(self._endpoint, build_messages(question, lines, self._profile),  # type: ignore[arg-type]
                               lambda partial: None if stale() else self._on_event("answer", strip_thinking(partial)),
                               stale)
        except AssistantError as exc:
            if not stale():
                self._on_event("error", str(exc))
            return
        if not stale():
            self._on_event("done", text)
