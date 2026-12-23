"""Распознавание речи моделью GigaAM через onnx-asr (без PyTorch, на CPU)."""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

import numpy as np

from govorilka import asr_models, models
from govorilka.config import SAMPLE_RATE

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Recognition:
    """Результат распознавания одной фразы: текст и (когда модель даёт) уверенность по токенам."""

    text: str
    tokens: tuple[str, ...] | None = None
    logprobs: tuple[float, ...] | None = None


class RecognizerError(RuntimeError):
    pass


class Recognizer:
    """Одна модель на всё приложение; вызовы из разных потоков идут по очереди."""

    def __init__(self, model_name: str, on_status: models.StatusCallback = lambda _: None) -> None:
        import onnx_asr  # тяжёлый импорт, грузим только когда нужен

        try:
            ref = asr_models.parse(model_name)
            models.ensure_downloaded("asr", model_name, "модель распознавания", on_status)
            on_status("Загружаю модель распознавания…")
            self._model = onnx_asr.load_model(
                ref.load_name, ref.local_dir, quantization=ref.quantization, providers=models.CPU
            )
        except asr_models.ModelError as exc:  # уже по-русски и с именем недостающего файла
            raise RecognizerError(str(exc)) from exc
        except Exception as exc:  # onnx-asr бросает свои исключения и ошибки сети
            log.exception("Модель %s не загрузилась", model_name)
            raise RecognizerError(
                f"Не загрузил модель {asr_models.display_name(model_name)}: "
                "не получилось прочитать её файлы. Проверьте интернет и свободное место на диске"
            ) from exc
        # Сессии onnxruntime можно вызывать из нескольких потоков сразу (проверено: результат тот же),
        # поэтому микрофон и собеседники распознаются параллельно. Счётчик нужен только черновикам.
        self._busy = 0
        self._busy_lock = threading.Lock()
        self.model_name = model_name

    def transcribe(self, audio: np.ndarray, skip_if_busy: bool = False) -> str | None:
        """Текст фразы. skip_if_busy — для черновиков: если модель уже занята, вернуть None и не ждать."""
        result = self.transcribe_detailed(audio, skip_if_busy=skip_if_busy)
        return None if result is None else result.text

    def transcribe_detailed(self, audio: np.ndarray, skip_if_busy: bool = False) -> Recognition | None:
        """Фраза с уверенностью модели по токенам (когда модель её отдаёт)."""
        try:
            audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        except (TypeError, ValueError):
            return Recognition("")  # мусор вместо звука — как слишком короткий: пусто, а не AttributeError на size
        if audio.size < SAMPLE_RATE // 10:
            return Recognition("")
        with self._busy_lock:
            if skip_if_busy and self._busy:
                return None
            self._busy += 1
        try:
            model = self._model
            try:
                detailed = model.with_timestamps()  # тот же прогон, но с токенами и logprob
            except Exception:  # noqa: BLE001 — у кастомных моделей может не быть такого режима: работаем как раньше
                detailed = None
            if detailed is not None:
                result = detailed.recognize(audio.astype(np.float32, copy=False), sample_rate=SAMPLE_RATE)
                text = getattr(result, "text", result)  # некоторые модели отдают просто строку
                text = "" if text is None else str(text).strip()  # text=None — тишина, а не слово «None»
                try:  # токены/вероятности мусором: просто текст, а не ValueError/TypeError наружу
                    tokens = tuple(result.tokens) if getattr(result, "tokens", None) else None
                except (TypeError, ValueError):
                    tokens = None
                try:
                    logprobs = tuple(float(p) for p in result.logprobs) if getattr(result, "logprobs", None) else None
                except (TypeError, ValueError):
                    logprobs = None
                if tokens is not None and logprobs is not None and len(tokens) != len(logprobs):
                    tokens = logprobs = None
                return Recognition(text, tokens, logprobs)
            text = model.recognize(audio.astype(np.float32, copy=False), sample_rate=SAMPLE_RATE)
        finally:
            with self._busy_lock:
                self._busy -= 1
        return Recognition("" if text is None else str(text).strip())
