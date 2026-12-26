@echo off
cd /d "%~dp0" || exit /b 1
".venv\Scripts\python.exe" -E -X utf8 -m dawn_papers.cli serve --open
if errorlevel 1 pause
