"""Живой перевод реплик (LT-1): локальный ONNX-движок и пост-обработка терминов.

Локальная модель RU→EN поставляется каталогом моделей приложения (шаг 0 плана
`spec/live-translation-plan.md`): внутри бандла `model.onnx` (int8) и SentencePiece
`tokenizer.model`. Движок грузится лениво при первом переводе; отсутствие бандла или
библиотек — русская ошибка, а не падение записи: перевод — дополнение к транскрипту,
оригинал реплики всегда на месте.
"""

from __future__ import annotations

import logging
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


class LocalTranslator:
    """Локальная MT-модель из каталога моделей: ONNX + SentencePiece, полностью офлайн."""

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

    def __init__(self, mapping: object = None, pairs: object = None, fail: bool = False) -> None:
        self._mapping = mapping if isinstance(mapping, dict) else {}
        self._pairs = pairs
        self._fail = bool(fail)

    def translate(self, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            return ""
        if self._fail:
            raise TranslateError("Не удалось выполнить перевод: движок недоступен")
        mapped = self._mapping.get(text, text)
        pairs = self._pairs if self._pairs is not None else default_pairs()
        return fix_terms(text, mapped if isinstance(mapped, str) else "", pairs)
