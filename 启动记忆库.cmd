@echo off
chcp 65001 >nul
cd /d "%~dp0"
python memory.py launch
if errorlevel 1 pause
