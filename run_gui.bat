@echo off
REM Launch the SVS save editor GUI.
python "%~dp0svs_save_gui.py" %*
if errorlevel 1 pause
