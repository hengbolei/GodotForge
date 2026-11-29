@echo off
rem GodotForge: install the plugin into a Godot project (drag the project folder onto this file, or double-click and pick it)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
echo.
pause
