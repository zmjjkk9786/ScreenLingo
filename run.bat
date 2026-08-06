@echo off
cd /d "%~dp0"
set "SCREENLINGO_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "SCREENLINGO_PYTHON=.venv\Scripts\python.exe"
%SCREENLINGO_PYTHON% main.py
if errorlevel 1 pause
