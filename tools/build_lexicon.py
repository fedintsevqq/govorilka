"""Собирает govorilka/data/morph — словарь русского языка для Говорилки.

Берёт данные морфологического словаря из пакета pymorphy3-dicts-ru (словарь OpenCorpora на основе
грамматического словаря А. А. Зализняка, CC BY-SA — см. THIRD_PARTY_NOTICES.md). Запускать только
при обновлении словаря:

    python tools/build_lexicon.py

Скрипт качает wheel с PyPI, распаковывает и копирует данные в govorilka/data/morph.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PACKAGE = "pymorphy3-dicts-ru"
TARGET = Path(__file__).resolve().parent.parent / "govorilka" / "data" / "morph"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        wheel_dir = Path(tmp) / "wheel"
        subprocess.run([sys.executable, "-m", "pip", "download", PACKAGE, "--no-deps", "-d", str(wheel_dir)], check=True)
        wheel = next(wheel_dir.glob("*.whl"))
        extract = Path(tmp) / "data"
        zipfile.ZipFile(wheel).extractall(extract)
        source = next(extract.glob("pymorphy3_dicts_ru/data"))
        TARGET.mkdir(parents=True, exist_ok=True)
        for item in source.iterdir():
            shutil.copy2(item, TARGET / item.name)
    print(f"Готово: {TARGET} ({sum(f.stat().st_size for f in TARGET.iterdir()) // 2**20} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
