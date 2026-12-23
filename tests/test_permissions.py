"""Разрешения macOS: что показать человеку, сброс через tccutil и работа вне macOS."""

import subprocess
import sys

import pytest

from govorilka import permissions


def test_microphone_status_is_decoded():
    assert permissions.decode_microphone(None) is None  # ещё не спрашивали
    assert permissions.decode_microphone(0) is None
    assert permissions.decode_microphone(3) is True  # AVAuthorizationStatus.authorized
    assert permissions.decode_microphone(2) is False  # запрещено
    assert permissions.decode_microphone(1) is False  # ограничено — доступа всё равно нет


def test_automation_status_is_decoded():
    assert permissions.decode_automation(0) is True
    assert permissions.decode_automation(permissions.AE_NOT_PERMITTED) is False
    assert permissions.decode_automation(-1744) is None  # ещё не спрашивали
    assert permissions.decode_automation(None) is None


def test_unknown_library_is_not_an_error():
    # на Linux и Windows этих библиотек нет: «неизвестно» вместо падения
    assert permissions._call_bool("/System/Library/Frameworks/Нет.framework/Нет", "НетФункции") is None


def test_outside_macos_everything_is_unknown(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert permissions.access_status() == {key: None for key, *_ in permissions.ACCESS_ROWS}
    assert permissions.can_reset() is False


def test_reset_is_only_for_the_built_app(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(permissions, "FROZEN", False)
    assert permissions.can_reset() is False  # у запуска из исходников нет своего идентификатора
    monkeypatch.setattr(permissions, "FROZEN", True)
    assert permissions.can_reset() is True


def test_reset_permission_success(monkeypatch):
    seen = {}

    def run(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", run)
    assert permissions.reset_permission("Microphone", "ru.govorilka.app") is None
    assert seen["command"] == ["tccutil", "reset", "Microphone", "ru.govorilka.app"]
    assert seen["kwargs"]["timeout"] == 15  # система может зависнуть — ждём не бесконечно


def test_reset_permission_reports_system_error(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 1, "", "service not found"))  # noqa: ARG005
    assert permissions.reset_permission("Microphone") == "service not found"


def test_reset_permission_without_output_uses_code(monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a[0], 7, "", ""))  # noqa: ARG005
    assert "7" in (permissions.reset_permission("Accessibility") or "")


def test_reset_permission_when_tccutil_is_missing(monkeypatch):
    def missing(*_args, **_kwargs):
        raise FileNotFoundError("tccutil")

    monkeypatch.setattr(subprocess, "run", missing)
    assert permissions.reset_permission("Microphone")


def test_reset_all_names_every_failed_service(monkeypatch):
    def reset(service, bundle_id=permissions.BUNDLE_ID):  # noqa: ARG001
        return "нет доступа" if service == "ScreenCapture" else None

    monkeypatch.setattr(permissions, "reset_permission", reset)
    problems = permissions.reset_all("ru.govorilka.app")
    assert problems == ["ScreenCapture: нет доступа"]  # видно, что именно не сбросилось


def test_privacy_link_points_to_the_right_pane():
    assert permissions.privacy_link("Microphone").endswith("Privacy_Microphone")
    assert permissions.privacy_link("ScreenCapture").startswith("x-apple.systempreferences:")


def test_signing_identity_is_empty_outside_the_app(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert permissions.signing_identity() == ""


def test_reset_permission_survives_garbage_arguments():
    # служба/приложение не строкой: русский текст ошибки, а не TypeError из subprocess ещё до запуска tccutil
    assert permissions.reset_permission("Microphone", None)
    assert permissions.reset_permission(None, "com.example")
    assert permissions.reset_permission(123, 456)


def test_call_bool_survives_garbage_arguments():
    # библиотека/функция мусором: «неизвестно» (None), а не TypeError из ctypes
    assert permissions._call_bool(123, "f") is None
    assert permissions._call_bool("nolib", 123) is None
    assert permissions._call_bool(None, None) is None
