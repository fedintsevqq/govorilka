"""Пакеты Linux: скрипт сборки .deb."""

import shutil
import subprocess
from pathlib import Path

import pytest

dpkg = shutil.which("dpkg-deb")
pytestmark = pytest.mark.skipif(dpkg is None, reason="dpkg-deb есть только на Debian/Ubuntu")


def test_make_deb_builds_a_valid_package(tmp_path: Path):
    binary = tmp_path / "Govorilka"
    binary.write_text("#!/bin/sh\necho govorilka\n", encoding="utf-8")
    binary.chmod(0o755)
    out = tmp_path / "out"
    script = Path(__file__).resolve().parents[1] / "tools" / "make_deb.sh"
    result = subprocess.run(
        ["bash", str(script), str(binary), "0.7.0", str(out)],
        capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    deb = out / "govorilka_0.7.0_amd64.deb"
    assert deb.exists()

    info = subprocess.run([dpkg, "--info", str(deb)], capture_output=True, text=True).stdout
    assert "Package: govorilka" in info and "Version: 0.7.0" in info
    assert "Architecture: amd64" in info
    # запись звука идёт через PulseAudio/PipeWire (libpulse-simple): без libpulse0 пакет ставился бы
    # на чистую систему без возможности записывать
    assert "libpulse0" in info

    listing = subprocess.run([dpkg, "--contents", str(deb)], capture_output=True, text=True).stdout
    assert "./usr/bin/govorilka" in listing  # бинарник в PATH
    assert "./usr/share/applications/govorilka.desktop" in listing  # ярлык в меню приложений
    assert "hicolor/256x256/apps/govorilka.png" in listing  # значок


def test_make_deb_accepts_a_dev_version(tmp_path: Path):
    # сборка без тега передаёт версию «dev», а dpkg требует цифру в начале
    binary = tmp_path / "Govorilka"
    binary.write_text("#!/bin/sh\n", encoding="utf-8")
    binary.chmod(0o755)
    out = tmp_path / "out"
    script = Path(__file__).resolve().parents[1] / "tools" / "make_deb.sh"
    result = subprocess.run(["bash", str(script), str(binary), "dev", str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    deb = out / "govorilka_0.0.0~dev_amd64.deb"
    assert deb.exists()
    info = subprocess.run([dpkg, "--info", str(deb)], capture_output=True, text=True).stdout
    assert "Version: 0.0.0~dev" in info


def test_make_deb_requires_arguments(tmp_path: Path):
    script = Path(__file__).resolve().parents[1] / "tools" / "make_deb.sh"
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert result.returncode != 0  # без бинарника и версии — понятная ошибка, а не пустой пакет
