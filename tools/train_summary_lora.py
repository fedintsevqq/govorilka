#!/usr/bin/env python3
"""QLoRA-дообучение локальной модели итогов на своём архиве (tools/FINETUNE.md).

Стек (WSL2 + ROCm, RX 7700 XT 12 ГБ): transformers + peft + trl + bitsandbytes не нужен —
на ROCm работает обычный bf16 LoRA (модель 4B легко влезает в 12 ГБ и без квантизации).
Вход: train.jsonl из export_summary_dataset.py. Выход: папка LoRA-адаптера; финальный шаг
(слияние + GGUF) — в FINETUNE.md одной командой llama.cpp.

Запуск в WSL2 (см. FINETUNE.md про установку torch ROCm):
    python tools/train_summary_lora.py --data finetune-data/train.jsonl --base Qwen/Qwen3-4B --out ft-summary
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_dataset(path: Path) -> list[dict]:
    """Строки jsonl → сообщения чата; битую строку пропускаем с предупреждением, а не падаем."""
    rows: list[dict] = []
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            rows.append(json.loads(stripped))
        except json.JSONDecodeError:
            print(f"Пропущена битая строка: {stripped[:80]}…")
    return rows


def collate(features: list[dict], pad_id: int) -> dict:
    """Паддинг батча: input_ids — pad_id, метки — -100 (паддинги в лосс не участвуют)."""
    import torch

    width = max(len(f["input_ids"]) for f in features)
    input_ids, labels, attention = [], [], []
    for feature in features:
        ids = list(feature["input_ids"])
        lab = list(feature.get("labels", ids))
        pad = width - len(ids)
        input_ids.append(ids + [pad_id] * pad)
        labels.append(lab + [-100] * pad)
        attention.append([1] * len(ids) + [0] * pad)
    return {
        "input_ids": torch.tensor(input_ids, dtype=torch.long),
        "labels": torch.tensor(labels, dtype=torch.long),
        "attention_mask": torch.tensor(attention, dtype=torch.long),
    }


def build_texts(rows: list[dict], tokenizer) -> list[str]:
    """Chat-template: system+user+assistant → строка для SFT (ответ последним, как учим)."""
    texts: list[str] = []
    for row in rows:
        messages = row.get("messages") or []
        if len(messages) < 3 or messages[-1].get("role") != "assistant":
            continue
        texts.append(tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=False))
    return texts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="finetune-data/train.jsonl")
    parser.add_argument("--base", default="Qwen/Qwen3-4B", help="Базовая модель (та же, что скачана Говорилкой)")
    parser.add_argument("--out", default="ft-summary", help="Куда писать LoRA-адаптер")
    parser.add_argument("--epochs", type=float, default=2.0)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    args = parser.parse_args(argv)

    rows = load_dataset(Path(args.data))  # датасет проверяем до тяжёлых импортов: пустой — понятный стоп, а не крах в Trainer
    if not rows:
        raise SystemExit(f"Датасет пуст или не читается: {args.data} (соберите его tools/export_summary_dataset.py)")

    import torch  # тяжёлые импорты — только после парсинга аргументов и проверки датасета
    from peft import LoraConfig, get_peft_model
    from transformers import AutoModelForCausalLM, AutoTokenizer, Trainer, TrainingArguments

    device = "cuda" if torch.cuda.is_available() else "cpu"  # на ROCm torch видит карту как cuda
    print(f"Примеров: {len(rows)}; устройство: {device}")

    tokenizer = AutoTokenizer.from_pretrained(args.base)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token
    texts = build_texts(rows, tokenizer)

    def tokenize(batch):
        encoded = tokenizer(batch["text"], truncation=True, max_length=8192)
        encoded["labels"] = [list(ids) for ids in encoded["input_ids"]]
        return encoded

    from datasets import Dataset
    dataset = Dataset.from_list([{"text": t} for t in texts]).map(tokenize, batched=True, remove_columns=["text"])

    model = AutoModelForCausalLM.from_pretrained(
        args.base, torch_dtype=torch.bfloat16, device_map="auto", attn_implementation="sdpa"
    )
    model.config.use_cache = False
    lora = LoraConfig(
        r=args.rank, lora_alpha=args.rank * 2, lora_dropout=0.05, task_type="CAUSAL_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
    )
    model = get_peft_model(model, lora)
    model.print_trainable_parameters()

    training = TrainingArguments(
        output_dir=args.out,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=1,
        gradient_accumulation_steps=8,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.03,
        logging_steps=5,
        save_strategy="epoch",
        bf16=True,
        report_to="none",
        gradient_checkpointing=True,
        optim="adamw_torch_fused",
    )
    trainer = Trainer(
        model=model, args=training, train_dataset=dataset,
        data_collator=lambda features: collate(features, tokenizer.pad_token_id),
    )
    trainer.train()
    trainer.save_model(args.out)
    tokenizer.save_pretrained(args.out)
    print(f"Готово: адаптер в {args.out} (слияние и экспорт — tools/FINETUNE.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
