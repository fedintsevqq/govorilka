"""Экспорт MT-модели RU→EN в бандл Говорилки (LT-1, шаг 0): model.onnx (int8) + tokenizer.model.

Запуск на машине пользователя:
  python tools/export_translation_onnx.py --model out/opus-ru-en --out bundle/ru-en

Печатает переводы контрольных фраз, медианную задержку и SHA-256 файла модели —
эти строки нужны для записи в каталоге моделей приложения.
"""

from __future__ import annotations

import argparse
import hashlib
import statistics
import sys
import time
from pathlib import Path

FIXTURES = [
    "бюджет принят",
    "мы обсудили деплой в Kubernetes, дедлайн в пятницу в 15:00",
    "итого две тысячи рублей, это 2 000",
    "Анна сказала, что встреча в понедельник",
    "спасибо, до связи",
]

_TOKENIZER_FILES = ("spiece.model", "tokenizer.model", "source.spm", "spm.model")


def main() -> None:
    parser = argparse.ArgumentParser(description="Экспорт MT-модели RU→EN в ONNX-бандл Говорилки")
    parser.add_argument("--model", default="out/opus-ru-en", help="чекпоинт или HF-id бейзовой модели")
    parser.add_argument("--out", default="bundle/ru-en", help="куда положить model.onnx и tokenizer.model")
    parser.add_argument("--no-quantize", action="store_true", help="без int8: оставить fp32 (больше файл, быстрее на GPU)")
    args = parser.parse_args()

    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    tokenizer = AutoTokenizer.from_pretrained(args.model)
    model = AutoModelForSeq2SeqLM.from_pretrained(args.model)
    model.config.use_cache = False
    model.eval()

    class _LogitsOnly(torch.nn.Module):
        """Обёртка: экспортёру нужен чистый тензор logits, а не ModelOutput."""

        def __init__(self, module):
            super().__init__()
            self.module = module

        def forward(self, input_ids, attention_mask, decoder_input_ids):
            return self.module(input_ids=input_ids, attention_mask=attention_mask, decoder_input_ids=decoder_input_ids).logits

    dummy = tokenizer(["Привет, это проверка"], return_tensors="pt")
    decoder_dummy = torch.full((1, 1), int(model.config.decoder_start_token_id or model.config.eos_token_id), dtype=torch.long)
    fp32_path = out_dir / "model_fp32.onnx"
    with torch.no_grad():
        torch.onnx.export(
            _LogitsOnly(model),
            (dummy["input_ids"], dummy["attention_mask"], decoder_dummy),
            str(fp32_path),
            input_names=["input_ids", "attention_mask", "decoder_input_ids"],
            output_names=["logits"],
            dynamic_axes={
                "input_ids": {0: "batch", 1: "seq"},
                "attention_mask": {0: "batch", 1: "seq"},
                "decoder_input_ids": {0: "batch", 1: "tgt"},
                "logits": {0: "batch", 1: "tgt"},
            },
            opset_version=14,
        )

    target = out_dir / "model.onnx"
    if args.no_quantize:
        fp32_path.replace(target)
    else:
        from onnxruntime.quantization import quantize_dynamic

        quantize_dynamic(str(fp32_path), str(target))
        fp32_path.unlink(missing_ok=True)

    # Файл токенизатора: сохраняем в темп и забираем оттуда (имя у SentencePiece стабильно не бывает)
    tmp_dir = out_dir / "_tokenizer"
    tokenizer.save_pretrained(str(tmp_dir))
    found = next((tmp_dir / name for name in _TOKENIZER_FILES if (tmp_dir / name).is_file()), None)
    if found is None:
        raise SystemExit(f"Не нашёл файл токенизатора среди {list(tmp_dir.iterdir())}: проверьте тип модели")
    (out_dir / "tokenizer.model").write_bytes(found.read_bytes())
    for extra in tmp_dir.iterdir():
        extra.unlink()
    tmp_dir.rmdir()

    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    print(f"Бандл: {target} ({target.stat().st_size // 1_000_000} МБ) sha256={digest}")
    print(f"Токенизатор: {out_dir / 'tokenizer.model'}")

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from govorilka.translate import LocalTranslator

    translator = LocalTranslator(out_dir)
    times = []
    for phrase in FIXTURES:
        started = time.perf_counter()
        translated = translator.translate(phrase)
        times.append((time.perf_counter() - started) * 1000)
        print(f"  {phrase!r} -> {translated!r} ({times[-1]:.0f} мс)")
    print(f"Медиана перевода реплики: {statistics.median(times):.0f} мс (норма спеки: медиана ≤ 3000 мс)")


if __name__ == "__main__":
    main()
