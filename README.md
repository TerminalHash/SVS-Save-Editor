![icon](packaging/assets/svs_save_editor.png)

# SVS Save Editor
A small save/card editor for **Summer Vacation Scramble / Samabake Scramble** (`SVS`).

Features:
- GUI and CLI variants;
- Experimental mod support - can detect some mods, which adding traits, personalities, etc.
- Manual editing of raw save/card data for skilled modders (requires to understand, how game works)
- And so on.

**Do backups before edit actual files, editor still in WIP state!**

Done with help of DeepSeek v4.1 Flash LLM.

### How to use CLI version

```bash
# Show world/character summary
python3 svs_save.py info save.dat

# Dump everything editable as JSON
python3 svs_save.py dump save.dat -o save.json

# Read a value
python3 svs_save.py get save.dat world/WorldName
python3 svs_save.py get save.dat actors/2/charasGameParam/baseParameter/SaveParam/Stamina

# Change one value (writes in place + .bak, or use -o to write a copy)
python3 svs_save.py set save.dat actors/2/charasGameParam/baseParameter/SaveParam/Stamina 999
python3 svs_save.py set save.dat world/WorldName "My World" -o edited.dat --no-backup

# Apply several changes at once
python3 svs_save.py patch save.dat patches.json -o edited.dat

# Rename a character (this edits the character card's HumanData block)
python3 svs_save.py rename save.dat 0 "Last Name" "First Name" -o edited.dat

# Show / set directed favour points (Love Friend Distant Hate)
python3 svs_save.py favor-list save.dat 0
python3 svs_save.py favor save.dat 0 1 10 5 3 2
```

> Character names are **not** stored in `charasGameParam.onesPropertys`.
> That field is an internal ADV name-swap table and can point at other
> characters' names.  The editor reads and writes the real name from the
> character card's `HumanDataParameter` block instead.

`patches.json` is a plain object of path -> value:

```json
{
  "world/WorldName": "Holiday",
  "world/dataCount/Day": 20,
  "actors/2/charasGameParam/baseParameter/SaveParam/Stamina": 999,
  "actors/2/charasGameParam/memory/countParam/hCounter": 50,
  "actors/2/charasGameParam/isVirgin": false
}
```

Run `python3 svs_save.py info save.dat` first to see the actor indices.  The PC
is marked with `*`.  PC detection comes from the save's PC-offset table (the
same table `WorldData.GetBytes` writes and `PreviewSeekPosData.Load` reads); it
is cross-checked against each actor's `charasGameParam.isPC` flag.  Displayed
names come from the character card's `HumanDataParameter` block, not from
`onesPropertys`.

### Building packages

Both scripts use PyInstaller and write a self-contained folder plus an archive
under `dist/`:

```bash
# Linux (run on Linux)
python3 -m pip install pyinstaller PySide6 msgpack
packaging/build_linux.sh
packaging/build_appimage.sh

# Windows (run on Windows)
py -3 -m pip install pyinstaller PySide6 msgpack
packaging\build_windows.bat
```

`packaging/svs_save_editor.spec` is shared by both builds.  The Windows build
uses `packaging/assets/svs_save_editor.ico`; the Linux build uses the PNG icon
and sets it on the main window.

The AppImage is assembled from the PyInstaller folder by
`packaging/build_appimage.sh` using `appimagetool`.  Build it on the oldest
glibc you intend to support: AppImages do not bundle glibc, so a build made on
a rolling-release system will not run on older distributions.  The current
release is built against glibc 2.35.