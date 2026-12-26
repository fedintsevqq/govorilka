"""Дообучение MT-модели RU→EN под Говорилку (LT-1, шаг 0 плана spec/live-translation-plan.md).

Запуск на машине пользователя (Windows/Linux, PyTorch CPU достаточно: модель маленькая):
  python tools/finetune_translation.py --hf-sample 150000 --out out/opus-ru-en --epochs 2
  python tools/finetune_translation.py --data pairs.tsv --init out/opus-ru-en --out out/opus-ru-en-v2 --epochs 1

--data: файл TSV «русский<TAB>английский», одна пара на строку. Без --data берутся
первые N пар сэмпла Helsinki-NLP/opus-100 (ru-en) с Hugging Face.
--init: с какой модели стартовать (по умолчанию бейзовая Helsinki-NLP/opus-mt-ru-en;
для второй итерации — чекпоинт первой).
"""

from __future__ import annotations

import argparse
import random
import time
from pathlib import Path

BASE_MODEL = "Helsinki-NLP/opus-mt-ru-en"
MAX_CHARS = 300


def _clean(pairs: list[tuple[str, str]], seed: int) -> list[tuple[str, str]]:
    """Пары мусора долой: пустые, длинные, с диким соотношением длин; дубли — один раз; порядок — по сиду."""
    seen: set[tuple[str, str]] = set()
    out: list[tuple[str, str]] = []
    for raw_source, raw_target in pairs:
        source, target = raw_source.strip(), raw_target.strip()
        if not source or not target or len(source) > MAX_CHARS or len(target) > MAX_CHARS:
            continue
        ratio = len(source) / max(1, len(target))
        if not 0.2 <= ratio <= 5.0:
            continue
        if (source, target) in seen:
            continue
        seen.add((source, target))
        out.append((source, target))
    random.Random(seed).shuffle(out)  # noqa: S311 — только перемешивание обучающей выборки, не криптография
    return out


def load_pairs(args: argparse.Namespace) -> list[tuple[str, str]]:
    if args.data:
        pairs = []
        for line in Path(args.data).read_text(encoding="utf-8-sig").splitlines():
            source, sep, target = line.partition("\t")
            if sep:
                pairs.append((source, target))
        return _clean(pairs, args.seed)
    if args.limit and not args.hf_sample:
        raise SystemExit("Укажите --data или --hf-sample: учить не на чем")
    from datasets import load_dataset

    dataset = load_dataset("Helsinki-NLP/opus-100", "ru-en", split="train")
    took = []
    for row in dataset:
        translation = row.get("translation") or {}
        took.append((str(translation.get("ru", "")), str(translation.get("en", ""))))
        if len(took) >= args.hf_sample:
            break
    return _clean(took, args.seed)


def main() -> None:
    parser = argparse.ArgumentParser(description="Дообучение MT-модели RU→EN для Говорилки")
    parser.add_argument("--data", default="", help="TSV с парами RU<TAB>EN (если пусто — сэмпл с HF)")
    parser.add_argument("--hf-sample", type=int, default=150000, help="сколько пар брать с Helsinki-NLP/opus-100")
    parser.add_argument("--init", default=BASE_MODEL, help="модель для старта (бейз или свой чекпоинт)")
    parser.add_argument("--out", required=True, help="куда сохранить доученную модель")
    parser.add_argument("--epochs", type=float, default=2.0)
    parser.add_argument("--lr", type=float, default=3e-5)
    parser.add_argument("--batch", type=int, default=32)
    parser.add_argument("--max-len", type=int, default=128)
    parser.add_argument("--limit", type=int, default=0, help="взять только первые N пар после чистки (дымовой прогон)")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    pairs = load_pairs(args)
    if args.limit:
        pairs = pairs[: args.limit]
    if not pairs:
        raise SystemExit("После чистки пар не осталось: проверьте данные")
    print(f"Пар к обучению: {len(pairs)}")

    import torch
    from transformers import AutoModelForSeq2SeqLM, AutoTokenizer, get_linear_schedule_with_warmup

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Устройство: {device} (потоков torch: {torch.get_num_threads()})")
    tokenizer = AutoTokenizer.from_pretrained(args.init)
    model = AutoModelForSeq2SeqLM.from_pretrained(args.init)
    model.config.use_cache = False
    model.to(device)
    model.train()

    steps_per_epoch = max(1, (len(pairs) + args.batch - 1) // args.batch)
    total_steps = int(steps_per_epoch * args.epochs)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.lr)
    scheduler = get_linear_schedule_with_warmup(optimizer, int(0.05 * total_steps), total_steps)

    rng = random.Random(args.seed)  # noqa: S311 — только порядок батчей при обучении
    step = 0
    started = time.monotonic()
    done = False
    epoch = 0
    while not done:
        epoch += 1
        rng.shuffle(pairs)
        for at in range(0, len(pairs), args.batch):
            if step >= total_steps:
                done = True
                break
            chunk = pairs[at:at + args.batch]
            encoded = tokenizer(
                [ru for ru, _ in chunk],
                text_target=[en for _, en in chunk],
                padding=True,
                truncation=True,
                max_length=args.max_len,
                return_tensors="pt",
            )
            labels = encoded["labels"].clone()
            labels[labels == tokenizer.pad_token_id] = -100
            batch = {
                "input_ids": encoded["input_ids"].to(device),
                "attention_mask": encoded["attention_mask"].to(device),
                "labels": labels.to(device),
            }
            loss = model(**batch).loss
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            scheduler.step()
            optimizer.zero_grad(set_to_none=True)
            step += 1
            if step % 100 == 0:
                print(f"шаг {step}/{total_steps} эпоха {epoch} loss={loss.item():.3f} прошло {(time.monotonic() - started) / 60:.1f} мин")
    model.config.use_cache = True
    out = Path(args.out)
    model.save_pretrained(str(out))
    tokenizer.save_pretrained(str(out))
    print(f"Готово за {(time.monotonic() - started) / 60:.1f} мин: модель в {out}")


if __name__ == "__main__":
    main()
