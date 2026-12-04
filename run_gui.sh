#!/usr/bin/env sh
# Launch the SVS save editor GUI from this directory.
cd "$(dirname "$0")" || exit 1
exec python3 svs_save_gui.py "$@"
