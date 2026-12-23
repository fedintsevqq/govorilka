"""Ключи API в хранилище паролей: ошибки Windows называют код, а ключ с Linux приходит без перевода строки."""

import ctypes
import subprocess
import sys
import types

import pytest

from govorilka import secrets_store


class _FakeCredWrite:
    def __init__(self, result: bool):
        self.result = result
        self.calls = 0

    def __call__(self, *_args):
        self.calls += 1
        return self.result


def test_windows_failure_names_the_code(monkeypatch):
    # ctypes.GetLastError не существует: старое место роняло AttributeError вместо понятной ошибки
    fake = _FakeCredWrite(False)
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(advapi32=types.SimpleNamespace(CredWriteW=fake)),
                        raising=False)
    monkeypatch.setattr(secrets_store, "_last_error", lambda: 87)
    with pytest.raises(secrets_store.SecretError) as caught:
        secrets_store._win_set("key", "секрет")
    assert "87" in str(caught.value)
    assert fake.calls == 1


def test_linux_get_strips_trailing_newline(monkeypatch):
    # secret-tool печатает секрет с переводом строки; с ним ключ не годится в заголовок HTTP
    monkeypatch.setattr(sys, "platform", "linux")  # путь хранилища не зависит от машины прогона
    monkeypatch.setattr(secrets_store, "_linux_tool", lambda args, value=None: subprocess.CompletedProcess(
        args, 0, stdout="sk-12345\n", stderr=""))
    assert secrets_store.get_secret("key") == "sk-12345"


def test_linux_get_without_secret_is_empty(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets_store, "_linux_tool", lambda args, value=None: subprocess.CompletedProcess(
        args, 1, stdout="", stderr="нет такого"))
    assert secrets_store.get_secret("key") == ""


def test_empty_value_deletes_secret(monkeypatch):
    deleted = []
    monkeypatch.setattr(secrets_store, "delete_secret", lambda name, strict=False: deleted.append(name))
    secrets_store.set_secret("key", "")
    assert deleted == ["key"]


def test_last_error_is_int():
    assert isinstance(secrets_store._last_error(), int)


def test_missing_store_is_not_an_error_with_traceback(monkeypatch, caplog):
    # на Linux без libsecret хранилища просто нет: это обычное дело, в журнале — строка, а не трассировка
    def missing(args, value=None):
        raise secrets_store.SecretError("Хранилище паролей: установите libsecret (команда secret-tool)")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets_store, "_linux_tool", missing)
    with caplog.at_level("INFO"):
        assert secrets_store.get_secret("key") == ""
    assert "libsecret" in caplog.text
    assert "Traceback" not in caplog.text
    assert all(record.levelname != "ERROR" for record in caplog.records)


def test_slow_store_is_a_secret_error_not_an_english_timeout(monkeypatch):
    # зависший secret-tool: человеку достанется русская SecretError, а не «timed out» из subprocess
    def slow(args, value=None):
        raise subprocess.TimeoutExpired(args, 20)

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets_store, "_linux_tool", slow)
    with pytest.raises(secrets_store.SecretError, match="не ответило"):
        secrets_store.set_secret("key", "секрет")


def test_deleting_through_set_secret_reports_a_broken_store(monkeypatch):
    # пустое значение — удаление: если хранилище отказало, вызывающий это должен узнать, а не услышать «удалено»
    def broken(name):
        raise secrets_store.SecretError("Хранилище паролей недоступно")

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(secrets_store, "_linux_delete", broken)
    with pytest.raises(secrets_store.SecretError):
        secrets_store.set_secret("key", "")


def test_secret_name_must_be_a_nonempty_string(monkeypatch):
    # имя ключа None/пустое раньше превращалось в «Govorilka:None» и тихо писалось не туда;
    # хранилище при этом вообще не дёргаем
    monkeypatch.setattr(sys, "platform", "linux")
    calls = []

    def fake_tool(args, value=None):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    monkeypatch.setattr(secrets_store, "_linux_tool", fake_tool)
    assert secrets_store.get_secret(None) == ""
    assert secrets_store.get_secret("") == ""
    with pytest.raises(secrets_store.SecretError):
        secrets_store.set_secret(None, "секрет")
    with pytest.raises(secrets_store.SecretError):
        secrets_store.set_secret("", "секрет")
    secrets_store.delete_secret(None)  # без strict молча выходим
    with pytest.raises(secrets_store.SecretError):
        secrets_store.delete_secret(None, strict=True)
    assert calls == []
