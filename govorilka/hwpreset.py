"""Авто-пресет железа при первом запуске (волна 0 шаг 2, OQ-P4).

Слабый компьютер — лёгкая int8-версия выбранной модели распознавания вместо полной:
файл вчетверо меньше, памяти нужно на 600–700 МБ меньше. Что считать «слабым» —
одно определение на всё приложение: граница авто-пресета записи экрана (FR-5,
`screenrec.auto_preset`): ядер ≤ 4 или памяти < 8 ГБ. Не узнали железо — не понижаем:
умолчание приложения лучше догадки вслепую.
"""

from __future__ import annotations

import os

from govorilka.screenrec import auto_preset
from govorilka.summary import total_ram_gb


def probe_hardware() -> tuple[int | None, float]:
    """Ядер процессора и памяти в ГБ (0 — память не удалось узнать)."""
    return os.cpu_count(), total_ram_gb()


def weak_machine(cores: object, ram_gb: object) -> bool:
    """Слабый ли компьютер по меркам приложения (нижняя ступень FR-5: 15 fps / 720p).

    Мусор и «не узнали» (None/0) — не слабый: `auto_preset` на мусоре отдаёт умолчания.
    """
    return auto_preset(cores, ram_gb) == (15, "720")


def light_model_for(cores: object, ram_gb: object, current_model: object) -> str | None:
    """Лёгкая версия текущей модели для слабого железа — или None, если не нужна.

    Касается только обычной каталожной модели: уже int8-версия и свои модели
    (`hf:`/`dir:`) — выбор человека, его не перебиваем.
    """
    if not weak_machine(cores, ram_gb):
        return None
    if not isinstance(current_model, str) or not current_model:
        return None
    if "@" in current_model or ":" in current_model:
        return None
    return f"{current_model}@int8"
