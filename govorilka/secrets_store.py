"""Ключи API в системном хранилище паролей: «Диспетчер учётных данных» Windows и «Связка ключей» macOS.

В settings.json ключ не пишется никогда: файл настроек лежит открыто, его можно случайно отправить вместе с логом.
"""

from __future__ import annotations

import ctypes
import logging
import subprocess
import sys

log = logging.getLogger(__name__)

SERVICE = "Govorilka"


class SecretError(RuntimeError):
    """Хранилище паролей отказало: текст показываем человеку."""


# ---------- Windows: Credential Manager (advapi32) ----------

CRED_TYPE_GENERIC = 1
CRED_PERSIST_LOCAL_MACHINE = 2


class _Credential(ctypes.Structure):
    _fields_ = [
        ("Flags", ctypes.c_uint32), ("Type", ctypes.c_uint32), ("TargetName", ctypes.c_wchar_p),
        ("Comment", ctypes.c_wchar_p), ("LastWritten", ctypes.c_uint64), ("CredentialBlobSize", ctypes.c_uint32),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)), ("Persist", ctypes.c_uint32),
        ("AttributeCount", ctypes.c_uint32), ("Attributes", ctypes.c_void_p), ("TargetAlias", ctypes.c_wchar_p),
        ("UserName", ctypes.c_wchar_p),
    ]


def _target(name: str) -> str:
    return f"{SERVICE}:{name}"


def _last_error() -> int:
    """Код последней ошибки Win32: ctypes.get_last_error есть только на Windows, на остальных 0."""
    get_last_error = getattr(ctypes, "get_last_error", None)
    return int(get_last_error()) if get_last_error else 0


def _win_set(name: str, value: str) -> None:
    blob = value.encode("utf-16-le")
    buffer = (ctypes.c_ubyte * len(blob)).from_buffer_copy(blob)
    cred = _Credential(
        Type=CRED_TYPE_GENERIC, TargetName=_target(name), CredentialBlobSize=len(blob),
        CredentialBlob=ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)), Persist=CRED_PERSIST_LOCAL_MACHINE,
        UserName=SERVICE,
    )
    if not ctypes.windll.advapi32.CredWriteW(ctypes.byref(cred), 0):  # type: ignore[attr-defined]
        raise SecretError(f"Windows не сохранил ключ (код {_last_error()})")


def _win_get(name: str) -> str:
    pointer = ctypes.POINTER(_Credential)()
    advapi = ctypes.windll.advapi32  # type: ignore[attr-defined]
    if not advapi.CredReadW(_target(name), CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        return ""
    try:
        cred = pointer.contents
        raw = ctypes.string_at(cred.CredentialBlob, cred.CredentialBlobSize)
        return raw.decode("utf-16-le")
    finally:
        advapi.CredFree(pointer)


def _win_delete(name: str) -> None:
    ctypes.windll.advapi32.CredDeleteW(_target(name), CRED_TYPE_GENERIC, 0)  # type: ignore[attr-defined]


# ---------- macOS: Keychain через /usr/bin/security ----------


def _quote(arg: str) -> str:
    """Кавычки для команды security -i: секрет и имя не должны выйти за пределы своей строки."""
    return "'" + arg.replace("'", "'\\''") + "'"


def _mac_set(name: str, value: str) -> None:
    # -U обновляет, если ключ уже был. Команда уходит в security -i через stdin: ключ не виден в ps другим процессам
    command = f"add-generic-password -U -s {_quote(SERVICE)} -a {_quote(name)} -w {_quote(value)}\n"
    result = subprocess.run(
        ["/usr/bin/security", "-i"],
        input=command, capture_output=True, text=True, timeout=20, check=False,
    )
    if result.returncode != 0:
        raise SecretError(f"Связка ключей не сохранила ключ: {result.stderr.strip()[:200]}")


def _mac_get(name: str) -> str:
    result = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", SERVICE, "-a", name, "-w"],
        capture_output=True, text=True, timeout=20, check=False,
    )
    return result.stdout.rstrip("\n") if result.returncode == 0 else ""


def _mac_delete(name: str) -> None:
    subprocess.run(["/usr/bin/security", "delete-generic-password", "-s", SERVICE, "-a", name],
                   capture_output=True, timeout=20, check=False)


# ---------- Linux: secret-tool из libsecret (GNOME Keyring, KWallet через Secret Service) ----------

def _linux_tool(args: list[str], value: str | None = None) -> subprocess.CompletedProcess[str]:
    import shutil

    if not shutil.which("secret-tool"):
        raise SecretError("Хранилище паролей: установите libsecret (команда secret-tool)")
    return subprocess.run(["secret-tool", *args], input=value, capture_output=True, text=True, timeout=20, check=False)


def _linux_set(name: str, value: str) -> None:
    # секрет приходит через stdin, а не аргументом: его не видно в списке процессов
    result = _linux_tool(["store", "--label", f"{SERVICE}:{name}", "service", SERVICE, "name", name], value)
    if result.returncode != 0:
        raise SecretError(f"Хранилище паролей не сохранило ключ: {result.stderr.strip()[:200]}")


def _linux_get(name: str) -> str:
    result = _linux_tool(["lookup", "service", SERVICE, "name", name])
    # secret-tool печатает секрет с переводом строки: с ним ключ не годится в заголовок HTTP
    return result.stdout.rstrip("\n") if result.returncode == 0 else ""


def _linux_delete(name: str) -> None:
    _linux_tool(["clear", "service", SERVICE, "name", name])


# ---------- общий вход ----------


def _bad_name(name: object) -> bool:
    """Имя ключа не строка или пустое: такое имя превратится в «Govorilka:None» и секрет уйдёт не туда."""
    return not isinstance(name, str) or not name


def set_secret(name: str, value: str) -> None:
    """Сохраняет секрет; пустое значение удаляет его.

    Отказ хранилища — SecretError с русской причиной: вызывающий (окно) показывает её человеку,
    а не «всё сохранено» и не английский текст subprocess."""
    if _bad_name(name):
        raise SecretError("Не указано имя ключа в хранилище паролей")
    if not value:
        delete_secret(name, strict=True)
        return
    try:
        if sys.platform == "win32":
            _win_set(name, value)
        elif sys.platform == "darwin":
            _mac_set(name, value)
        else:
            _linux_set(name, value)
    except SecretError:
        raise
    except Exception as exc:  # noqa: BLE001 — подпроцесс хранилища не ответил вовремя и т.п.
        raise SecretError("Хранилище паролей не ответило: попробуйте ещё раз") from exc


def get_secret(name: str) -> str:
    """Секрет или пустая строка, если его нет или хранилище недоступно."""
    if _bad_name(name):
        return ""
    try:
        if sys.platform == "win32":
            return _win_get(name)
        if sys.platform == "darwin":
            return _mac_get(name)
        return _linux_get(name)
    except SecretError as exc:
        # хранилища нет вовсе (например, на Linux без libsecret) — это обычное дело, а не сбой: просим ключ ввести
        log.info("Хранилище паролей недоступно: %s", exc)
    except Exception:  # noqa: BLE001 — нет ключа: просто попросим ввести
        log.exception("Не прочитал ключ из хранилища паролей")
    return ""


def delete_secret(name: str, strict: bool = False) -> None:
    """Удаляет секрет. strict — отказ не прячем: он нужен там, где человеку обещают «ключ удалён»."""
    if _bad_name(name):
        if strict:
            raise SecretError("Не указано имя ключа в хранилище паролей")
        return
    try:
        if sys.platform == "win32":
            _win_delete(name)
        elif sys.platform == "darwin":
            _mac_delete(name)
        else:
            _linux_delete(name)
    except SecretError as exc:
        if strict:
            raise
        log.info("Хранилище паролей недоступно: %s", exc)
    except Exception as exc:  # noqa: BLE001
        if strict:
            raise SecretError("Хранилище паролей не ответило: попробуйте ещё раз") from exc
        log.exception("Не удалил ключ из хранилища паролей")
