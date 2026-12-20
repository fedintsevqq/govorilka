#!/bin/bash
# Пакет AppImage из собранной Говорилки (Linux x64): один файл, который запускается без установки.
# Использование: tools/make_appimage.sh <путь-к-бинарнику> <версия> <папка-для-AppImage>
# Переменная APPIMAGETOOL подменяет утилиту сборки (в тестах — без скачивания).
set -euo pipefail

BINARY="${1:?укажите путь к собранному бинарнику Govorilka}"
VERSION="${2:?укажите версию (например 0.7.0)}"
OUT_DIR="${3:-dist}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TOOL="${APPIMAGETOOL:-}"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

APPDIR="$STAGE/Govorilka.AppDir"
mkdir -p "$APPDIR/usr/bin" "$APPDIR/usr/share/applications" "$APPDIR/usr/share/icons/hicolor/256x256/apps"

# имя бинарника совпадает с Exec в ярлыке и StartupWMClass (как в .deb): Linux различает регистр
cp "$BINARY" "$APPDIR/usr/bin/govorilka"
chmod 755 "$APPDIR/usr/bin/govorilka"
cp "$ROOT/govorilka/assets/icon.png" "$APPDIR/usr/share/icons/hicolor/256x256/apps/govorilka.png"
# значок и ярлык дублируются в корень: их читают appimagetool и окружения при показе в меню
cp "$ROOT/govorilka/assets/icon.png" "$APPDIR/govorilka.png"

cat > "$APPDIR/usr/share/applications/govorilka.desktop" << EOF
[Desktop Entry]
Type=Application
Name=Govorilka
Name[ru]=Говорилка
Comment=Запись созвонов, расшифровка и итоги на вашем компьютере
Comment[ru]=Запись созвонов, расшифровка и итоги на вашем компьютере
Exec=govorilka
Icon=govorilka
Terminal=false
Categories=Office;AudioVideo;Audio;
StartupWMClass=govorilka
EOF
cp "$APPDIR/usr/share/applications/govorilka.desktop" "$APPDIR/govorilka.desktop"

ln -s usr/bin/govorilka "$APPDIR/AppRun"

if [ -z "$TOOL" ]; then
  TOOL="$STAGE/appimagetool"
  curl -fsSL -o "$TOOL" https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage
  chmod +x "$TOOL"
fi

mkdir -p "$OUT_DIR"
OUT="$OUT_DIR/Govorilka-${VERSION}-linux-x64.AppImage"
# --appimage-extract-and-run: сборке не нужен FUSE, которого нет в сборочных машинах
ARCH=x86_64 "$TOOL" --appimage-extract-and-run -n "$APPDIR" "$OUT"
chmod +x "$OUT"
echo "Готово: $OUT"
