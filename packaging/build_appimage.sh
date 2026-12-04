#!/usr/bin/env bash
# Package an existing Linux PyInstaller build as an AppImage.
#
# Run packaging/build_linux.sh first, then:
#   packaging/build_appimage.sh
#
# For maximum compatibility, build on the oldest glibc you intend to support
# (for example Ubuntu 22.04).  AppImages do not bundle glibc.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

BUNDLE="$ROOT/dist/linux/SVS_Save_Editor"
if [ ! -x "$BUNDLE/SVS_Save_Editor" ]; then
    echo "Missing $BUNDLE; run packaging/build_linux.sh first." >&2
    exit 1
fi

VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo dev)"
APPDIR="$ROOT/build/appimage/SVS_Save_Editor.AppDir"
OUT="$ROOT/dist/SVS_Save_Editor-${VERSION}-x86_64.AppImage"

rm -rf "$APPDIR"
mkdir -p "$APPDIR/usr/bin" \
         "$APPDIR/usr/share/applications" \
         "$APPDIR/usr/share/icons/hicolor/256x256/apps"
cp -a "$BUNDLE" "$APPDIR/usr/bin/SVS_Save_Editor"

install -m 755 "$HERE/appimage/AppRun" "$APPDIR/AppRun"
install -m 644 "$HERE/appimage/svs-save-editor.desktop" \
    "$APPDIR/svs-save-editor.desktop"
install -m 644 "$HERE/assets/svs_save_editor.png" "$APPDIR/svs_save_editor.png"

cp "$APPDIR/svs-save-editor.desktop" \
    "$APPDIR/usr/share/applications/svs-save-editor.desktop"
cp "$APPDIR/svs_save_editor.png" \
    "$APPDIR/usr/share/icons/hicolor/256x256/apps/svs_save_editor.png"

ARCH=x86_64 appimagetool --no-appstream "$APPDIR" "$OUT"
echo "Created $OUT"
