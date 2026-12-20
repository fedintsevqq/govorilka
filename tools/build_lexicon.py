"""Собирает govorilka/data/morph.tar.gz — словарь русского языка для Говорилки.

Берёт данные морфологического словаря из пакета pymorphy3-dicts-ru (словарь OpenCorpora на основе
грамматического словаря А. А. Зализняка, CC BY-SA — см. THIRD_PARTY_NOTICES.md). Запускать только
при обновлении словаря:

    python tools/build_lexicon.py

Скрипт качает wheel с PyPI и собирает архив govorilka/data/morph.tar.gz (он распаковывается
в данные пользователя при первом обращении к словарю).
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

PACKAGE = "pymorphy3-dicts-ru"
TARGET = Path(__file__).resolve().parent.parent / "govorilka" / "data" / "morph.tar.gz"


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        wheel_dir = Path(tmp) / "wheel"
        subprocess.run([sys.executable, "-m", "pip", "download", PACKAGE, "--no-deps", "-d", str(wheel_dir)], check=True)
        wheel = next(wheel_dir.glob("*.whl"))
        extract = Path(tmp) / "data"
        zipfile.ZipFile(wheel).extractall(extract)
        source = next(extract.glob("pymorphy3_dicts_ru/data"))
        import tarfile
        with tarfile.open(TARGET, "w:gz") as tar:
            for item in sorted(source.iterdir()):
                tar.add(item, arcname=item.name)
    print(f"Готово: {TARGET} ({TARGET.stat().st_size // 2**20} МБ)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
