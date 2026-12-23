"""Пакеты Linux: скрипты сборки .deb и AppImage."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

dpkg = shutil.which("dpkg-deb")
deb_only = pytest.mark.skipif(dpkg is None, reason="dpkg-deb есть только на Debian/Ubuntu")


# AppImage и установщик .app собираются shell-скриптами для macOS и Linux: на Windows их не собирают
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="shell-сборка для macOS и Linux")

ROOT = Path(__file__).resolve().parents[1]


def make_binary(tmp_path: Path) -> Path:
    binary = tmp_path / "Govorilka"
    binary.write_text("#!/bin/sh\necho govorilka\n", encoding="utf-8")
    binary.chmod(0o755)
    return binary


@deb_only
def test_make_deb_builds_a_valid_package(tmp_path: Path):
    binary = make_binary(tmp_path)
    out = tmp_path / "out"
    script = ROOT / "tools" / "make_deb.sh"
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


@deb_only
def test_make_deb_accepts_a_dev_version(tmp_path: Path):
    # сборка без тега передаёт версию «dev», а dpkg требует цифру в начале
    binary = make_binary(tmp_path)
    out = tmp_path / "out"
    script = ROOT / "tools" / "make_deb.sh"
    result = subprocess.run(["bash", str(script), str(binary), "dev", str(out)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    deb = out / "govorilka_0.0.0~dev_amd64.deb"
    assert deb.exists()
    info = subprocess.run([dpkg, "--info", str(deb)], capture_output=True, text=True).stdout
    assert "Version: 0.0.0~dev" in info


@deb_only
def test_make_deb_requires_arguments(tmp_path: Path):
    script = ROOT / "tools" / "make_deb.sh"
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert result.returncode != 0  # без бинарника и версии — понятная ошибка, а не пустой пакет


def fake_appimagetool(tmp_path: Path, seen: Path) -> Path:
    """Подмена appimagetool: записывает, что увидела в AppDir, и «собирает» файл из его содержимого."""
    tool = tmp_path / "fake-appimagetool"
    tool.write_text(
        "#!/bin/sh\n"
        'appdir=""\nout=""\nfor arg in "$@"; do\n'
        '  case "$arg" in -*) ;; *) if [ -z "$appdir" ]; then appdir="$arg"; else out="$arg"; fi ;; esac\ndone\n'
        f'echo "appdir=$appdir" > "{seen}"\n'
        f'test -L "$appdir/AppRun" && echo "apprun=yes" >> "{seen}"\n'
        f'test -x "$appdir/usr/bin/govorilka" && echo "binary=yes" >> "{seen}"\n'
        f'test -f "$appdir/govorilka.desktop" && echo "desktop=yes" >> "{seen}"\n'
        f'test -f "$appdir/govorilka.png" && echo "icon=yes" >> "{seen}"\n'
        f'cp "$appdir/govorilka.desktop" "$out"\n',
        encoding="utf-8",
    )
    tool.chmod(0o755)
    return tool


@posix_only
def test_make_appimage_assembles_a_valid_appdir(tmp_path: Path):
    # AppImage собирается из AppDir: AppRun, бинарник, ярлык и значок на своих местах
    binary = make_binary(tmp_path)
    out = tmp_path / "out"
    seen = tmp_path / "seen.txt"
    tool = fake_appimagetool(tmp_path, seen)
    script = ROOT / "tools" / "make_appimage.sh"
    result = subprocess.run(
        ["bash", str(script), str(binary), "0.7.0", str(out)],
        capture_output=True, text=True, env={"PATH": "/usr/bin:/bin", "APPIMAGETOOL": str(tool)},
    )
    assert result.returncode == 0, result.stderr
    content = seen.read_text(encoding="utf-8")
    assert "apprun=yes" in content   # AppRun ведёт на бинарник
    assert "binary=yes" in content   # программа запускается
    assert "desktop=yes" in content  # ярлык в меню
    assert "icon=yes" in content     # значок
    package = out / "Govorilka-0.7.0-linux-x64.AppImage"
    assert package.exists()
    desktop_text = package.read_text(encoding="utf-8")
    assert "Name[ru]=Говорилка" in desktop_text  # ярлык доехал до сборки
    # Exec в ярлыке обязан совпадать с именем бинарника: Linux различает регистр, «govorilka» ≠ «Govorilka»
    exec_line = next(line for line in desktop_text.splitlines() if line.startswith("Exec="))
    binary_name = exec_line.split("=", 1)[1].split()[0]
    assert binary_name == "govorilka"


@posix_only
def test_make_appimage_requires_arguments(tmp_path: Path):
    script = ROOT / "tools" / "make_appimage.sh"
    result = subprocess.run(["bash", str(script)], capture_output=True, text=True)
    assert result.returncode != 0


def test_spec_version_fields_are_always_numeric():
    # Info.plist требует цифры: и короткая версия, и номер сборки берутся из PLIST_VERSION («0.0.0» для пробной)
    spec = (ROOT / "govorilka.spec").read_text(encoding="utf-8")
    assert '"CFBundleShortVersionString": PLIST_VERSION' in spec
    assert '"CFBundleVersion": PLIST_VERSION' in spec


def _pinned(name: str) -> str:
    for line in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines():
        if line.startswith(f"{name}=="):
            return line.split("==", 1)[1].split()[0]
    raise AssertionError(f"{name} не запинен в requirements.txt")


def test_pyside6_addons_pinned_same_version_as_essentials():
    # M2 шаг 4: QtMultimedia живёт в Addons; версии Essentials и Addons обязаны совпадать —
    # pip такую пару не соберёт, а рассинхрон в requirements.txt дал бы нерабочую сборку
    assert _pinned("PySide6-Addons") == _pinned("PySide6-Essentials")


def test_spec_ships_qtmultimedia_but_does_not_exclude_it():
    # M2 шаг 4: плеер видео импортирует только QML — PyInstaller увидит модуль лишь по hiddenimports,
    # а QML-плагин доберётся только если QtMultimedia есть в списке qt_qml_modules и не в excludes
    spec = (ROOT / "govorilka.spec").read_text(encoding="utf-8")
    assert '"PySide6.QtMultimedia"' in spec
    assert '"QtMultimedia"' in spec
    excludes = spec.split("excludes=[", 1)[1].split("]")[0]
    assert "QtMultimedia" not in excludes
