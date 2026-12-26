# Промпт для Codex: полное дообучение моделей Говорилки на своём железе

**Как пользоваться:** откройте блок ниже, скопируйте его целиком и вставьте в Codex (нужен агент с доступом к терминалу на вашем компьютере — Codex CLI или агент в редакторе; веб-ChatGPT на вашем железе не живёт и промпт не выполнит). Запускать из корня репозитория Говорилки. Агент будет задавать вопросы на этапе 0 и в стоп-условиях — это нормально.

```text
Ты — coding-агент Codex. Выполни дообучение моделей на ЭТОМ компьютере полностью, доводя каждый этап до проверяемого результата. Не ограничивайся планом — делай, проверяй и отчитывайся цифрами.

# Контекст (проверено пользователем, перепроверяй только то, что помечено «найди»)
- Железо: Windows 10, WSL2 (Ubuntu) и ROCm уже установлены; видеокарта AMD Radeon RX 7700 XT, 12 ГБ, архитектура gfx1101 (RDNA3); CPU Ryzen 7 9800X3D; RAM 32 ГБ.
- Репозиторий Говорилки — твоя текущая папка (GitHub fedintsevqq/govorilka, ветка arena/36e277a7-govorilka).
- Архив расшифровок: C:\Users\<имя_пользователя>\Downloads\Govorilka (в WSL: /mnt/c/Users/<имя_пользователя>/Downloads/Govorilka). Если папки нет — найди поиском файлы *.md с заголовком «## Итоги» и спроси меня.
- Видео созвонов (.mp4): найди папку записей Говорилки (по настройкам приложения или рядом с архивом); если не нашёл — спроси меня.
- В репозитории уже есть готовые инструменты: tools/export_summary_dataset.py, tools/prepare_whisper_dataset.py, tools/train_summary_lora.py, tools/train_whisper_lora.py и гайд tools/FINETUNE.md. Используй их, не переписывай с нуля. Нашёл баг — исправь минимально и покажи мне diff.

# Жёсткие правила
1. Всё обучение — только в WSL2: `wsl -d Ubuntu -- bash -lc "команда"`. Нативный Windows PyTorch для обучения не используй.
2. VRAM всего 12 ГБ: только LoRA (не full fine-tune). Не ставь unsloth, xformers и bitsandbytes — на ROCm они не работают или не нужны. Перед импортами ставь `export FLASH_ATTENTION_TRITON_AMD_ENABLE=TRUE`, attention — sdpa. `HSA_OVERRIDE_GFX_VERSION` не нужен: gfx1101 поддерживается ROCm официально.
3. Оригиналы архива расшифровок и видео не изменять и не удалять. Рабочие данные — в finetune-data/, ft-summary/, ft-whisper/ в корне репозитория; собранные модели — в C:\Users\<имя_пользователя>\Models\.
4. Ничего тяжёлого в git не коммитить. Проверь .gitignore и при необходимости добавь: finetune-data/, ft-summary/, ft-whisper/, ft-summary-merged/, ft-whisper-merged/, *.gguf, *.safetensors. Коммитить можно только код и отчёты — и только если я попрошу.
5. Каждый этап заканчивай проверкой и коротким отчётом мне: что сделано, измеренные цифры, пути к артефактам. Никогда не выдумывай метрики и результаты — только то, что реально измерил.
6. Стоп-условия (диагностика + вопрос мне, а не молчаливый выход): GPU не виден в torch; примеров с готовыми итогами меньше 30 (предупреди о риске переобучения); OOM два раза подряд; нет пар «.md + .mp4» для Whisper.
7. Веди общий лог в finetune-data/RUNLOG.md: команды, версии, время этапов, пик VRAM.

# Этап 0. Разведка
- Посмотри tools/, прочитай tools/FINETUNE.md и шапки скриптов.
- Найди архив и видео. Посчитай и покажи мне таблицей: всего .md; .md с «## Итоги»; пар с одинаковым именем .md+.mp4; суммарную длительность видео (ffprobe, если есть).
- Дальше иди только если числа выглядят разумно; при сомнениях — вопрос мне.

# Этап 1. Окружение WSL2 и smoke-тест GPU
- В WSL2: `python3 -m venv ~/ft-venv`, внутри venv поставь torch ROCm-колесо под УЖЕ установленный ROCm (сначала `rocminfo | grep -i gfx` и `hipconfig --version`, версию свери с torch.__version__), затем `pip install transformers peft datasets accelerate soundfile`.
- Приёмка: `python -c "import torch; print(torch.cuda.is_available(), torch.cuda.get_device_name(0), torch.__version__)"` печатает True и «RX 7700 XT»; тестовый matmul на GPU работает; маленький forward через sdpa не падает.
- Если False: проверь /dev/kfd и права, группы render/video у пользователя, `rocm-smi`. Почини и повтори. Отчёт мне: версии torch/transformers/peft/datasets и имя устройства.

# Этап 2. Датасет для модели итогов
- Запусти: `python tools/export_summary_dataset.py "/mnt/c/Users/<имя_пользователя>/Downloads/Govorilka" --out finetune-data/train.jsonl --val-out finetune-data/val.jsonl`
- Проверки и отчёт мне: число примеров train/val; распределение по template; 2 примера целиком (system можно обрезать); пересечение source-файлов между train и val — должно быть пусто; длина примеров в токенах токенизатором Qwen3 (медиана и максимум; доля > 8192, если она > 10% — скажи мне, длинные обрежутся).
- Приёмка: train >= 30, val >= 3.

# Этап 3. LoRA-обучение модели итогов
- Запусти: `python tools/train_summary_lora.py --data finetune-data/train.jsonl --base Qwen/Qwen3-4B --out ft-summary --epochs 2` (bf16, lr 1e-4 cosine, LoRA r16 alpha32, gradient checkpointing — как в скрипте; не меняй без нужды).
- В фоне следи за VRAM (`rocm-smi`). Лог обучения сохрани в finetune-data/train-llm.log.
- Приёмка: есть ft-summary/adapter_model.safetensors; loss к концу ниже минимум на 20%, чем в первых логах; NaN нет. Отчёт мне: финальный loss, время, пик VRAM.

# Этап 4. Слияние и экспорт в GGUF
- Слей адаптер с базой (PeftModel.merge_and_unload, сохранить в ft-summary-merged) — сниппет есть в tools/FINETUNE.md раздел 1.3, можешь взять оттуда коротким python-скриптом.
- llama.cpp: если нет ~/llama.cpp — `git clone https://github.com/ggml-org/llama.cpp ~/llama.cpp`, собери только llama-quantize и llama-cli.
- Конвертируй: `python ~/llama.cpp/convert_hf_to_gguf.py ft-summary-merged --outfile finetune-data/qwen3-4b-ft-f32.gguf --outtype f16`, затем `llama-quantize ... qwen3-4b-ft-Q4_K_M.gguf Q4_K_M`.
- Приёмка: файл qwen3-4b-ft-Q4_K_M.gguf размером примерно 2.3–2.6 ГБ; `llama-cli -m` на примере разговора из val генерирует связные русские итоги с заголовками шаблона.

# Этап 5. Честная оценка base vs своя модель (только на val)
- Возьми 5 примеров из finetune-data/val.jsonl. Для каждого сгенерируй итоги базовой моделью (каталоговая GGUF Говорилки Qwen3-4B Q4_K_M тем же llama-cli) и своей ft-моделью, на одинаковых промптах.
- Метрики: доля примеров, где присутствуют ВСЕ обязательные заголовки шаблона; средняя длина; есть ли факты, которых не было в разговоре (проверь вручну
...[truncated 737 chars]