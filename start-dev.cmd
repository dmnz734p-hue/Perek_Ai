@echo off
cd /d "%~dp0"
set OLLAMA_NO_CLOUD=1
py -3 run.py
if errorlevel 1 pause
