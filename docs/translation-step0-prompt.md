# Промпт внешнему агенту: подготовка модели перевода (шаг 0 LT-1)

Скопируйте блок ниже целиком в чат кодового агента на ПК с WSL (Ryzen 7 9800X3D, RX 7700 XT).
Инструкция основана на `docs/translation-model.md`; скрипты лежат в `tools/` на ветке
`arena/36e277a7-govorilka`. Ожидаемый результат от агента — натренированный ONNX-бандл
и отчёт с SHA-256 и медианной задержкой; публикацию в каталог моделей делает уже основной агент.

```text
Ты — кодовый агент на Windows-ПК пользователя (Ryzen 7 9800X3D, RX 7700 XT 12 ГБ, 32 ГБ RAM, поднят WSL2 Ubuntu).
Твоя задача: подготовить локальную модель живого перевода RU→EN для проекта «Говорилка» —
дообучить MT-модель, экспортировать ONNX-бандл и отчитаться. Всё делай сам; у пользователя спрашивай
только если застрял дольше часа или нужно действие в Windows (обновление драйвера).

РЕПОЗИТОРИЙ И КОНТЕКСТ
- Клонируй ветку arena/36e277a7-govorilka репозитория https://github.com/fedintsevqq/govorilka.git
  ВНУТРИ WSL2 в домашнюю папку: ~/govorilka-build (НЕ в /mnt/c — там медленно и ломается venv).
- Прочитай docs/translation-model.md (полная инструкция) и spec/live-translation-plan.md (шаг 0).
  Скрипты уже написаны: tools/finetune_translation.py, tools/export_translation_onnx.py.
  Код приложения не меняй, ничего не коммить и не пушь.

ШАГ 1. ОКРУЖЕНИЕ И GPU (таймбокс ~60 минут на ROCm)
- В WSL: установи python3-venv и git; создай venv в ~/govorilka-build/.venv и активируй.
- Попробуй GPU: pip install torch --index-url https://download.pytorch.org/whl/rocm6.4
  (если такого индекса нет — попробуй более новый rocm-индекс под версию ROCm в системе).
- Три проверки (все должны пройти):
  1) ls -l /dev/kfd /dev/dri
  2) пользователь в группах render и video (иначе: sudo usermod -aG render,video $USER,
     затем из Windows: wsl --shutdown — и зайти в WSL заново)
  3) python3 -c "import torch; print(torch.cuda.is_available(), torch.version.hip); print(torch.zeros(3, device='cuda') + 1)"
- Если /dev/kfd нет вообще — проблема в драйвере Windows: напиши пользователю точным текстом,
  какой драйвер AMD нужен (актуальный, с поддержкой WSL2), и переходи к CPU-пути по его подтверждению.
- Если GPU не завёлся за ~час попыток — НЕ продолжай мучиться: переустанови torch CPU-колесом
  (pip install torch --index-url https://download.pytorch.org/whl/cpu) и иди дальше на CPU.
  В отчёте честно укажи, что именно не завелось.

ШАГ 2. ЗАВИСИМОСТИ
pip install transformers datasets sentencepiece onnx onnxruntime

ШАГ 3. ДЫМОВОЙ ПРОГОН (обязателен до полного обучения)
python tools/finetune_translation.py --hf-sample 5000 --epochs 1 --limit 2000 --out out/smoke
Убедись: печатается устройство, loss падает, в конце «Готово». Ошибки окружения чини на этом шаге.

ШАГ 4. ПОЛНОЕ ДООБУЧЕНИЕ (фоном, с логом)
nohup python tools/finetune_translation.py --hf-sample 150000 --epochs 2 --batch 32 --out out/opus-ru-en > train.log 2>&1 &
Дождись завершения, периодически проверяя train.log. По первым сотням шагов оцени время и держи пользователя в курсе.

ШАГ 5. ЭКСПОРТ И ПРОВЕРКА
python tools/export_translation_onnx.py --model out/opus-ru-en --out bundle/ru-en
Проверь контрольные фразы из вывода скрипта: Kubernetes остался Kubernetes (не транслит),
числа и время («15:00», «2 000») совпадают с оригиналом, медиана задержки ≤ 3000 мс.
Дополнительно экспортируй бейзовую модель для сравнения:
python tools/export_translation_onnx.py --model Helsinki-NLP/opus-mt-ru-en --out bundle/base-ru-en
Если медиана > 3000 мс или переводы плохие — норму молча не меняй: приведи цифры в отчёте
и, если это дёшево, сравни с --no-quantize.

ШАГ 6. ОТЧЁТ (по-русски, пользователю)
- Устройство обучения: GPU (ROCm, версия) или CPU (причина fallback).
- Датасет: сколько пар после чистки; полное время обучения; финальное значение loss.
- Файлы: пути bundle/ru-en/model.onnx и tokenizer.model (+размер и SHA-256 модели);
  то же для bundle/base-ru-en.
- Медианная задержка в мс для обоих бандлов; переводы пяти контрольных фраз из скрипта экспорта.
- Все встреченные ошибки и как ты их решил; что осталось сделать вручную.
Ничего не публикуй на GitHub, не меняй код приложения и каталог моделей: твой результат —
файлы на диске + этот отчёт.
```
