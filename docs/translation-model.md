# Модель живого перевода RU→EN: подготовка (шаг 0 LT-1)

Пошаговая инструкция для машины с Ryzen 7 9800X3D / RX 7700 XT / 32 ГБ. Итог работы —
бандл `model.onnx` (int8) + `tokenizer.model`, который Говорилка грузит офлайн
(`govorilka/translate.py`, класс `LocalTranslator` доводит фразы через ONNX + SentencePiece).

## Железо: честный выбор устройства

Два рабочих пути — оба на скриптах ниже (устройство выбирается само: PyTorch видит ROCm как `cuda`):

- **Путь A — CPU (простой, запасной).** Windows нативно или WSL2 без GPU: модель класса MarianMT
  маленькая (десятки миллионов параметров), реплики короткие. Ryzen 7 9800X3D тянет обучение
  комфортно: дымовой прогон — минуты, полное дообучение на 100–200 тыс. пар — несколько часов
  (точный темп покажет smoke-прогон по логу «шаг/сек»).
- **Путь B — WSL2 + ROCm на RX 7700 XT (быстрый, с проверками).** ROCm в WSL2 у AMD поддерживается,
  карта RDNA3 (gfx1101) — в поддерживаемых. Выигрыш против CPU — разы (модель целиком в VRAM,
  12 ГБ с запасом), но настройка хрупче: драйвер Windows с поддержкой WSL2, колесо torch
  с ROCm, доступ к `/dev/kfd`. **Стоп-кран: если за ~час GPU не завёлся — переходим на путь A**,
  не тратим вечер на борьбу с ROCm: качество модели от устройства не зависит, зависит только время.

На Windows без WSL видеокарту не используем: ROCm там нет, DirectML для обучения MT-моделей —
лотерея с неподдерживаемыми операциями.

## Шаг 1. Окружение

**Путь A — Windows нативно (PowerShell):**

```powershell
git clone -b arena/36e277a7-govorilka https://github.com/fedintsevqq/govorilka.git govorilka-build
cd govorilka-build
py -3.11 -m venv .venv
.venv\Scripts\Activate.ps1
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install transformers datasets sentencepiece onnx onnxruntime
```

`torch` — именно CPU-индекс (полный wheel с CUDA весит гигабайты и AMD всё равно не увидит).

**Путь B — WSL2 + ROCm (Ubuntu):**

```powershell
# в Windows PowerShell (от администратора): свежий WSL-движок
wsl --update
wsl --status   # версия WSL 2, дистрибутив Ubuntu 24.04
```

Нужен актуальный драйвер AMD с поддержкой WSL2 (в релизных ноутах ищется «WSL2»,
на всякий случай — вариант PRO). Дальше всё внутри WSL — **клон обязательно в домашнюю
папку Linux (`~/`), не в `/mnt/c`**: файловая система Windows из WSL медленная и ломает venv:

```bash
sudo apt update && sudo apt install -y python3-venv python3-pip git
git clone -b arena/36e277a7-govorilka https://github.com/fedintsevqq/govorilka.git ~/govorilka-build
cd ~/govorilka-build
python3 -m venv .venv && source .venv/bin/activate
pip install torch --index-url https://download.pytorch.org/whl/rocm6.4   # версия ROCm — под вашу систему; критерии ниже
pip install transformers datasets sentencepiece onnx onnxruntime
```

Проверки GPU (все три должны пройти, иначе — стоп-кран на путь A):

```bash
ls -l /dev/kfd /dev/dri        # устройство видно из WSL
sudo usermod -aG render,video $USER   # затем wsl --shutdown из Windows и зайти заново
python3 -c "import torch; print(torch.cuda.is_available(), torch.version.hip); print(torch.zeros(3, device='cuda') + 1)"
```

`True` + тензор на GPU посчитался — путь B живой, скрипты обучения подхватят устройство сами
и напечатают `Устройство: cuda`. Колесо `rocm6.4` — известный рабочий вариант; если в индексе
PyTorch есть новее под вашу версию ROCm — берите его, проверка выше решает.

## Шаг 2. Данные

Скрипт обучения умеет два источника:

- **Автозабор с Hugging Face:** `--hf-sample 150000` берёт пары из `Helsinki-NLP/opus-100` (ru-en)
  — смесь субтитров, книг и новостей; живой разговорный стиль ближе всего к субтитрам.
- **Свой TSV:** файл `русский<TAB>английский`, одна пара на строку — для второй итерации
  из ваших собственных исправленных примеров (см. «Итерация v2» ниже).

Фильтрация встроена: пустые/длинные/дубли/дикое соотношение длин отбрасываются.

## Шаг 3. Дымовой прогон (5 минут, проверка пайплайна)

```powershell
python tools/finetune_translation.py --hf-sample 5000 --epochs 1 --limit 2000 --out out/smoke
```

Смотрим: устройство `cpu`, loss падает, в конце «Готово». Если падает на импортах — чиним окружение здесь, а не на полном прогоне.

## Шаг 4. Дообучение (полное)

```powershell
python tools/finetune_translation.py --hf-sample 150000 --epochs 2 --batch 32 --out out/opus-ru-en
```

Параметры по умолчанию (lr 3e-5, длина 128) — разумный старт для Marian-класса.
Время: смотрите «прошло N мин» в логе после первых сотен шагов и экстраполируйте.

## Шаг 5. Экспорт в бандл + проверка

```powershell
python tools/export_translation_onnx.py --model out/opus-ru-en --out bundle/ru-en
```

Скрипт экспортирует int8 ONNX, кладёт токенизатор и тут же прогоняет контрольные фразы
через настоящий `LocalTranslator` из приложения: печатает переводы, медианную задержку
и SHA-256 модели. Смотрим глазами:

- «деплой в Kubernetes» → в переводе остался **Kubernetes** (не транслит);
- «2 000» и «15:00» → числа и время совпадают с оригиналом;
- медиана — в пределах нормы спеки (≤ 3000 мс).

Быстрый путь без дообучения (если хочется сначала попробовать приложение): экспортировать
бейзовую модель — `--model Helsinki-NLP/opus-mt-ru-en`. Спека допускает бейз на старте LT-1,
если контрольные фразы проходят.

## Шаг 6. Публикация и подключение к приложению

- Бандл из двух файлов (`model.onnx`, `tokenizer.model`) кладётся релизным артефактом
  (как остальные модели — через GitHub Releases) и записывается в каталог моделей
  с полями key/file/sha256/size/urls/title/blurb по образцу существующих записей;
  точный формат записи для переводной модели фиксируется при реализации шага 4 плана LT-1.
- До публикации бандл можно подложить локально в папку моделей профиля и проверить
  переводчик из Python: `LocalTranslator("bundle/ru-en").translate("бюджет принят")`.

## Итерация v2 (свои пары — главная ценность)

1. Прогоните бейзовой (или первой) моделью свои реальные созвоны, исправьте переводы, где модель ошиблась.
2. Сложите исправленное в TSV (русская реплика → ваш правильный английский).
3. Дообучите от чекпоинта: `--data pairs.tsv --init out/opus-ru-en --out out/opus-ru-en-v2 --epochs 2 --lr 1e-5`.
4. Переэкспортируйте, сравните контрольные фразы, публикуйте новой версией.
