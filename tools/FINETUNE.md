# Дообучение своих моделей на своём компьютере

Говорилка даёт обучающие пары из вашего архива: расшифровки с готовыми «Итогами» — это уже
готовый датасет для модели итогов, а пары «видео созвона + таймкоды реплик» — датасет для Whisper.
Обучение идёт на вашей видеокарте (WSL2 + ROCm), готовые модели подключаются обратно в Говорилку.

> Честные ожидания: дообучение учит **формату и стилю** (стабильный шаблон итогов, ваши термины),
> а не делает модель умнее. Эффект Whisper — меньше ошибок на ваших голосах и терминах; сравнивайте
> на отложенной выборке (val), а не на обучении.

## 0. Окружение (один раз, в WSL2)

```bash
sudo apt update && sudo apt install -y python3-venv ffmpeg git
python3 -m venv ~/ft-venv && source ~/ft-venv/bin/activate
hipconfig --version   # запомните вашу версию ROCm (например, 7.2.1)
pip install torch --index-url https://download.pytorch.org/whl/rocm6.4   # индекс = МАКС. версия ROCm, которую поддерживает колесо (для ROCm 7.x — rocm7.0/rocm7.1, если есть); smoke-тест ниже — обязателен
pip install transformers peft datasets accelerate soundfile
python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0))"
```
Последняя строка должна напечатать `True` и имя вашей Radeon. Если `False` — ROCm в WSL не видит
карту: проверьте драйвер AMD и переустановите ROCm для WSL.

Дальше все команды — из корня репозитория Говорилки; Windows-пути в WSL пишутся так:
`C:\Users\Вы\Downloads\Govorilka` → `/mnt/c/Users/Вы/Downloads/Govorilka`.

## 1. Модель итогов (LoRA → GGUF → Говорилка)

```bash
# 1) Датасет из архива (пара «Разговор → Итоги», шаблон определяется по заголовкам)
python tools/export_summary_dataset.py "/mnt/c/Users/Вы/Downloads/Govorilka" \
    --out finetune-data/train.jsonl --val-out finetune-data/val.jsonl

# 2) LoRA-обучение базовой модели, с которой работает Говорилка (4B в 12 ГБ влазит без квантизации)
python tools/train_summary_lora.py --data finetune-data/train.jsonl \
    --base Qwen/Qwen3-4B --out ft-summary --epochs 2

# 3) Слияние адаптера с базой и экспорт в GGUF (нужен llama.cpp — соберите или скачайте себе)
python - <<'EOF'
import torch
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer
base = AutoModelForCausalLM.from_pretrained("Qwen/Qwen3-4B", torch_dtype=torch.bfloat16)
m = PeftModel.from_pretrained(base, "ft-summary").merge_and_unload()
m.save_pretrained("ft-summary-merged")
AutoTokenizer.from_pretrained("Qwen/Qwen3-4B").save_pretrained("ft-summary-merged")
EOF
python llama.cpp/convert_hf_to_gguf.py ft-summary-merged --outfile qwen3-4b-ft-f32.gguf --outtype f16
./llama.cpp/llama-quantize qwen3-4b-ft-f32.gguf qwen3-4b-ft-Q4_K_M.gguf Q4_K_M
```

4) Подключение: Настройки Говорилки → «Своя модель итогов (.gguf)» → путь к файлу.
Говорилка сразу начнёт считать итоги своей моделью (важнее выбора карточкой из каталога).
Контроль качества: прогоните 3–5 созвонов из `val.jsonl` — заголовки шаблона должны появляться
всегда, без «воды» и повторения разговора.

## 2. Whisper (LoRA на своих созвонах)

Нужны пары: расшифровка `.md` + видео `.mp4` с тем же именем (запись экрана Говорилки подходит).

```bash
# 1) Нарезка по таймкодам реплик (конец реплики = начало следующей строки; служебные строки — только границы)
python tools/prepare_whisper_dataset.py "/mnt/c/Users/Вы/Downloads/Govorilka" \
    --paired "/mnt/c/Users/Вы/Videos/Govorilka" --out finetune-data/whisper

# 2) LoRA-обучение (small — быстро и целиком в 12 ГБ; medium — дольше, нужен хороший выигрыш на val)
python tools/train_whisper_lora.py --data finetune-data/whisper/manifest.jsonl \
    --base openai/whisper-small --out ft-whisper --epochs 3
```

Экспорт: слитый Whisper выгружается в CTranslate2 (faster-whisper) или ONNX (optimum):

```bash
pip install ctranslate2
# слить LoRA тем же приёмом, что в п.1.3, затем:
ct2-transformers-converter --model ft-whisper-merged --output_dir ft-whisper-ct2 --quantization int8
```

**Честная оговорка про подключение Whisper:** распознавание Говорилки грузит модели через
onnx-asr (ONNX). CTranslate2-модель напрямую не встанет — нужен либо ONNX-экспорт
(`optimum-cli export onnx --model ft-whisper-merged --task automatic-speech-recognition <dir>`
и пункт «Своя модель…» в выборе распознавания), либо правка загрузчика Recognizer под CT2.
Сначала измерьте WER на val-выборке standalone — если выигрыша нет против «текущая модель + глоссарий»,
дообучать Whisper дальше не стоит.

## 3. Что НЕ дообучается

- Облачные модели (YandexGPT и т.п.) — их веса закрыты, обучить их нельзя; свой ключ только вызывает API.
- Голоса Piper и диаризация — другие задачи; Piper обучается на десятках часов одного диктора TTS-датасета.
- Эмбеддинги для поиска по архиву (RAG) — следующий шаг после LLM/Whisper: пар «вопрос → фрагмент» в архиве пока нет, собрать их можно из истории вопросов «Спросить архив».
