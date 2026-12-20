#!/bin/bash
# Пакет .deb из собранной Говорилки (Linux x64): бинарник, значок, ярлык в меню приложений.
# Использование: tools/make_deb.sh <путь-к-бинарнику> <версия> <папка-для-deb>
set -euo pipefail

BINARY="${1:?укажите путь к собранному бинарнику Govorilka}"
VERSION="${2:?укажите версию (например 0.7.0)}"
OUT_DIR="${3:-dist}"
case "$VERSION" in
  [0-9]*) ;;   # версия Debian должна начинаться с цифры
  *) VERSION="0.0.0~$VERSION" ;;   # сборка без тега передаёт «dev» — пакет собирается, но сортируется раньше всех
esac
ARCH="amd64"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

PKG="$STAGE/govorilka"
mkdir -p "$PKG/DEBIAN" "$PKG/usr/bin" "$PKG/usr/share/applications" "$PKG/usr/share/icons/hicolor/256x256/apps"

cp "$BINARY" "$PKG/usr/bin/govorilka"
chmod 755 "$PKG/usr/bin/govorilka"
cp "$ROOT/govorilka/assets/icon.png" "$PKG/usr/share/icons/hicolor/256x256/apps/govorilka.png"

cat > "$PKG/usr/share/applications/govorilka.desktop" << EOF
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

SIZE_KB="$(du -k "$PKG/usr/bin/govorilka" | cut -f1)"
cat > "$PKG/DEBIAN/control" << EOF
Package: govorilka
Version: $VERSION
Architecture: $ARCH
Maintainer: Govorilka <noreply@github.com>
Section: utils
Priority: optional
Installed-Size: $SIZE_KB
Depends: libc6, libglib2.0-0, libgl1, libegl1, libxkbcommon0, libdbus-1-3, libfontconfig1, libpulse0
Description: Запись созвонов, расшифровка и итоги (русская речь, локальные модели)
 Говорилка пишет созвон (ваш микрофон и звук компьютера), распознаёт речь
 локальными моделями, находит имена собеседников и собирает итоги с задачами.
 Ничего не уходит с компьютера: без аккаунтов и без облака.
EOF

mkdir -p "$OUT_DIR"
DEB="$OUT_DIR/govorilka_${VERSION}_${ARCH}.deb"
dpkg-deb --build --root-owner-group "$PKG" "$DEB"
dpkg-deb --info "$DEB" > /dev/null
echo "Готово: $DEB"
