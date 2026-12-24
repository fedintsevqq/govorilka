"""Живой перевод реплик (LT-1): локальный ONNX-движок и пост-обработка терминов.

Локальная модель RU→EN поставляется каталогом моделей приложения (шаг 0 плана
`spec/live-translation-plan.md`): внутри бандла `model.onnx` (int8) и SentencePiece
`tokenizer.model`. Движок грузится лениво при первом переводе; отсутствие бандла или
библиотек — русская ошибка, а не падение записи: перевод — дополнение к транскрипту,
оригинал реплики всегда на месте.
"""

from __future__ import annotations

import hashlib
import io
import logging
import zipfile
from pathlib import Path

log = logging.getLogger(__name__)


class TranslateError(RuntimeError):
    """Перевод не получился: нет модели, не грузятся библиотеки, движок отказал."""


def _pairs_or_empty(pairs: object) -> list[tuple[str, str]]:
    """Пары (в исходнике, в переводе) мусором: оставляем только валидные строки."""
    if pairs is None or isinstance(pairs, (str, bytes)):
        return []
    try:
        items = list(pairs)  # type: ignore[arg-type]
    except TypeError:
        return []
    out: list[tuple[str, str]] = []
    for pair in items:
        if isinstance(pair, (tuple, list)) and len(pair) == 2 and all(isinstance(x, str) and x for x in pair):
            out.append((pair[0], pair[1]))
    return out


def fix_terms(source: object, translation: object, pairs: object) -> str:
    """Пост-обработка терминов: модель скопировала термин из исходника — ставим нужный вариант.

    Пара применяется только если первое есть в исходнике, а второго нет в переводе:
    уже правильный перевод не трогаем. Мусор на входе — перевод как есть (или пусто), не падение.
    """
    if not isinstance(translation, str):
        return ""
    if not isinstance(source, str) or not source:
        return translation
    out = translation
    source_fold = source.casefold()
    for needle, wanted in _pairs_or_empty(pairs):
        if needle.casefold() not in source_fold or wanted.casefold() in out.casefold():
            continue
        at = out.casefold().find(needle.casefold())
        if at >= 0:
            out = out[:at] + wanted + out[at + len(needle):]
    return out


def default_pairs() -> list[tuple[str, str]]:
    """Пары по умолчанию — канонические латинские термины глоссария: в переводе как есть."""
    try:
        from govorilka.glossary import canonical_terms

        return [(term, term) for term in canonical_terms()]
    except Exception:  # noqa: BLE001 — глоссарий недоступен: перевод без поправок, а не без перевода
        log.exception("Не прочитал термины глоссария для живого перевода")
        return []


def parse_catalog(entry: object) -> dict | None:
    """Проверка записи каталога модели перевода (LT-1 шаг 4).

    Годная запись: список ссылок только https с GitHub и честный SHA-256 из 64 hex-символов.
    Всё остальное (мусор, http, чужой хост, битая сумма) — None: модель не предлагаем, а не падаем.
    """
    if not isinstance(entry, dict):
        return None
    urls, sha = entry.get("urls"), entry.get("sha256")
    if not isinstance(urls, list) or not urls or not isinstance(sha, str):
        return None
    sha = sha.strip().lower()
    if len(sha) != 64 or any(ch not in "0123456789abcdef" for ch in sha):
        return None
    checked: list[str] = []
    for raw_url in urls:
        if not isinstance(raw_url, str):
            return None
        url = raw_url.strip()
        if not url.startswith("https://"):
            return None
        if url[len("https://"):].split("/", 1)[0] not in ("github.com", "raw.githubusercontent.com"):
            return None
        checked.append(url)
    return {"urls": checked, "sha256": sha}


def install_bundle(archive: object, dest_dir: object, sha256: object) -> Path:
    """Распаковка скачанного бандла модели перевода в каталог моделей (LT-1 шаг 4).

    Порядок: сначала сверка SHA-256, потом проверка всех путей архива (никаких `..` наружу),
    потом файлы. Битый архив ничего в месте назначения не трогает.
    """
    try:
        source = Path(archive)  # type: ignore[arg-type]
        dest = Path(dest_dir)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise TranslateError("Не указаны файлы модели перевода") from exc
    if not isinstance(sha256, str) or not sha256.strip():
        raise TranslateError("Нет контрольной суммы модели перевода")
    try:
        data = source.read_bytes()
    except OSError as exc:
        raise TranslateError("Не прочитал архив модели перевода") from exc
    if hashlib.sha256(data).hexdigest() != sha256.strip().lower():
        raise TranslateError("Не сошлась контрольная сумма модели перевода: скачивание повреждено, попробуйте ещё раз")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise TranslateError("Архив модели перевода повреждён") from exc
    names = [n for n in zf.namelist() if not n.endswith("/")]
    parts_list: list[list[str]] = []
    for name in names:
        parts = [p for p in name.replace("\\", "/").split("/") if p not in ("", ".")]
        if name.startswith(("/", "\\")) or ".." in parts or not parts:
            raise TranslateError("Архив модели перевода содержит опасные пути")
        parts_list.append(parts)
    # бандл мог лежать одним верхним каталогом (translation-ru-en/...) — его снимаем,
    # файлы должны лечь прямо в место назначения, где их ждёт LocalTranslator
    prefix = 1 if parts_list and all(len(p) > 1 and p[0] == parts_list[0][0] for p in parts_list) else 0
    rel = [tuple(p[prefix:]) for p in parts_list]
    flat = {p[-1] for p in rel}
    if "model.onnx" not in flat or "tokenizer.model" not in flat:
        raise TranslateError("В архиве модели перевода не хватает файлов model.onnx и tokenizer.model")
    dest.mkdir(parents=True, exist_ok=True)
    for name, parts in zip(names, rel, strict=True):
        target = dest.joinpath(*parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zf.read(name))
    return dest


class LocalTranslator:
    """Локальная MT-модель из каталога моделей: ONNX + SentencePiece, полностью офлайн."""

    lang = "en"  # LT-2: локальная модель — только RU→EN; язык перевода нужен реплике для подписи и файла

    def __init__(self, bundle_dir: object, pairs: object = None) -> None:
        try:
            directory = Path(bundle_dir)  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise TranslateError("Не указан каталог модели перевода") from exc
        self._model_file = directory / "model.onnx"
        self._tokenizer_file = directory / "tokenizer.model"
        if not self._model_file.is_file() or not self._tokenizer_file.is_file():
            raise TranslateError("Не нашёл файлы модели перевода: скачайте модель в настройках")
        self._pairs = pairs
        self._session = None
        self._sp = None

    def _load(self) -> None:
        if self._session is not None:
            return
        try:
            import onnxruntime
            import sentencepiece
        except Exception as exc:  # noqa: BLE001 — библиотек перевода нет: человеку по-русски, не ImportError
            raise TranslateError("Библиотеки перевода не загрузились") from exc
        processor = sentencepiece.SentencePieceProcessor()
        if not processor.Load(str(self._tokenizer_file)):
            raise TranslateError("Не прочитал токенизатор модели перевода")
        self._sp = processor
        self._session = onnxruntime.InferenceSession(str(self._model_file), providers=["CPUExecutionProvider"])

    def translate(self, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            return ""
        self._load()
        try:
            import numpy as np

            sp = self._sp
            ids = sp.Encode(text, out_type=int)
            input_ids = np.array([ids], dtype=np.int64)
            feeds = {"input_ids": input_ids, "attention_mask": np.ones_like(input_ids)}
            # жадное декодирование Marian-ONNX: шаг за шагом дописываем лучший токен
            generated: list[int] = []
            decoder_ids: list[int] = [sp.eos_id()]
            for _ in range(256):
                decoder = np.array([decoder_ids], dtype=np.int64)
                logits = self._session.run(None, {**feeds, "decoder_input_ids": decoder})[0]  # type: ignore[union-attr]
                nxt = int(np.argmax(logits[0, -1]))
                if nxt == sp.eos_id():
                    break
                generated.append(nxt)
                decoder_ids.append(nxt)
            decoded = sp.Decode(generated)
        except TranslateError:
            raise
        except Exception as exc:  # noqa: BLE001 — движок отказал на этой реплике: ошибка — вызывающему
            raise TranslateError("Не удалось выполнить перевод: модель отказала") from exc
        pairs = self._pairs if self._pairs is not None else default_pairs()
        return fix_terms(text, decoded if isinstance(decoded, str) else "", pairs)


class FakeTranslator:
    """Переводчик для тестов и отладки: словарь фраз, опционально — всегда ошибка."""

    def __init__(self, mapping: object = None, pairs: object = None, fail: bool = False, lang: object = "en") -> None:
        self._mapping = mapping if isinstance(mapping, dict) else {}
        self._pairs = pairs
        self._fail = bool(fail)
        self.lang = lang if lang in ("ru", "en") else "en"  # LT-2: язык «перевода» фейка; мусор — английский, как LT-1

    def translate(self, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            return ""
        if self._fail:
            raise TranslateError("Не удалось выполнить перевод: движок недоступен")
        mapped = self._mapping.get(text, text)
        pairs = self._pairs if self._pairs is not None else default_pairs()
        return fix_terms(text, mapped if isinstance(mapped, str) else "", pairs)


# ---------- облачный движок (LT-2) ----------

CLOUD_MAX_TOKENS = 1024  # реплика — десятки слов; с запасом на редкие длинные ответы провайдера
_TRANSLATE_SYSTEMS = {
    "ru-en": "You are a professional translator RU→EN. Translate the user's Russian text into English. "
             "Reply with the translation only: no explanations, no quotation marks. "
             "Keep proper names, numbers and dates unchanged.",
    "en-ru": "You are a professional translator EN→RU. Translate the user's English text into Russian. "
             "Reply with the translation only: no explanations, no quotation marks. "
             "Keep proper names, numbers and dates unchanged.",
}
_QUOTE_PAIRS = (("«", "»"), ('"', '"'), ("'", "'"))


def _unquote(text: str) -> str:
    """Облако обернуло весь ответ в кавычки — снимаем одну внешнюю пару, остальное не трогаем."""
    text = text.strip()
    for opening, closing in _QUOTE_PAIRS:
        if len(text) >= 2 and text.startswith(opening) and text.endswith(closing) and closing not in text[1:-1]:
            return text[1:-1].strip()
    return text


class CloudTranslator:
    """Облачный перевод по ключу пользователя (LT-2): тот же провайдер, что у подсказок (API_PRESETS).

    Текст реплик уходит провайдеру — движок включается только явным выбором человека в настройках
    (translate_engine=cloud, предупреждение FR-T7 показывает окно настроек). Интерфейс как у
    LocalTranslator; `chat` подменяется в тестах, в бою — ApiChat по ChatEndpoint.
    """

    def __init__(self, endpoint: object = None, direction: object = "ru-en", pairs: object = None, chat: object = None) -> None:
        self._direction = direction if isinstance(direction, str) and direction in _TRANSLATE_SYSTEMS else "ru-en"
        self.lang = "ru" if self._direction == "en-ru" else "en"  # язык перевода — для подписи в файле и ленте
        self._endpoint = endpoint
        self._pairs = pairs
        self._chat = chat if callable(chat) else None

    def _chat_call(self):  # noqa: ANN202 — callable провайдера или фейка, общий тип тут не нужен
        if self._chat is not None:
            return self._chat
        from govorilka import assistant

        if not isinstance(self._endpoint, assistant.ChatEndpoint):
            raise TranslateError("Облачный перевод не настроен: укажите провайдера в настройках, раздел «Подсказки в звонке»")
        return assistant.ApiChat(self._endpoint).chat

    def translate(self, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            return ""
        from govorilka.assistant import AssistantError

        try:
            reply = self._chat_call()(_TRANSLATE_SYSTEMS[self._direction], text, CLOUD_MAX_TOKENS)
        except TranslateError:
            raise
        except AssistantError as exc:  # провайдер отказал по-человечески — тем же текстом человеку
            raise TranslateError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 — сеть недоступна: переводчику — русская ошибка, не падение воркера
            raise TranslateError("Облачный перевод не удался: проверьте интернет и ключ API") from exc
        if not isinstance(reply, str) or not reply.strip():
            raise TranslateError("Облачный перевод вернул пустой ответ: попробуйте повторить")
        pairs = self._pairs if self._pairs is not None else default_pairs()
        return fix_terms(text, _unquote(reply), pairs)
