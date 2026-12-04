#!/usr/bin/env bash
# Build the Linux release archive.
#
# Requirements:
#   python3 -m pip install pyinstaller PySide6
#
# Usage:
#   packaging/build_linux.sh [--no-venv]
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

PYTHON="${PYTHON:-python3}"
DIST="$ROOT/dist/linux"
WORK="$ROOT/build/linux"
VERSION="$(git describe --tags --always --dirty 2>/dev/null || echo dev)"
ARCH="$(uname -m)"
OUT="$ROOT/dist/SVS_Save_Editor-${VERSION}-linux-${ARCH}.tar.gz"

rm -rf "$DIST" "$WORK"
"$PYTHON" -m PyInstaller \
    --noconfirm --clean \
    --distpath "$DIST" \
    --workpath "$WORK" \
    "$HERE/svs_save_editor.spec"

# Keep the bundle self-contained but document how to launch it.
cat > "$DIST/SVS_Save_Editor/README.txt" <<'EOF'
SVS Save Editor
===============

Run ./SVS_Save_Editor to start the editor.

Close the game before editing a save, and keep the .bak file the editor
creates until the edited save has loaded successfully in game.
EOF

chmod +x "$DIST/SVS_Save_Editor/SVS_Save_Editor"
mkdir -p "$ROOT/dist"
tar -C "$DIST" -czf "$OUT" "SVS_Save_Editor"
echo "Created $OUT"
