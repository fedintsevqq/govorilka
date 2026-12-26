#!/usr/bin/env python3
"""LoRA-дообучение Whisper на своих созвонах (tools/FINETUNE.md).

Вход: manifest.jsonl из prepare_whisper_dataset.py (audio_filepath/text/duration).
Выход: LoRA-адаптер; экспорт в CTranslate2 (faster-whisper) или ONNX — в FINETUNE.md.
Запуск в WSL2 + ROCm: python tools/train_whisper_lora.py --data finetune-data/whisper/manifest.jsonl --base openai/whisper-small --out ft-whisper
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def load_manifest(path: Path) -> list[dict]:
    """Сегменты длительностью 0.3–30 c (Whisper принимает до 30 c; короче 0.3 — мусор нарезки)."""
    rows: list[dict] = []
    for raw_line in Path(path).read_text(encoding="utf-8").splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        duration = float(row.get("duration") or 0)
        if row.get("audio_filepath") and row.get("text") and 0.3 <= duration <= 30.0:
            rows.append(row)
    return rows


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", default="finetune-data/whisper/manifest.jsonl")
    parser.add_argument("--base", default="openai/whisper-small", help="whisper-small влезает в 12 ГБ целиком; medium — LoRA и дольше")
    parser.add_argument("--out", default="ft-whisper")
    parser.add_argument("--epochs", type=float, default=3.0)
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--rank", type=int, default=16)
    args = parser.parse_args(argv)

    rows = load_manifest(Path(args.data))  # проверяем до тяжёлых импортов: пустой manifest — понятный стоп, а не крах в Trainer
    if not rows:
        raise SystemExit(f"Manifest пуст или не читается: {args.data} (соберите его tools/prepare_whisper_dataset.py)")

    import torch
    from datasets import Dataset
    from peft import LoraConfig, get_peft_model
    from transformers import Trainer, TrainingArguments, WhisperForConditionalGeneration, WhisperProcessor

    print(f"Сегментов в обучении: {len(rows)}")

    processor = WhisperProcessor.from_pretrained(args.base)
    feature_extractor = processor.feature_extractor
    tokenizer = processor.tokenizer

    def encode(row):
        import soundfile as sf  # wav 16k mono из prepare_whisper_dataset

        audio, rate = sf.read(row["audio_filepath"])
        if rate != 16000:
            raise ValueError(f"{row['audio_filepath']}: ожидается 16000 Гц, а {rate}")
        inputs = feature_extractor(audio, sampling_rate=16000)
        labels = tokenizer(row["text"], add_special_tokens=False).input_ids
        return {"input_features": inputs.input_features[0], "labels": labels}

    dataset = Dataset.from_list(rows).map(encode, remove_columns=Dataset.from_list(rows).column_names)

    def collate(features):
        width = max(len(f["labels"]) for f in features)
        tensors = [torch.as_tensor(f["input_features"], dtype=torch.float32) for f in features]
        mel_width = max(t.shape[-1] for t in tensors)
        input_features, labels, attention = [], [], []
        for feature, mel in zip(features, tensors, strict=True):
            lab = list(feature["labels"])
            input_features.append(
                torch.nn.functional.pad(mel, (0, mel_width - mel.shape[-1])).tolist()
            )
            labels.append(lab + [-100] * (width - len(lab)))
            attention.append([1] * len(lab) + [0] * (width - len(lab)))
        return {
            "input_features": torch.tensor(input_features, dtype=torch.float32),
            "labels": torch.tensor(labels, dtype=torch.long),
            "attention_mask": torch.tensor(attention, dtype=torch.long),
        }

    model = WhisperForConditionalGeneration.from_pretrained(args.base, torch_dtype=torch.float16)
    model.config.forced_decoder_ids = None
    model.config.suppress_tokens = []
    lora = LoraConfig(
        r=args.rank, lora_alpha=args.rank * 2, lora_dropout=0.05, task_type="SEQ_2_SEQ_LM",
        target_modules=["q_proj", "k_proj", "v_proj", "out_proj"],
    )
    model = get_peft_model(model, lora)
    model.print_trainable_parameters()

    training = TrainingArguments(
        output_dir=args.out,
        num_train_epochs=args.epochs,
        per_device_train_batch_size=4,
        gradient_accumulation_steps=4,
        learning_rate=args.lr,
        lr_scheduler_type="cosine",
        warmup_ratio=0.03,
        logging_steps=5,
        save_strategy="epoch",
        fp16=True,
        report_to="none",
        gradient_checkpointing=True,
        optim="adamw_torch_fused",
        remove_unused_columns=False,
    )
    trainer = Trainer(model=model, args=training, train_dataset=dataset, data_collator=collate)
    trainer.train()
    trainer.save_model(args.out)
    processor.save_pretrained(args.out)
    print(f"Готово: адаптер в {args.out} (экспорт — tools/FINETUNE.md)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
