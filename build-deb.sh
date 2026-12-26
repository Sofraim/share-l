#!/usr/bin/env bash
set -e

VERSION="$(python3 -c 'from share_l import __version__; print(__version__)')"
VERSION="${VERSION/rc/~rc}"
BUILD_DIR="$(mktemp -d)"
trap 'rm -rf -- "$BUILD_DIR"' EXIT

echo "📦 Сборка .deb пакета для Share-L..."
mkdir -p "$BUILD_DIR/usr/share/share-l"
mkdir -p "$BUILD_DIR/usr/bin"
mkdir -p "$BUILD_DIR/usr/share/applications"
mkdir -p "$BUILD_DIR/usr/share/icons/hicolor/scalable/apps"

# Копируем исходники python
mkdir -p "$BUILD_DIR/usr/share/share-l/share_l"
cp share_l/*.py "$BUILD_DIR/usr/share/share-l/share_l/"
cp pyproject.toml LICENSE README.md "$BUILD_DIR/usr/share/share-l/"

# Создаем бинарник-обертку
cat << 'LAUNCHER' > "$BUILD_DIR/usr/bin/share-l"
#!/usr/bin/env bash
cd /usr/share/share-l
exec /usr/bin/python3 -Es -m share_l.main "$@"
LAUNCHER
chmod +x "$BUILD_DIR/usr/bin/share-l"

# Создаем .desktop ярлык
cat << 'DESKTOP' > "$BUILD_DIR/usr/share/applications/share-l.desktop"
[Desktop Entry]
Name=Share-L
Comment=Screen capture, file sharing and productivity tool for Linux
Exec=/usr/bin/share-l
Icon=applets-screenshooter
Terminal=false
Type=Application
Categories=Utility;Graphics;
DESKTOP

# Копируем метаданные DEBIAN
cp -r packaging/deb/DEBIAN "$BUILD_DIR/"
sed -i "s/^Version: .*/Version: $VERSION/" "$BUILD_DIR/DEBIAN/control"
chmod 755 "$BUILD_DIR/DEBIAN/postinst" 2>/dev/null || true

# Собираем пакет
dpkg-deb --root-owner-group --build "$BUILD_DIR" "share-l_${VERSION}_all.deb"
echo "✅ Готово! Пакет создан: share-l_${VERSION}_all.deb"
echo "Установка: sudo apt install ./share-l_${VERSION}_all.deb"
