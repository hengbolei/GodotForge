@echo off
rem GodotForge: remove the plugin from a Godot project (drag the project folder onto this file, or double-click and pick it)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" -Remove %*
echo.
pause
