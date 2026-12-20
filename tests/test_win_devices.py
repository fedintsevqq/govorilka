"""Устройства Windows по умолчанию через Core Audio: comtypes и ctypes подменяются.

Модуль нужен, чтобы замечать смену наушников: PortAudio читает список устройств один раз при запуске.
"""

import ctypes
import sys
import types

import pytest

class _ComError(Exception):
    pass


@pytest.fixture()
def win_devices(monkeypatch):
    """Подменённый comtypes: интерфейсы — заглушки, создание объекта отдаёт наш перечислитель."""
    created = {}

    # интерфейсы COM — это ctypes-структуры: POINTER(IMMDevice) должен строиться
    class IUnknown(ctypes.Structure):
        pass

    def COMMETHOD(*args):
        return args

    class GUID(ctypes.Structure):
        _fields_ = [("Data1", ctypes.c_uint32), ("Data2", ctypes.c_uint16),
                    ("Data3", ctypes.c_uint16), ("Data4", ctypes.c_ubyte * 8)]

        def __init__(self, text=""):
            super().__init__()
            self.text = text

    module = types.SimpleNamespace(
        COMError=_ComError, COMMETHOD=COMMETHOD, GUID=GUID, HRESULT=0, IUnknown=IUnknown,
        CLSCTX_INPROC_SERVER=1, CoInitialize=lambda: None, CoUninitialize=lambda: None,
        CoCreateInstance=lambda clsid, interface, flags: created["enumerator"],
    )
    monkeypatch.setitem(sys.modules, "comtypes", module)
    # модуль грузим из файла, не трогая настоящий пакет: comtypes на других системах нет
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location(
        "win_devices_under_test", Path(__file__).resolve().parent.parent / "govorilka" / "win_devices.py")
    fresh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(fresh)
    return types.SimpleNamespace(module=fresh, created=created, comtypes=module)


class _Enumerator:
    def __init__(self, devices):
        self._devices = devices
        self.defaults = []

    def GetDefaultAudioEndpoint(self, flow, role):  # noqa: N802
        self.defaults.append((flow, role))
        device = self._devices.get(flow)
        if isinstance(device, Exception):
            raise device
        return device


class _Device:
    def __init__(self, address):
        self._address = address
        self.released = False

    def GetId(self):  # noqa: N802
        return self._address

    def __del__(self):
        self.released = True


def test_ids_of_both_devices_are_read(win_devices, monkeypatch):
    freed = []
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(
        ole32=types.SimpleNamespace(CoTaskMemFree=freed.append)), raising=False)
    render, capture = _Device(1000), _Device(2000)
    enumerator = _Enumerator({0: render, 1: capture})
    win_devices.created["enumerator"] = enumerator
    monkeypatch.setattr(ctypes, "wstring_at", lambda address: f"device-{address}")
    assert win_devices.module.default_device_ids() == ("device-1000", "device-2000")
    assert enumerator.defaults == [(0, 0), (1, 0)]  # вывод и запись, роль «по умолчанию»
    assert len(freed) == 2  # строки освобождены: их выделила Windows


def test_missing_device_gives_empty_id(win_devices, monkeypatch):
    freed = []
    monkeypatch.setattr(ctypes, "windll", types.SimpleNamespace(
        ole32=types.SimpleNamespace(CoTaskMemFree=freed.append)), raising=False)
    monkeypatch.setattr(ctypes, "wstring_at", lambda address: "never")
    win_devices.created["enumerator"] = _Enumerator({0: _ComError("нет устройства вывода"), 1: _Device(5)})
    assert win_devices.module.default_device_ids() == ("", "never")
    assert len(freed) == 1  # освободили только то, что получили
