"""Озвучка подсказок голосом: локальная нейросеть Piper, речь синтезируется на этом компьютере.

Piper (https://github.com/rhasspy/piper) умеет русские голоса. Модель голоса (около 63 МБ)
скачивается с huggingface.co один раз и лежит в данных пользователя; дальше озвучка работает
без интернета и ничего никуда не отправляет.

ВАЖНО про лицензию: пакет piper-tts распространяется под GPL-3.0-or-later (см.
THIRD_PARTY_NOTICES.md). Говорилка подключает его как отдельный модуль: без установленного
piper-tts озвучка просто показывает понятную подсказку. Если вы распространяете сборку
Говорилки вместе с Piper, соблюдайте условия GPL-3.0.
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

from govorilka.config import DATA_DIR

log = logging.getLogger(__name__)

# sha256 — контрольные суммы .onnx из репозитория rhasspy/piper-voices (аудит A-08:
# раньше голос качался без проверки целостности, а битый файл навсегда оставался на диске)
VOICES: dict[str, dict[str, str]] = {
    "dmitri": {"label": "Дмитрий — мужской", "name": "ru_RU-dmitri-medium",
               "sha256": "9ed9941bac7373f2ec1be36627e0e71a349a59ca5522d4363fd50701db05193a"},
    "irina": {"label": "Ирина — женский", "name": "ru_RU-irina-medium",
              "sha256": "4b728cb782e535c3042df35a7f29c08a720e72ceb3ad681d5bc786db4011fadd"},
}
BASE_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main/ru/ru_RU/{speaker}/medium/{name}.{ext}"
DOWNLOAD_TIMEOUT = 60  # секунд на шаг скачивания


class TtsError(RuntimeError):
    """Что-то мешает озвучке: нет piper-tts, не скачалась модель, не нашёлся проигрыватель."""


def voice_dir(key: str) -> Path:
    if not isinstance(key, str) or key not in VOICES:  # строка из настроек не должна уводить путь из папки голосов («../../»)
        raise TtsError("Неизвестный голос")
    return DATA_DIR / "tts" / key


def ensure_voice(key: str, on_status=lambda _: None, cancelled=lambda: False) -> Path:
    """Модель голоса на диске: скачивает пару файлов .onnx + .onnx.json, если их ещё нет."""
    if not isinstance(key, str) or key not in VOICES:  # нестроковый ключ — тот же известный отказ, без TypeError на хэше
        raise TtsError("Неизвестный голос")
    name = VOICES[key]["name"]
    folder = voice_dir(key)
    folder.mkdir(parents=True, exist_ok=True)
    onnx = folder / f"{name}.onnx"
    config = folder / f"{name}.onnx.json"
    expected = VOICES[key].get("sha256", "")
    if onnx.exists() and expected and _sha256_of(onnx) != expected:
        onnx.unlink(missing_ok=True)  # битый/подменённый голос не лечим вечно: качаем заново (аудит A-08)
        config.unlink(missing_ok=True)
    if onnx.exists() and config.exists():
        return onnx
    for target, ext in ((onnx, "onnx"), (config, "onnx.json")):
        if target.exists():
            continue
        url = BASE_URL.format(speaker=key, name=name, ext=ext)
        on_status(f"Скачиваю голос «{VOICES[key]['label'].split('—')[0].strip()}»: {target.name}…")
        _fetch(url, target, cancelled, expected if ext == "onnx" else "")
    return onnx


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _fetch(url: str, target: Path, cancelled, sha256: str = "") -> None:  # noqa: ANN001 — колбэки везде одинаковые
    """Докачка с обрывов: пишем в .part и переименовываем, когда файл целый.

    sha256 задан — сверяем уже переименованный файл: не сошлась сумма, файл удаляем,
    чтобы битая модель не осталась на диске (аудит A-08).
    """
    import requests

    part = target.with_suffix(target.suffix + ".part")
    pos = part.stat().st_size if part.exists() else 0
    headers = {"Range": f"bytes={pos}-"} if pos else {}
    with requests.get(url, headers=headers, stream=True, timeout=DOWNLOAD_TIMEOUT) as response:
        if response.status_code == 416:  # докачивать нечего: .part уже полный
            pass
        else:
            response.raise_for_status()
            if response.status_code == 200 and pos:
                pos = 0  # сервер не умеет докачку — начинаем заново
            mode = "ab" if pos else "wb"
            with part.open(mode) as out:
                for chunk in response.iter_content(1 << 16):
                    if cancelled():
                        raise TtsError("Отменено")
                    out.write(chunk)
    part.replace(target)
    if sha256 and _sha256_of(target) != sha256.lower():
        target.unlink(missing_ok=True)
        raise TtsError("Контрольная сумма голоса не совпала: скачивание повреждено, попробуйте ещё раз")


def _engine():
    """Piper грузим по требованию: тяжёлый модуль, а озвучка — по желанию пользователя."""
    try:
        from piper.voice import PiperVoice  # type: ignore[import-not-found]
    except ImportError as exc:
        raise TtsError(
            "Для озвучки голосом нужен Piper. Установите его: pip install piper-tts"
        ) from exc
    return PiperVoice


_voices: dict[str, object] = {}
_voices_lock = threading.Lock()


def _load(key: str, on_status, cancelled) -> object:  # noqa: ANN001
    with _voices_lock:
        loaded = _voices.get(key)
        if loaded is not None:
            return loaded
        # под замком: две озвучки сразу не должны качать и грузить голос одновременно
        onnx = ensure_voice(key, on_status, cancelled)
        on_status("Загружаю голос…")
        if key not in _voices:
            _voices[key] = _engine().load(str(onnx))
        return _voices[key]


def unload() -> None:
    """Выгружает голос из памяти — звучит в паре с выгрузкой моделей распознавания."""
    with _voices_lock:
        _voices.clear()


def plain(text: str) -> str:
    """Текст для чтения вслух: без разметки Markdown, кода и длинных списков."""
    if not isinstance(text, str):  # пустой ответ подсказки — молчим, а не падаем TypeError-ом
        return ""
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)  # ссылка читается её текстом, а не адресом вслух
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"^#+\s*", "", text, flags=re.M)
    text = re.sub(r"[*_`>|]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > 1500:  # обрезаем по словам: голос не должен замолкать на середине фразы
        text = text[:1500].rsplit(" ", 1)[0]
    return text


def synthesize(text: str, key: str = "dmitri", on_status=lambda _: None, cancelled=lambda: False) -> Path:
    """Синтезирует речь в WAV-файл (временный) и возвращает путь к нему."""
    text = plain(text)
    if not text:
        raise TtsError("Нечего озвучивать")
    try:
        voice = _load(key, on_status, cancelled)
    except TtsError:
        raise
    except Exception as exc:  # noqa: BLE001 — английская деталь библиотеки только в журнал
        log.exception("Голос не загрузился")
        raise TtsError("Не получилось загрузить голос: подробности в govorilka.log") from exc
    handle, name = tempfile.mkstemp(suffix=".wav", prefix="govorilka-tts-")
    import os

    os.close(handle)
    wav = Path(name)
    try:
        with wav.open("wb") as out:
            voice.synthesize_wav(text, out)
    except Exception as exc:  # noqa: BLE001 — любая ошибка синтеза превращается в понятную подсказку
        wav.unlink(missing_ok=True)
        log.exception("Голос не смог прочитать текст")
        raise TtsError("Голос не смог прочитать текст: подробности в govorilka.log") from exc
    return wav


def _play(wav: Path) -> None:
    """Проигрывает WAV штатными средствами системы — без новых зависимостей."""
    if sys.platform == "win32":
        import winsound

        winsound.PlaySound(str(wav), winsound.SND_FILENAME)
        return
    player = "afplay" if sys.platform == "darwin" else ("paplay" if shutil.which("paplay") else "aplay")
    if not shutil.which(player):
        raise TtsError("Не нашёлся проигрыватель звука (afplay, paplay или aplay)")
    try:
        subprocess.run([player, str(wav)], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as exc:  # check=True: проигрыватель мог упасть с кодом != 0
        log.info("Проигрыватель звука не справился: %s", exc)  # строка команды — только в журнал
        raise TtsError("Не получилось проиграть звук: подробности в govorilka.log") from exc


_speaking = threading.Lock()


def spoken_text(markdown: object) -> str:
    """Markdown (итоги) — в текст для озвучки: разметку не произносим, слова оставляем.

    Мусор — пустая строка: вызывать проще, чем проверять типы у каждого текста.
    """
    if not isinstance(markdown, str):
        return ""
    text = re.sub(r"```.*?```", " ", markdown, flags=re.DOTALL)  # блоки кода голосом не читаются
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"^\s{0,3}#{1,6}\s*", "", text, flags=re.MULTILINE)  # заголовки — просто словами
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.MULTILINE)  # списки — просто предложениями
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # ссылки — только подписанное
    text = text.replace("**", "").replace("__", "")
    return re.sub(r"\s+", " ", text).strip()


def speak(text: str, key: str = "dmitri", on_status=lambda _: None, cancelled=lambda: False) -> None:
    """Говорит текст голосом: синтез и проигрывание. Долгая — вызывайте из своего потока."""
    with _speaking:
        wav = synthesize(text, key, on_status, cancelled)
        try:
            _play(wav)
        finally:
            wav.unlink(missing_ok=True)


def speak_async(text: str, key: str = "dmitri", on_error=lambda _: None) -> threading.Thread:
    """Говорит текст в фоне, чтобы интерфейс не замирал. Ошибки показывает через on_error."""

    def run() -> None:
        try:
            speak(text, key, on_status=lambda _: None, cancelled=lambda: False)
        except TtsError as exc:
            log.warning("Озвучка не получилась: %s", exc)
            on_error(str(exc))
        except Exception:  # noqa: BLE001 — озвучка не должна ломать работу
            log.exception("Озвучка не получилась")
            on_error("Озвучка не получилась")

    thread = threading.Thread(target=run, name="tts", daemon=True)
    thread.start()
    return thread
