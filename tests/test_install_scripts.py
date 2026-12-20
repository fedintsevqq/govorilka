"""install.sh — установщик для Mac одной командой. Проверяем на стабах команд системы."""

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# install.sh — установщик для Mac: запускаем его только там, где есть настоящий sh
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="install.sh — установщик macOS")
DIGEST = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"


def make_stubs(tmp_path: Path) -> Path:
    """Команды macOS: curl отдаёт релиз и образ, hdiutil «монтирует» его, ditto копирует."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    dmg = tmp_path / "govorilka.dmg"
    dmg.write_text("образ", encoding="utf-8")

    scripts = {
        "uname": "#!/bin/sh\necho arm64\n",
        "curl": f'''#!/bin/sh
for last in "$@"; do :; done
case "$last" in
  *release.json) printf '%s' '{{"assets":[{{"name":"Govorilka-0.7.0-macos-apple-silicon.dmg","browser_download_url":"https://example/dmg","digest":"sha256:{DIGEST}","size":1}}]}}' > "$last" ;;
  *) cp "{dmg}" "$last" ;;
esac
''',
        "plutil": '''#!/bin/sh
# plutil -extract <путь> raw -o - <файл>
path="$2"
case "$path" in
  assets) echo 1 ;;
  assets.0.name) echo "Govorilka-0.7.0-macos-apple-silicon.dmg" ;;
  assets.0.browser_download_url) echo "https://example/dmg" ;;
  assets.0.digest) echo "sha256:9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08" ;;
esac
''',
        "shasum": f'''#!/bin/sh
echo "{DIGEST}  $2"
''',
        "hdiutil": '''#!/bin/sh
# hdiutil attach ... -mountpoint <dir> <образ>
if [ "$1" = "attach" ]; then
  for last in "$@"; do :; done
  mount=""
  prev=""
  for arg in "$@"; do
    if [ "$prev" = "-mountpoint" ]; then mount="$arg"; fi
    prev="$arg"
  done
  mkdir -p "$mount/Govorilka.app/Contents/MacOS"
  echo "новая версия" > "$mount/Govorilka.app/Contents/MacOS/Govorilka"
fi
exit 0
''',
        "ditto": '''#!/bin/sh
cp -R "$1" "$2"
''',
        "osascript": "#!/bin/sh\nexit 0\n",
        "codesign": "#!/bin/sh\nexit 0\n",
        "xattr": "#!/bin/sh\nexit 0\n",
        "open": "#!/bin/sh\nexit 0\n",
    }
    for name, text in scripts.items():
        stub = bin_dir / name
        stub.write_text(text, encoding="utf-8")
        stub.chmod(0o755)
    return bin_dir


def run_install(tmp_path: Path, app: Path) -> subprocess.CompletedProcess[str]:
    bin_dir = make_stubs(tmp_path)
    return subprocess.run(
        ["bash", str(ROOT / "install.sh")],
        capture_output=True, text=True,
        env={"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path),
             "GOVORILKA_APP": str(app), "GOVORILKA_NO_OPEN": "1"},
    )


def test_install_sh_installs_the_app_and_cleans_up(tmp_path: Path):
    app = tmp_path / "Applications" / "Govorilka.app"
    result = run_install(tmp_path, app)
    assert result.returncode == 0, result.stderr
    assert (app / "Contents" / "MacOS" / "Govorilka").read_text(encoding="utf-8").strip() == "новая версия"
    assert not (app.parent / "Govorilka.app.new").exists()  # временная копия убрана


def test_install_sh_discards_a_stale_copy_from_a_crashed_run(tmp_path: Path):
    # прошлая установка оборвалась и оставила мусор в «новой» копии: он не должен попасть в программу
    app = tmp_path / "Applications" / "Govorilka.app"
    app.parent.mkdir(parents=True)
    stale = app.parent / "Govorilka.app.new"
    stale.mkdir()
    (stale / "мусор.txt").write_text("от прошлой установки", encoding="utf-8")
    result = run_install(tmp_path, app)
    assert result.returncode == 0, result.stderr
    assert not (app / "мусор.txt").exists()
    assert not stale.exists()
