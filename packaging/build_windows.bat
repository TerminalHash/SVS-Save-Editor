@echo off
REM Build the Windows release archive.
REM
REM Requirements: Python 3.10+ and:
REM   py -3 -m pip install pyinstaller PySide6
REM
REM Run from anywhere; the script builds into dist\windows.

setlocal
set "HERE=%~dp0"
pushd "%HERE%.." || exit /b 1

set "PYTHON=py -3"
where py >nul 2>nul || set "PYTHON=python"

%PYTHON% -m PyInstaller --noconfirm --clean --distpath "dist\windows" --workpath "build\windows" "packaging\svs_save_editor.spec"
if errorlevel 1 goto :fail

> "dist\windows\SVS_Save_Editor\README.txt" (
    echo SVS Save Editor
    echo ===============
    echo.
    echo Run SVS_Save_Editor.exe to start the editor.
    echo.
    echo Close the game before editing a save, and keep the .bak file the editor
    echo creates until the edited save has loaded successfully in game.
)

powershell -NoProfile -Command ^
  "$ErrorActionPreference='Stop'; Compress-Archive -Force -Path 'dist/windows/SVS_Save_Editor' -DestinationPath 'dist/SVS_Save_Editor-windows-x64.zip'"
if errorlevel 1 goto :fail

echo Created dist\SVS_Save_Editor-windows-x64.zip
popd
exit /b 0

:fail
popd
exit /b 1
